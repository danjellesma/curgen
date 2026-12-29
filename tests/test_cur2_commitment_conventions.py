"""Focused coverage for the CUR 2.0 Reserved Instance and Savings Plan row conventions.

One scenario with reservations and plans is run once hourly and once daily, with
a discount so purchase and coverage rows also carry their discount behaviour, and
the tests pin the shape AWS writes on each commitment line item type.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from curgen.billing_periods import invoice_id_for
from curgen.commitments.records import AllocatedUsageRow
from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.focus_files import read_focus_table
from curgen.observers.cur2 import CUR2Observer, _aggregate_negations
from curgen.observers.focus import FocusObserver
from curgen.observers.ground_truth import GroundTruthObserver
from curgen.restated_bill import filter_snapshot_table
from curgen.scenario import ScenarioConfig

ACCOUNT = "200000000000"
REGION = "us-east-1"
ZONE = "us-east-1a"
START = datetime(2024, 1, 1)
HOURS = 30
RDS_RI_HOURS = 5
TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z")
SP_TYPES = (
    "SavingsPlanCoveredUsage",
    "SavingsPlanNegation",
    "SavingsPlanRecurringFee",
    "SavingsPlanUpfrontFee",
)

COMMITMENTS: list[dict[str, Any]] = [
    {
        "type": "reserved_instance",
        "name": "ri-upfront",
        "region": REGION,
        "instance_type": "m5.large",
        "count": 2,
        "payment_option": "All Upfront",
        "start_hour": 2,
        "discount_rate": "0.4",
    },
    {
        # Baseline (bought 30 days before the run) and shortened to end at hour 5.
        "type": "reserved_instance",
        "name": "ri-rds",
        "service": "rds",
        "region": REGION,
        "instance_type": "db.r5.large",
        "engine": "postgres",
        "count": 1,
        "payment_option": "No Upfront",
        "duration_hours": 720 + RDS_RI_HOURS,
        "discount_rate": "0.3",
    },
    {
        "type": "savings_plan",
        "name": "sp-instance",
        "offering_type": "EC2InstanceSavingsPlans",
        "region": REGION,
        "instance_type_family": "m5",
        "hourly_commitment": "1.0",
        "discount_rate": "0.3",
    },
    {
        "type": "savings_plan",
        "name": "sp-compute",
        "offering_type": "ComputeSavingsPlans",
        "hourly_commitment": "0.05",
        "payment_option": "Partial Upfront",
        "start_hour": 1,
        "discount_rate": "0.2",
    },
]

EVENTS: list[dict[str, Any]] = [
    {
        "hour": 0,
        "action": "launch_instances",
        "count": 4,
        "instance_type": "m5.large",
        "availability_zone": ZONE,
        "tags": {"CostCenter": "api"},
    },
    {"hour": 0, "action": "launch_instances", "count": 2, "instance_type": "t3.medium"},
    {
        "hour": 0,
        "action": "create_rds_instances",
        "count": 1,
        "engine": "postgres",
        "db_instance_class": "db.r5.large",
    },
]


def _scenario(*, granularity: str = "hourly", **extra: Any) -> ScenarioConfig:
    data: dict[str, Any] = {
        "scenario_name": "commitment-conventions",
        "company": "Test Corp",
        "seed": 42,
        "simulation": {
            "start_date": START,
            "duration_hours": HOURS,
            "accounts": [{"id": ACCOUNT, "name": "Production", "regions": [REGION]}],
        },
        "commitments": COMMITMENTS,
        "scripted_events": EVENTS,
        "discount": {"type": "edp", "percent": 10},
        "output": {"cur": {"granularity": granularity}},
    }
    data.update(extra)
    return ScenarioConfig.model_validate(data)


def _run(out: Path, scenario: ScenarioConfig) -> Path:
    director = FluxDirector(scenario=scenario, output_dir=out)
    ledger = director.commitment_ledger
    for observer in (CUR2Observer, FocusObserver):
        director.add_observer(
            observer(
                out,
                director.world,
                director.pricing_loader,
                director.interval_ledger,
                scenario,
                commitment_ledger=ledger,
            )
        )
    director.add_observer(
        GroundTruthObserver(out, director.world, director.pricing_loader, commitment_ledger=ledger)
    )
    director.run()
    return out


@pytest.fixture(scope="module")
def hourly_run(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _run(tmp_path_factory.mktemp("hourly"), _scenario())


@pytest.fixture(scope="module")
def daily_run(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _run(tmp_path_factory.mktemp("daily"), _scenario(granularity="daily"))


def _rows(run: Path, *line_item_types: str) -> list[dict[str, Any]]:
    rows = [
        row
        for row in read_cur2_table(run).to_pylist()
        if not line_item_types or row["line_item_line_item_type"] in line_item_types
    ]
    assert rows, f"the run has no {line_item_types} rows"
    return rows


def _at_rollup_scale(value: float) -> Decimal:
    """``value`` at the precision cost sums are taken at."""
    return Decimal(value).quantize(Decimal("1e-12"))


def _utc_text(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def test_commitment_times_have_milliseconds_and_end_one_second_before_the_term(
    hourly_run: Path,
) -> None:
    year = timedelta(hours=8760)
    for row in _rows(hourly_run):
        for prefix in ("reservation", "savings_plan"):
            start, end = row[f"{prefix}_start_time"], row[f"{prefix}_end_time"]
            assert (start is None) == (end is None)
            if start is None:
                continue
            assert TIMESTAMP.fullmatch(start) and TIMESTAMP.fullmatch(end)
            assert datetime.fromisoformat(end) - datetime.fromisoformat(start) == year - timedelta(
                seconds=1
            )
    fee = _rows(hourly_run, "Fee")[0]
    assert fee["reservation_start_time"] == _utc_text(START + timedelta(hours=2))


def test_shortened_reservation_still_shows_the_term_end_but_stops_billing(
    hourly_run: Path,
) -> None:
    """The rendered end is start plus term; the simulated expiry does not move."""
    rife = [r for r in _rows(hourly_run, "RIFee") if r["line_item_product_code"] == "AmazonRDS"]
    assert len(rife) == 1
    bought = START - timedelta(days=30)
    assert rife[0]["reservation_end_time"] == _utc_text(bought + timedelta(hours=8760, seconds=-1))
    assert rife[0]["line_item_usage_end_date"] == START + timedelta(hours=RDS_RI_HOURS, seconds=-1)
    covered = [
        r
        for r in _rows(hourly_run, "DiscountedUsage")
        if r["line_item_product_code"] == "AmazonRDS"
    ]
    assert max(r["line_item_usage_end_date"] for r in covered) == START + timedelta(
        hours=RDS_RI_HOURS
    )


def test_rds_reservation_arn_is_the_same_in_cur_focus_and_ground_truth(hourly_run: Path) -> None:
    arns = {
        row["reservation_reservation_a_r_n"]
        for row in _rows(hourly_run, "RIFee", "DiscountedUsage")
        if row["line_item_product_code"] == "AmazonRDS"
    }
    assert len(arns) == 1
    arn = arns.pop()
    assert re.fullmatch(rf"arn:aws:rds:{REGION}:{ACCOUNT}:ri:ri-[0-9a-f]+", arn)
    focus = {row["CommitmentDiscountId"] for row in read_focus_table(hourly_run).to_pylist()}
    assert arn in focus
    truth = "".join(p.read_text() for p in (hourly_run / "ground_truth").glob("*.json*"))
    assert arn in truth
    assert f":{ACCOUNT}:reserved-instances/ri-" in truth  # the EC2 reservation


def test_subscription_id_is_on_reservation_rows_only(tmp_path: Path) -> None:
    run = _run(
        tmp_path,
        _scenario(tax=[{"tax_type": "USSalesTax", "rate": "0.08"}], discount=None),
    )
    for row in _rows(run, *SP_TYPES, "Tax"):
        assert row["reservation_subscription_id"] is None
    for row in _rows(run, "Fee", "RIFee", "DiscountedUsage"):
        assert row["reservation_subscription_id"]


def test_discounted_usage_blanks_reservation_times_and_describes_the_product(
    hourly_run: Path,
) -> None:
    rows = _rows(hourly_run, "DiscountedUsage")
    for row in rows:
        assert row["reservation_start_time"] is None
        assert row["reservation_end_time"] is None
        assert row["reservation_modification_status"] is None
    assert {row["line_item_line_item_description"] for row in rows} == {
        "Linux/UNIX (Amazon VPC), m5.large reserved instance applied",
        "postgres, db.r5.large reserved instance applied",
    }


@pytest.mark.parametrize("run_name", ["hourly_run", "daily_run"])
def test_rifee_ends_one_second_early_and_is_original(
    run_name: str, request: pytest.FixtureRequest
) -> None:
    run = request.getfixturevalue(run_name)
    for row in _rows(run, "RIFee"):
        assert row["reservation_modification_status"] == "Original"
        end = row["line_item_usage_end_date"]
        assert (end.minute, end.second) == (59, 59)
        if row["line_item_product_code"] == "AmazonEC2":
            assert end == START + timedelta(hours=HOURS, seconds=-1)
            # Hours 2..29, two reservations.
            assert row["line_item_usage_amount"] == 2 * (HOURS - 2)


@pytest.mark.parametrize("run_name", ["hourly_run", "daily_run"])
def test_upfront_fee_is_a_purchase_of_the_whole_term(
    run_name: str, request: pytest.FixtureRequest
) -> None:
    run = request.getfixturevalue(run_name)
    (fee,) = _rows(run, "Fee")
    purchased = START + timedelta(hours=2)
    invoice = invoice_id_for(42, START, bill_type="Purchase")
    (discount,) = [
        row
        for row in _rows(run, "EdpDiscount")
        if row["line_item_usage_type"] == "HeavyUsage:m5.large"
        and row["line_item_unblended_cost"] == pytest.approx(-0.1 * fee["line_item_unblended_cost"])
    ]
    for row in (fee, discount):
        assert row["bill_bill_type"] == "Purchase"
        assert row["bill_invoice_id"] == invoice
        assert row["line_item_usage_start_date"] == purchased
        assert row["line_item_usage_end_date"] == purchased + timedelta(hours=8760)
    assert fee["line_item_usage_amount"] == 2
    assert fee["reservation_units_per_reservation"] == "8760"
    assert fee["reservation_total_reserved_units"] == "17520"
    for column in (
        "line_item_unblended_rate",
        "line_item_blended_rate",
        "line_item_net_unblended_rate",
        "pricing_term",
        "pricing_unit",
        "pricing_rate_code",
        "pricing_rate_id",
        "pricing_public_on_demand_rate",
        "product_servicecode",
        "product_usagetype",
        "product_product_family",
    ):
        assert fee[column] is None, column
    (purchase,) = [
        row
        for row in read_focus_table(run).to_pylist()
        if row["ChargeCategory"] == "Purchase"
        and row["ChargeFrequency"] == "One-Time"
        and row["ResourceId"] == fee["reservation_reservation_a_r_n"]
    ]
    assert purchase["InvoiceId"] == invoice
    others = {r["bill_invoice_id"] for r in _rows(run) if r["bill_bill_type"] == "Anniversary"}
    assert invoice not in others


def test_savings_plan_usage_rows_carry_the_plan_only_in_savings_plan_columns(
    hourly_run: Path,
) -> None:
    for row in _rows(hourly_run, "SavingsPlanCoveredUsage", "SavingsPlanNegation"):
        assert row["pricing_purchase_option"] is None
        assert row["pricing_offering_class"] is None
        assert row["pricing_lease_contract_length"] is None
        assert row["savings_plan_payment_option"]
        assert row["savings_plan_purchase_term"] == "1yr"
    regions: dict[str, set[str]] = defaultdict(set)
    for row in _rows(hourly_run, *SP_TYPES):
        regions[row["savings_plan_offering_type"]].add(row["savings_plan_region"])
    assert regions == {"ComputeSavingsPlans": {"Any"}, "EC2InstanceSavingsPlans": {REGION}}


@pytest.mark.parametrize("run_name", ["hourly_run", "daily_run"])
def test_negation_is_aggregated_and_cancels_covered_usage(
    run_name: str, request: pytest.FixtureRequest
) -> None:
    run = request.getfixturevalue(run_name)

    def key(row: dict[str, Any]) -> tuple[Any, ...]:
        return (
            row["line_item_usage_start_date"].date()
            if run_name == "daily_run"
            else row["line_item_usage_start_date"],
            row["line_item_usage_account_id"],
            row["savings_plan_savings_plan_a_r_n"],
            row["product_sku"],
            row["line_item_operation"],
            row["line_item_availability_zone"],
        )

    covered: dict[tuple[Any, ...], list[dict[str, Any]]] = defaultdict(list)
    for row in _rows(run, "SavingsPlanCoveredUsage"):
        covered[key(row)].append(row)
    negations = _rows(run, "SavingsPlanNegation")
    assert len({key(row) for row in negations}) == len(negations) == len(covered)
    assert max(len(rows) for rows in covered.values()) > 1, "nothing was aggregated"
    for row in negations:
        matched = covered[key(row)]
        total = sum(_at_rollup_scale(r["line_item_unblended_cost"]) for r in matched)
        if run_name == "daily_run":
            assert _at_rollup_scale(row["line_item_unblended_cost"]) == -total
        else:
            assert row["line_item_unblended_cost"] == pytest.approx(-float(total), abs=1e-12)
        assert row["line_item_usage_amount"] == pytest.approx(
            sum(r["line_item_usage_amount"] for r in matched), rel=1e-12
        )
        assert row["line_item_usage_amount"] > 0
        assert row["line_item_resource_id"] is None
        assert dict(row["resource_tags"]) == {}
        assert dict(row["tags"]) == {}
        assert row["pricing_rate_code"] is None
        rate = float(matched[0]["line_item_unblended_rate"])
        assert float(row["line_item_unblended_rate"]) == -rate
        assert float(row["pricing_public_on_demand_rate"]) == rate
        assert row["pricing_public_on_demand_cost"] == 0.0
        assert row["savings_plan_savings_plan_rate"] == 0.0
        assert row["savings_plan_savings_plan_effective_cost"] == 0.0
        assert row["line_item_line_item_description"] == (
            f"SavingsPlanNegation used by AccountId : {ACCOUNT} and UsageSku : {row['product_sku']}"
        )
    identities = [
        (row["identity_line_item_id"], row["identity_time_interval"]) for row in _rows(run)
    ]
    assert len(identities) == len(set(identities))


def test_negation_totals_are_summed_in_decimal_from_the_allocation() -> None:
    hour = datetime(2024, 1, 1, tzinfo=UTC)
    base = AllocatedUsageRow(
        usage_start=hour,
        usage_end=hour + timedelta(hours=1),
        resource_id="i-0",
        account_id=ACCOUNT,
        region=REGION,
        availability_zone=ZONE,
        service="ec2",
        product_code="AmazonEC2",
        usage_type="BoxUsage:m5.large",
        operation="RunInstances",
        pricing_unit="Hrs",
        instance_type="m5.large",
        interval_idx=0,
        usage_component="instance",
        line_item_type="SavingsPlanNegation",
        pricing_term="OnDemand",
        quantity=Decimal("1"),
        unblended_rate=Decimal("-0.1"),
        unblended_cost=Decimal("-0.1"),
        public_on_demand_rate=Decimal(0),
        public_on_demand_cost=Decimal(0),
        effective_cost=Decimal(0),
        commitment_arn="arn:plan",
    )
    # Ten 0.1 costs add to 0.9999999999999999 in floating point.
    rows = [replace(base, resource_id=f"i-{n}") for n in range(10)]
    others, (negation,) = _aggregate_negations(rows, daily=False)
    assert others == []
    assert negation.unblended_cost == Decimal("-1.0")
    assert float(negation.unblended_cost) == -1.0
    assert negation.quantity == Decimal(10)


@pytest.mark.parametrize("run_name", ["hourly_run", "daily_run"])
def test_recurring_fee_shape_and_used_commitment(
    run_name: str, request: pytest.FixtureRequest
) -> None:
    run = request.getfixturevalue(run_name)
    recurring = _rows(run, "SavingsPlanRecurringFee")
    for row in recurring:
        assert row["pricing_offering_class"] == "standard"
        assert row["line_item_operation"] is None
        assert row["product_operation"] is None
        assert row["product_region_code"] is None
        assert row["product_location"] == "Any"
        assert row["product_location_type"] == "AWS Region"
        assert dict(row["product"])["region"] == "global"
        assert row["product_product_family"] == "ComputeSavingsPlans"
        assert row["pricing_unit"] == "Hrs"
    used = sum(row["savings_plan_used_commitment"] for row in recurring)
    effective = sum(
        row["savings_plan_savings_plan_effective_cost"]
        for row in _rows(run, "SavingsPlanCoveredUsage")
    )
    assert used == pytest.approx(effective, rel=1e-9)

    (upfront,) = _rows(run, "SavingsPlanUpfrontFee")
    assert upfront["pricing_offering_class"] is None
    assert upfront["product_product_family"] == "Savings Plan"
    assert upfront["savings_plan_region"] == "Any"
    assert upfront["reservation_subscription_id"] is None


def test_purchase_rows_reach_a_restated_bill_one_hour_after_their_start(tmp_path: Path) -> None:
    lag = 2
    scenario = _scenario(
        discount=None,
        marketplace_subscriptions=[
            {
                "name": "scanner",
                "product_name": "Example Scanner",
                "seller": "Example LLC",
                "monthly_fee": "10.00",
                "start_hour": 4,
            }
        ],
        output={
            "cur": {
                "restated_bill": {
                    "enabled": True,
                    "snapshot_interval_hours": 1,
                    "late_arrival_lag_hours": lag,
                    "post_close_days": 1,
                }
            }
        },
    )
    run = _run(tmp_path, scenario)
    seen: dict[str, datetime] = {}
    for manifest_path in sorted((run / "cur2" / "metadata").glob("*/*/*.json")):
        manifest = json.loads(manifest_path.read_text())
        if manifest["final"]:
            continue
        snapshot = datetime.fromisoformat(manifest["snapshotTime"]).replace(tzinfo=None)
        data = list((run / "cur2" / "data").glob(f"*/{manifest_path.parent.name}/*.parquet"))
        assert len(data) == 1
        for row in pq.read_table(data[0], partitioning=None).to_pylist():
            if row["line_item_line_item_type"] == "Fee":
                code = row["line_item_product_code"]
                seen[code] = min(seen.get(code, snapshot), snapshot)
    fees = {
        row["line_item_product_code"]: row["line_item_usage_start_date"]
        for row in _rows(run, "Fee")
    }
    assert len(fees) == 2
    assert seen == {code: start + timedelta(hours=1 + lag) for code, start in fees.items()}


@pytest.mark.parametrize(("bill_type", "visible"), [("Purchase", True), ("Anniversary", False)])
def test_snapshot_filter_releases_only_purchases_by_start(bill_type: str, visible: bool) -> None:
    start = datetime(2024, 1, 1, tzinfo=UTC)
    table = pa.table(
        {
            "bill_bill_type": [bill_type],
            "bill_invoice_id": ["1"],
            "line_item_product_code": ["AmazonEC2"],
            "line_item_usage_start_date": [start],
            "line_item_usage_end_date": [start + timedelta(days=365)],
        }
    )

    def rows_at(hours: int) -> int:
        return filter_snapshot_table(
            table,
            snapshot_time=start + timedelta(hours=hours),
            close_time=start + timedelta(days=31),
            tail_start_row=None,
            late_arrival_lag_hours=3,
            service_lag_hours={},
        ).num_rows

    assert rows_at(3) == 0
    assert rows_at(4) == int(visible)
