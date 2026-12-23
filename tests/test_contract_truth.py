"""Contract-level ground truth: ``ground_truth/contract_truth.json``.

Each teaching scenario with a contract feature runs once per module through a
shared fixture. The tests check that the document echoes the resolved scenario
objects, that its billing-period invoice totals and commitment metrics agree
with the CUR 2.0 output computed independently, and that fidelity, jobs,
restatement and seeded reruns keep the document identical.
"""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import duckdb
import pytest

from curgen.adjustments import resolve_adjustments
from curgen.cli import run_simulation
from curgen.director import FluxDirector
from curgen.discounts import resolve_discount
from curgen.marketplace import resolve_marketplace_subscriptions
from curgen.observers.cur2 import CUR2Observer
from curgen.observers.ground_truth import GroundTruthObserver
from curgen.scenario import ScenarioConfig, load_scenario, resolve_payer_account_ids
from curgen.support import resolve_support

SCENARIOS_DIR = Path(__file__).parent.parent / "scenarios" / "teaching"
TOLERANCE = 1e-6

TOP_LEVEL_KEYS = {
    "schema_version",
    "currency",
    "discount",
    "commitments",
    "credits",
    "refunds",
    "tax",
    "marketplace_subscriptions",
    "support",
    "billing_periods",
}

COMMITMENT_KEYS = {
    "kind",
    "commitment_id",
    "arn",
    "name",
    "owner_account_id",
    "service",
    "offering_type",
    "offering_class",
    "term",
    "payment_option",
    "start",
    "end",
    "sharing_enabled",
    "purchased_during_run",
    "region",
    "availability_zone",
    "instance_type",
    "instance_type_family",
    "operating_system",
    "tenancy",
    "engine",
    "deployment_option",
    "scope",
    "count",
    "hourly_commitment",
    "upfront_amount",
    "recurring_hourly_amount",
    "discount_rate",
    "effective_rate",
}

BILLING_PERIOD_KEYS = {
    "billing_period",
    "start",
    "end",
    "billed_by_line_item_type",
    "billed_invoice",
    "savings_plans",
    "reserved_instances",
    "eligible_on_demand_cost",
}


@dataclass(frozen=True)
class ScenarioRun:
    """One scenario's loaded config, run directory and contract truth document."""

    scenario: ScenarioConfig
    output_dir: Path
    document: dict[str, Any]


def _run_scenario(
    scenario: ScenarioConfig,
    output_dir: Path,
    *,
    jobs: int | None = None,
) -> Path:
    """Run ``scenario`` with CUR 2.0 and ground truth wired like the CLI."""
    output_dir.mkdir(parents=True, exist_ok=True)
    director = FluxDirector(scenario=scenario, output_dir=output_dir)
    director.add_observer(
        CUR2Observer(
            output_dir=output_dir,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
            interval_ledger=director.interval_ledger,
            scenario=scenario,
            commitment_ledger=director.commitment_ledger,
            jobs=jobs,
        )
    )
    director.add_observer(
        GroundTruthObserver(
            output_dir=output_dir,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
            commitment_ledger=director.commitment_ledger,
            payer_account_ids=resolve_payer_account_ids(scenario.simulation.accounts),
            marketplace_subscriptions=resolve_marketplace_subscriptions(scenario),
            adjustments=resolve_adjustments(scenario),
            simulation=scenario.simulation,
            discount=resolve_discount(scenario),
            support=resolve_support(scenario),
        )
    )
    director.run()
    return output_dir


def _read_document(output_dir: Path) -> dict[str, Any]:
    path = output_dir / "ground_truth" / "contract_truth.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _ground_truth_records(output_dir: Path) -> list[dict[str, Any]]:
    return [
        json.loads(line)
        for path in sorted((output_dir / "ground_truth").glob("*.jsonl"))
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


@pytest.fixture(scope="module")
def scenario_runs(tmp_path_factory: pytest.TempPathFactory) -> Any:
    """Shared run per teaching scenario, created on first use."""
    cache: dict[str, ScenarioRun] = {}

    def get(name: str) -> ScenarioRun:
        if name not in cache:
            scenario = load_scenario(str(SCENARIOS_DIR / f"{name}.yaml"))
            output_dir = tmp_path_factory.mktemp(f"contract_{name}")
            _run_scenario(scenario, output_dir)
            cache[name] = ScenarioRun(
                scenario=scenario,
                output_dir=output_dir,
                document=_read_document(output_dir),
            )
        return cache[name]

    return get


def _cur(output_dir: Path, sql: str) -> list[tuple[Any, ...]]:
    con = duckdb.connect()
    try:
        con.execute("SET TimeZone='UTC'")
        con.execute(
            "CREATE VIEW cur AS SELECT * FROM read_parquet("
            f"'{output_dir}/cur2/data/*/*.parquet', hive_partitioning=true)"
        )
        return con.execute(sql).fetchall()
    finally:
        con.close()


def _cur_totals_by_type(output_dir: Path) -> dict[str, dict[str, float]]:
    rows = _cur(
        output_dir,
        "SELECT strftime(bill_billing_period_start_date, '%Y-%m'), "
        "line_item_line_item_type, sum(line_item_unblended_cost) "
        "FROM cur GROUP BY 1, 2 ORDER BY 1, 2",
    )
    grouped: dict[str, dict[str, float]] = {}
    for month, line_item_type, amount in rows:
        grouped.setdefault(str(month), {})[str(line_item_type)] = float(amount or 0.0)
    return grouped


def _cur_invoices(output_dir: Path) -> dict[str, float]:
    rows = _cur(
        output_dir,
        "SELECT strftime(bill_billing_period_start_date, '%Y-%m'), "
        "sum(line_item_unblended_cost) FROM cur GROUP BY 1 ORDER BY 1",
    )
    return {str(month): float(amount or 0.0) for month, amount in rows}


def _sum_by_month(output_dir: Path, expression: str, predicate: str = "TRUE") -> dict[str, float]:
    rows = _cur(
        output_dir,
        "SELECT strftime(bill_billing_period_start_date, '%Y-%m'), "
        f"{expression} FROM cur WHERE {predicate} GROUP BY 1",
    )
    return {str(month): float(amount or 0.0) for month, amount in rows}


def _independent_metrics(output_dir: Path) -> dict[str, dict[str, float]]:
    """Compute each billing period's metrics from CUR 2.0 columns directly."""
    months = sorted(_cur_invoices(output_dir))
    # EC2 Spot is ineligible for commitments and its unblended cost (the Spot
    # rate) is what enters the coverage denominator, as Fargate Spot's does;
    # its CUR public on-demand column is the higher on-demand rate.
    eligible = _sum_by_month(
        output_dir,
        "sum(CASE WHEN line_item_product_code = 'AmazonEC2' "
        "AND line_item_usage_type LIKE '%SpotUsage%' "
        "THEN line_item_unblended_cost ELSE pricing_public_on_demand_cost END)",
        "bill_billing_entity = 'AWS' AND line_item_line_item_type IN "
        "('Usage', 'DiscountedUsage', 'SavingsPlanCoveredUsage') "
        "AND line_item_product_code NOT LIKE 'AWSSupport%'",
    )
    sp_commitment = _sum_by_month(
        output_dir,
        "sum(savings_plan_total_commitment_to_date)",
        "line_item_line_item_type = 'SavingsPlanRecurringFee'",
    )
    sp_used = _sum_by_month(
        output_dir,
        "sum(savings_plan_used_commitment)",
        "line_item_line_item_type = 'SavingsPlanRecurringFee'",
    )
    sp_covered = _sum_by_month(
        output_dir,
        "sum(pricing_public_on_demand_cost)",
        "line_item_line_item_type = 'SavingsPlanCoveredUsage'",
    )
    ri_reserved = _sum_by_month(
        output_dir,
        "sum(CAST(reservation_total_reserved_normalized_units AS DOUBLE))",
        "line_item_line_item_type = 'RIFee'",
    )
    ri_unused = _sum_by_month(
        output_dir,
        "sum(reservation_unused_normalized_unit_quantity)",
        "line_item_line_item_type = 'RIFee'",
    )
    ri_used = _sum_by_month(
        output_dir,
        "sum(line_item_normalized_usage_amount)",
        "line_item_line_item_type = 'DiscountedUsage'",
    )
    ri_covered = _sum_by_month(
        output_dir,
        "sum(pricing_public_on_demand_cost)",
        "line_item_line_item_type = 'DiscountedUsage'",
    )
    return {
        str(month): {
            "eligible": eligible.get(str(month), 0.0),
            "sp_commitment": sp_commitment.get(str(month), 0.0),
            "sp_used": sp_used.get(str(month), 0.0),
            "sp_covered": sp_covered.get(str(month), 0.0),
            "ri_reserved": ri_reserved.get(str(month), 0.0),
            "ri_unused": ri_unused.get(str(month), 0.0),
            "ri_used": ri_used.get(str(month), 0.0),
            "ri_covered": ri_covered.get(str(month), 0.0),
        }
        for month in months
    }


def _pct(numerator: float, denominator: float) -> float | None:
    if denominator == 0.0:
        return None
    return numerator / denominator * 100.0


def _assert_pct(actual: float | None, numerator: float, denominator: float) -> None:
    expected = _pct(numerator, denominator)
    if expected is None:
        assert actual is None
    else:
        assert actual is not None
        assert actual == pytest.approx(expected, abs=TOLERANCE)


def _assert_document_reconciles(run: ScenarioRun) -> None:
    """Billed totals and commitment metrics agree with CUR 2.0 independently."""
    document = run.document
    assert set(document) == TOP_LEVEL_KEYS
    assert document["schema_version"] == 1
    assert document["currency"] == "USD"
    assert isinstance(document["billing_periods"], list)
    assert document["billing_periods"]
    assert len({period["billing_period"] for period in document["billing_periods"]}) == len(
        document["billing_periods"]
    )

    cur_totals = _cur_totals_by_type(run.output_dir)
    cur_invoices = _cur_invoices(run.output_dir)
    independent = _independent_metrics(run.output_dir)
    periods = document["billing_periods"]
    assert [p["billing_period"] for p in periods] == sorted(cur_totals)

    for period in periods:
        assert set(period) == BILLING_PERIOD_KEYS
        month = period["billing_period"]
        assert period["start"].endswith("Z")
        assert period["end"].endswith("Z")
        assert period["start"] < period["end"]

        expected_types = cur_totals[month]
        got_types = period["billed_by_line_item_type"]
        assert list(got_types) == sorted(expected_types)
        assert list(got_types) == sorted(got_types)
        for line_item_type, expected in expected_types.items():
            assert got_types[line_item_type] == pytest.approx(expected, abs=TOLERANCE)
        assert period["billed_invoice"] == pytest.approx(cur_invoices[month], abs=TOLERANCE)
        assert period["billed_invoice"] == pytest.approx(sum(got_types.values()), abs=1e-9)

        metrics = independent[month]
        assert period["eligible_on_demand_cost"] == pytest.approx(
            metrics["eligible"], abs=TOLERANCE
        )
        savings = period["savings_plans"]
        assert savings["commitment_usd"] == pytest.approx(metrics["sp_commitment"], abs=TOLERANCE)
        assert savings["used_usd"] == pytest.approx(metrics["sp_used"], abs=TOLERANCE)
        assert savings["covered_on_demand_cost"] == pytest.approx(
            metrics["sp_covered"], abs=TOLERANCE
        )
        _assert_pct(savings["utilization_pct"], metrics["sp_used"], metrics["sp_commitment"])
        _assert_pct(savings["coverage_pct"], metrics["sp_covered"], metrics["eligible"])
        reserved = period["reserved_instances"]
        assert reserved["reserved_normalized_unit_hours"] == pytest.approx(
            metrics["ri_reserved"], abs=TOLERANCE
        )
        assert reserved["used_normalized_unit_hours"] == pytest.approx(
            metrics["ri_used"], abs=TOLERANCE
        )
        assert reserved["used_normalized_unit_hours"] == pytest.approx(
            metrics["ri_reserved"] - metrics["ri_unused"], abs=TOLERANCE
        )
        assert reserved["covered_on_demand_cost"] == pytest.approx(
            metrics["ri_covered"], abs=TOLERANCE
        )
        _assert_pct(reserved["utilization_pct"], metrics["ri_used"], metrics["ri_reserved"])
        _assert_pct(reserved["coverage_pct"], metrics["ri_covered"], metrics["eligible"])
        # Percentages are ratios of the period's sums, never means of hourly values.
        _assert_pct(savings["utilization_pct"], savings["used_usd"], savings["commitment_usd"])
        _assert_pct(
            savings["coverage_pct"],
            savings["covered_on_demand_cost"],
            period["eligible_on_demand_cost"],
        )
        _assert_pct(
            reserved["utilization_pct"],
            reserved["used_normalized_unit_hours"],
            reserved["reserved_normalized_unit_hours"],
        )
        _assert_pct(
            reserved["coverage_pct"],
            reserved["covered_on_demand_cost"],
            period["eligible_on_demand_cost"],
        )


def test_edp_discount_document(scenario_runs: Any) -> None:
    run = scenario_runs("edp_discount")
    document = run.document
    _assert_document_reconciles(run)

    assert document["discount"] == {
        "kind": "edp",
        "line_item_type": "EdpDiscount",
        "description": "Enterprise Discount Program discount",
        "default_rate": 0.06,
        "service_rates": {"ebs": 0.0, "ec2": 0.1},
        "include_marketplace": False,
        "exempt_line_item_types": ["SavingsPlanCoveredUsage", "SavingsPlanNegation"],
    }
    assert document["credits"] == []
    assert document["refunds"] == []
    assert document["tax"] == []
    assert document["support"] is None
    assert len(document["marketplace_subscriptions"]) == 1
    marketplace = document["marketplace_subscriptions"][0]
    assert marketplace["name"] == "observability"
    assert marketplace["pricing"] == "hourly"
    assert marketplace["fee"] == 0.75
    assert marketplace["tags"] == {}
    assert marketplace["start_time"] == "2024-01-30T06:00:00Z"
    assert marketplace["end_time"] == "2024-02-03T06:00:00Z"

    assert len(document["commitments"]) == 1
    commitment = document["commitments"][0]
    assert set(commitment) == COMMITMENT_KEYS
    assert commitment["kind"] == "savings_plan"
    assert commitment["name"] == "sp-compute"
    assert commitment["service"] is None
    assert commitment["offering_type"] == "ComputeSavingsPlans"
    assert commitment["offering_class"] is None
    assert commitment["hourly_commitment"] == 0.05
    assert commitment["upfront_amount"] == 0.0
    assert commitment["recurring_hourly_amount"] == 0.05
    assert commitment["discount_rate"] == 0.28
    assert commitment["effective_rate"] is None
    assert commitment["purchased_during_run"] is False
    assert commitment["start"] == "2023-12-31T06:00:00Z"
    assert commitment["end"] == "2024-12-30T06:00:00Z"

    periods = document["billing_periods"]
    assert [period["billing_period"] for period in periods] == ["2024-01", "2024-02"]
    assert periods[0]["start"] == "2024-01-30T06:00:00Z"
    assert periods[0]["end"] == "2024-02-01T00:00:00Z"
    assert periods[1]["start"] == "2024-02-01T00:00:00Z"
    assert periods[1]["end"] == "2024-02-03T06:00:00Z"
    # 42 hours in January and 54 in February, each at the $0.05 hourly commitment.
    assert periods[0]["savings_plans"]["commitment_usd"] == pytest.approx(2.1, abs=TOLERANCE)
    assert periods[1]["savings_plans"]["commitment_usd"] == pytest.approx(2.7, abs=TOLERANCE)
    assert periods[0]["savings_plans"]["used_usd"] == pytest.approx(2.05, abs=TOLERANCE)
    assert periods[0]["savings_plans"]["utilization_pct"] == pytest.approx(
        2.05 / 2.1 * 100.0, abs=TOLERANCE
    )
    assert periods[0]["reserved_instances"]["utilization_pct"] is None
    assert periods[0]["reserved_instances"]["reserved_normalized_unit_hours"] == 0.0


def test_support_plans_document(scenario_runs: Any) -> None:
    run = scenario_runs("support_plans")
    document = run.document
    _assert_document_reconciles(run)

    support = document["support"]
    assert support is not None
    assert support["plan"] == "enterprise"
    assert support["billing_account"] == "100000000001"
    assert support["include_marketplace"] is False
    assert support["include_credits"] is False
    assert support["scope_accounts"] == ["100000000001", "100000000002"]
    schedule = support["schedule"]
    assert schedule["product_code"] == "AWSSupportEnterprise"
    assert schedule["minimum_fee"] == 15000.0
    assert schedule["aggregated"] is True
    assert len(schedule["tiers"]) == 4
    assert document["discount"]["default_rate"] == 0.05

    records = [
        record
        for record in _ground_truth_records(run.output_dir)
        if record.get("event_type") == "support_charge"
    ]
    assert len(records) == 1
    assert records[0]["plan"] == support["plan"]
    assert records[0]["billing_account"] == support["billing_account"]
    period = document["billing_periods"][0]
    assert period["eligible_on_demand_cost"] == pytest.approx(158515.2, abs=1e-3)
    assert period["billed_invoice"] == pytest.approx(165405.7008, abs=1e-3)
    # The support fee itself is a Usage row, so the invoice contains it while
    # the coverage denominator does not.
    assert period["billed_by_line_item_type"]["Usage"] > 158515.2
    assert period["billed_by_line_item_type"]["EdpDiscount"] < 0.0


def test_billing_adjustments_document(scenario_runs: Any) -> None:
    run = scenario_runs("billing_adjustments")
    document = run.document
    _assert_document_reconciles(run)

    assert document["discount"] is None
    assert document["support"] is None
    assert len(document["credits"]) == 2
    assert document["credits"][0] == {
        "index": 0,
        "name": "prod-ec2-credit",
        "amount": 12.0,
        "start": "2024-01-30",
        "expires": "2024-02-02",
        "account_ids": ["100000000001"],
        "product_codes": ["AmazonEC2"],
    }
    assert document["credits"][1]["name"] == "staging-credit"
    assert document["credits"][1]["account_ids"] == ["100000000002"]
    assert document["credits"][1]["product_codes"] is None
    assert document["refunds"] == [
        {
            "index": 0,
            "name": "goodwill-refund",
            "amount": 0.4,
            "at": "2024-01-31T00:00:00Z",
            "account_id": "100000000001",
            "product_code": "AmazonEC2",
            "resource_id": None,
        }
    ]
    assert document["tax"][0] == {
        "index": 0,
        "tax_type": "USSalesTax",
        "rate": 0.08,
        "billing_entity": "AWS",
        "account_ids": None,
    }
    assert document["tax"][1] == {
        "index": 1,
        "tax_type": "VAT",
        "rate": 0.2,
        "billing_entity": "AWS Marketplace",
        "account_ids": None,
    }
    assert [subscription["name"] for subscription in document["marketplace_subscriptions"]] == [
        "observability"
    ]

    records = [
        record
        for record in _ground_truth_records(run.output_dir)
        if record.get("event_type") == "billing_adjustment"
    ]
    assert records
    credit_names = {credit["name"] for credit in document["credits"]}
    refund_names = {refund["name"] for refund in document["refunds"]}
    tax_types = {tax["tax_type"] for tax in document["tax"]}
    assert {record["name"] for record in records if record["category"] == "credit"} <= credit_names
    assert {record["name"] for record in records if record["category"] == "refund"} == refund_names
    assert {record["name"] for record in records if record["category"] == "tax"} == tax_types

    line_type_for = {"credit": "Credit", "refund": "Refund", "tax": "Tax"}
    expected: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for record in records:
        month = str(record["period"])[:7]
        expected[month][line_type_for[record["category"]]] += float(record["amount"])
    for period in document["billing_periods"]:
        month = period["billing_period"]
        for line_type in ("Credit", "Refund", "Tax"):
            assert period["billed_by_line_item_type"].get(line_type, 0.0) == pytest.approx(
                expected[month].get(line_type, 0.0), abs=TOLERANCE
            )


def test_marketplace_document(scenario_runs: Any) -> None:
    run = scenario_runs("marketplace")
    document = run.document
    _assert_document_reconciles(run)

    subscriptions = document["marketplace_subscriptions"]
    assert [subscription["name"] for subscription in subscriptions] == [
        "observability",
        "vulnerability-scanner",
    ]
    observability, scanner = subscriptions
    assert observability["pricing"] == "hourly"
    assert observability["fee"] == 0.75
    assert observability["start_time"] == "2024-01-30T06:00:00Z"
    assert observability["end_time"] == "2024-02-02T06:00:00Z"
    assert observability["tags"] == {"Team": "platform"}
    assert scanner["pricing"] == "monthly"
    assert scanner["fee"] == 1200.0
    assert scanner["start_time"] == "2024-01-30T12:00:00Z"
    assert scanner["end_time"] == "2024-02-03T06:00:00Z"
    assert scanner["tags"] == {"Team": "security"}
    assert document["commitments"][0]["name"] == "sp-compute"

    periods = document["billing_periods"]
    assert [period["billing_period"] for period in periods] == ["2024-01", "2024-02"]
    assert periods[0]["billed_by_line_item_type"]["Fee"] == pytest.approx(1200.0, abs=TOLERANCE)
    assert periods[1]["billed_by_line_item_type"]["Fee"] == pytest.approx(1200.0, abs=TOLERANCE)
    assert periods[0]["billed_invoice"] > 1200.0


def test_commitment_anomalies_document(scenario_runs: Any) -> None:
    run = scenario_runs("commitment_anomalies")
    document = run.document
    _assert_document_reconciles(run)

    commitments = document["commitments"]
    assert len(commitments) == 3
    assert all(set(commitment) == COMMITMENT_KEYS for commitment in commitments)
    assert [(c["start"], c["commitment_id"]) for c in commitments] == sorted(
        (c["start"], c["commitment_id"]) for c in commitments
    )
    by_name = {commitment["name"]: commitment for commitment in commitments}

    sp = by_name["sp-m5-ec2"]
    assert sp["kind"] == "savings_plan"
    assert sp["service"] is None
    assert sp["offering_type"] == "EC2InstanceSavingsPlans"
    assert sp["region"] == "us-east-1"
    assert sp["instance_type_family"] == "m5"
    assert sp["hourly_commitment"] == 0.2
    assert sp["end"] == "2024-01-02T16:00:00Z"
    assert sp["discount_rate"] == 0.38
    assert sp["purchased_during_run"] is False

    ri = by_name["ri-m5-expiring"]
    assert ri["kind"] == "reserved_instance"
    assert ri["service"] == "ec2"
    assert ri["offering_type"] is None
    assert ri["offering_class"] == "standard"
    assert ri["instance_type"] == "m5.large"
    assert ri["instance_type_family"] == "m5"
    assert ri["scope"] == "Region"
    assert ri["operating_system"] == "Linux"
    assert ri["tenancy"] == "Shared"
    assert ri["count"] == 2
    assert ri["hourly_commitment"] is None
    assert ri["end"] == "2024-01-03T00:00:00Z"
    assert ri["discount_rate"] == 0.4
    assert ri["purchased_during_run"] is False
    assert by_name["ri-c5-rightsized"]["instance_type"] == "c5.xlarge"
    period = document["billing_periods"][0]
    assert period["savings_plans"]["utilization_pct"] is not None
    assert period["reserved_instances"]["utilization_pct"] is not None


def test_consolidated_commitments_document(scenario_runs: Any) -> None:
    run = scenario_runs("consolidated_commitments")
    document = run.document
    _assert_document_reconciles(run)
    assert document["discount"] is None
    assert document["credits"] == []
    assert document["refunds"] == []
    assert document["tax"] == []
    assert document["support"] is None
    assert document["marketplace_subscriptions"] == []

    commitments = document["commitments"]
    assert len(commitments) == 3
    by_name = {commitment["name"]: commitment for commitment in commitments}
    ri = by_name["ri-shared-prod-m5"]
    assert ri["kind"] == "reserved_instance"
    assert ri["owner_account_id"] == "200000000000"
    assert ri["sharing_enabled"] is True
    assert ri["count"] == 3
    isolated = by_name["sp-isolated-prod"]
    assert isolated["kind"] == "savings_plan"
    assert isolated["owner_account_id"] == "200000000000"
    assert isolated["sharing_enabled"] is False
    assert isolated["hourly_commitment"] == 0.05
    assert isolated["purchased_during_run"] is False
    shared = by_name["sp-shared-payer"]
    assert shared["owner_account_id"] == "100000000000"
    assert shared["sharing_enabled"] is True
    assert shared["hourly_commitment"] == 0.4
    assert all(not commitment["purchased_during_run"] for commitment in commitments)


def test_reserved_instances_document(scenario_runs: Any) -> None:
    run = scenario_runs("reserved_instances")
    document = run.document
    _assert_document_reconciles(run)

    commitments = document["commitments"]
    assert len(commitments) == 4
    by_name = {commitment["name"]: commitment for commitment in commitments}
    assert sorted(name for name, c in by_name.items() if c["purchased_during_run"]) == [
        "ri-upfront-mid"
    ]
    mid = by_name["ri-upfront-mid"]
    assert mid["kind"] == "reserved_instance"
    assert mid["payment_option"] == "All Upfront"
    assert mid["term"] == "1yr"
    assert mid["discount_rate"] == 0.42
    assert mid["recurring_hourly_amount"] == 0.0
    assert mid["start"] == "2024-01-02T12:00:00Z"

    rds = by_name["ri-rds-multiaz"]
    assert rds["service"] == "rds"
    assert rds["engine"] == "postgres"
    assert rds["deployment_option"] == "Multi-AZ"
    assert rds["instance_type"] == "db.r5.large"
    assert rds["scope"] == "Region"
    zonal = by_name["ri-zonal-c5"]
    assert zonal["scope"] == "Availability Zone"
    assert zonal["availability_zone"] == "us-east-1a"
    assert zonal["count"] == 2
    regional = by_name["ri-regional-m5"]
    assert regional["discount_rate"] == 0.4
    assert regional["payment_option"] == "Partial Upfront"

    # Upfront and recurring components agree with the CUR Fee and RIFee rows.
    fee_rows = {
        arn: float(cost)
        for arn, cost in _cur(
            run.output_dir,
            "SELECT reservation_reservation_a_r_n, line_item_unblended_cost "
            "FROM cur WHERE line_item_line_item_type = 'Fee'",
        )
    }
    rif_rows = {
        arn: (float(upfront_value), float(recurring), float(units), int(reservations))
        for arn, upfront_value, recurring, units, reservations in _cur(
            run.output_dir,
            "SELECT reservation_reservation_a_r_n, "
            "CAST(reservation_upfront_value AS DOUBLE), line_item_unblended_cost, "
            "CAST(reservation_total_reserved_units AS DOUBLE), "
            "CAST(reservation_number_of_reservations AS INTEGER) "
            "FROM cur WHERE line_item_line_item_type = 'RIFee'",
        )
    }
    for commitment in commitments:
        arn = commitment["arn"]
        if arn in fee_rows:
            assert commitment["upfront_amount"] == pytest.approx(fee_rows[arn], abs=TOLERANCE)
        if arn in rif_rows:
            upfront_value, recurring, units, reservations = rif_rows[arn]
            assert commitment["upfront_amount"] == pytest.approx(upfront_value, abs=TOLERANCE)
            active_hours = units / reservations
            assert commitment["recurring_hourly_amount"] == pytest.approx(
                recurring / active_hours, abs=TOLERANCE
            )
    assert mid["upfront_amount"] == pytest.approx(fee_rows[mid["arn"]], abs=TOLERANCE)


def test_savings_plans_document(scenario_runs: Any) -> None:
    run = scenario_runs("savings_plans")
    document = run.document
    _assert_document_reconciles(run)

    commitments = document["commitments"]
    assert len(commitments) == 3
    by_name = {commitment["name"]: commitment for commitment in commitments}
    mid = by_name["sp-mid-compute"]
    assert mid["purchased_during_run"] is True
    assert mid["hourly_commitment"] == 0.1
    assert mid["recurring_hourly_amount"] == 0.1
    assert mid["upfront_amount"] == 0.0
    assert mid["start"] == "2024-01-02T12:00:00Z"
    assert by_name["sp-compute"]["offering_type"] == "ComputeSavingsPlans"
    assert by_name["sp-compute"]["region"] is None
    assert by_name["sp-compute"]["instance_type_family"] is None
    instance_plan = by_name["sp-ec2-instance-m5"]
    assert instance_plan["offering_type"] == "EC2InstanceSavingsPlans"
    assert instance_plan["region"] == "us-east-1"
    assert instance_plan["instance_type_family"] == "m5"
    assert instance_plan["hourly_commitment"] == 0.2

    period = document["billing_periods"][0]
    # 96 hours of the two baseline plans plus 60 hours of the mid-run plan.
    assert period["savings_plans"]["commitment_usd"] == pytest.approx(54.0, abs=TOLERANCE)
    assert period["reserved_instances"]["reserved_normalized_unit_hours"] == 0.0
    assert period["reserved_instances"]["coverage_pct"] == 0.0
    assert period["reserved_instances"]["utilization_pct"] is None


def test_spot_instances_document(scenario_runs: Any) -> None:
    run = scenario_runs("spot_instances")
    document = run.document
    _assert_document_reconciles(run)
    period = document["billing_periods"][0]
    savings = period["savings_plans"]
    # The plan covers the on-demand baseline, is partly unused, and Spot spend
    # still keeps coverage below 100%.
    assert 0.0 < savings["coverage_pct"] < 100.0
    assert 0.0 < savings["used_usd"] < savings["commitment_usd"]
    assert period["eligible_on_demand_cost"] > savings["covered_on_demand_cost"]


def test_daily_aggregation_and_jobs_give_same_document(scenario_runs: Any, tmp_path: Path) -> None:
    run = scenario_runs("edp_discount")

    aggregated_scenario = run.scenario.model_copy(deep=True)
    aggregated_scenario.output.cur.aggregation_enabled = True
    aggregated_scenario.output.cur.hourly_window_days = 1
    aggregated_out = _run_scenario(aggregated_scenario, tmp_path / "aggregated")
    assert _read_document(aggregated_out) == run.document
    assert (
        _cur(aggregated_out, "SELECT count(*) FROM cur")[0][0]
        < _cur(run.output_dir, "SELECT count(*) FROM cur")[0][0]
    )

    jobs_one = _run_scenario(run.scenario, tmp_path / "jobs_one", jobs=1)
    jobs_four = _run_scenario(run.scenario, tmp_path / "jobs_four", jobs=4)
    assert _read_document(jobs_one) == run.document
    assert _read_document(jobs_four) == run.document


def test_same_seed_gives_identical_bytes(scenario_runs: Any, tmp_path: Path) -> None:
    run = scenario_runs("edp_discount")
    again = _run_scenario(run.scenario, tmp_path / "again")
    baseline = (run.output_dir / "ground_truth" / "contract_truth.json").read_bytes()
    repeated = (again / "ground_truth" / "contract_truth.json").read_bytes()
    assert baseline == repeated


def test_restated_bills_give_same_totals(scenario_runs: Any, tmp_path: Path) -> None:
    run = scenario_runs("edp_discount")
    restated_scenario = run.scenario.model_copy(deep=True)
    restated_scenario.output.cur.restated_bill.enabled = True
    restated_scenario.output.cur.restated_bill.snapshot_interval_hours = 48
    restated_scenario.output.cur.restated_bill.post_close_days = 1
    restated_out = _run_scenario(restated_scenario, tmp_path / "restated")

    # The run really used the restated execution-folder layout.
    restated_data = restated_out / "cur2" / "data"
    assert any(path.is_dir() for path in restated_data.glob("BILLING_PERIOD=*/*"))
    assert _read_document(restated_out) == run.document


def test_no_contract_file_without_contract_feature(tmp_path: Path) -> None:
    scenario = ScenarioConfig.model_validate(
        {
            "scenario_name": "Plain",
            "company": "Test Corp",
            "seed": 7,
            "simulation": {
                "start_date": "2024-01-01T00:00:00",
                "duration_hours": 2,
                "accounts": [{"id": "111122223333", "name": "Prod", "regions": ["us-east-1"]}],
            },
            "scripted_events": [
                {
                    "hour": 0,
                    "action": "launch_instances",
                    "count": 1,
                    "instance_type": "t3.micro",
                }
            ],
        }
    )
    output_dir = _run_scenario(scenario, tmp_path / "plain")
    assert list((output_dir / "ground_truth").glob("*.jsonl"))
    assert not (output_dir / "ground_truth" / "contract_truth.json").exists()


def test_no_ground_truth_flag_writes_no_contract_file(tmp_path: Path) -> None:
    scenario_path = tmp_path / "discount.yaml"
    scenario_path.write_text(
        """
scenario_name: "Discount only"
version: "1.0"
company: "Test Corp"
seed: 7
simulation:
  start_date: "2024-01-01T00:00:00"
  duration_hours: 2
  accounts:
    - {id: "111122223333", name: "Prod", regions: [us-east-1]}
discount:
  type: edp
  percent: 10
scripted_events:
  - hour: 0
    action: launch_instances
    count: 1
    instance_type: t3.micro
""",
        encoding="utf-8",
    )
    output_root = tmp_path / "no_gt"
    code = run_simulation(
        str(scenario_path),
        str(output_root),
        ground_truth=False,
        quiet=True,
        jobs=1,
    )
    assert code == 0
    (run_dir,) = [path for path in output_root.iterdir() if path.is_dir()]
    assert not (run_dir / "ground_truth").exists()

    with_gt_root = tmp_path / "with_gt"
    code = run_simulation(
        str(scenario_path),
        str(with_gt_root),
        ground_truth=True,
        quiet=True,
        jobs=1,
    )
    assert code == 0
    (with_gt_dir,) = [path for path in with_gt_root.iterdir() if path.is_dir()]
    assert (with_gt_dir / "ground_truth" / "contract_truth.json").exists()


def test_no_cur_files_sets_invoice_totals_to_null(tmp_path: Path) -> None:
    scenario = ScenarioConfig.model_validate(
        {
            "scenario_name": "Marketplace only",
            "company": "Test Corp",
            "seed": 7,
            "simulation": {
                "start_date": "2024-01-01T00:00:00",
                "duration_hours": 2,
                "accounts": [{"id": "111122223333", "name": "Prod", "regions": ["us-east-1"]}],
            },
            "marketplace_subscriptions": [
                {
                    "name": "obs",
                    "product_name": "Observability",
                    "seller": "Seller",
                    "hourly_fee": "0.5",
                }
            ],
        }
    )
    output_dir = tmp_path / "no_cur"
    director = FluxDirector(scenario=scenario, output_dir=output_dir)
    director.add_observer(
        GroundTruthObserver(
            output_dir=output_dir,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
            commitment_ledger=director.commitment_ledger,
            marketplace_subscriptions=resolve_marketplace_subscriptions(scenario),
            simulation=scenario.simulation,
        )
    )
    director.run()

    document = _read_document(output_dir)
    assert len(document["billing_periods"]) == 1
    period = document["billing_periods"][0]
    assert period["billing_period"] == "2024-01"
    assert period["billed_by_line_item_type"] is None
    assert period["billed_invoice"] is None
    assert period["start"] == "2024-01-01T00:00:00Z"
    assert period["end"] == "2024-01-01T02:00:00Z"
    assert period["eligible_on_demand_cost"] == 0.0
    assert period["savings_plans"]["utilization_pct"] is None
    assert period["savings_plans"]["coverage_pct"] is None
    assert period["reserved_instances"]["utilization_pct"] is None
    assert period["reserved_instances"]["coverage_pct"] is None
