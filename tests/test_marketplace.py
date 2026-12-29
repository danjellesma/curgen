"""AWS Marketplace subscriptions in CUR 2.0, FOCUS and ground truth.

A FinOps tool that separates Marketplace spend, or checks that it is excluded
from discounts and commitments, needs Marketplace rows to test against. These
tests pin the shape those tools rely on:

* Marketplace rows bill under ``bill_billing_entity = "AWS Marketplace"`` with
  the seller as ``line_item_legal_entity`` and the listing's product code, and
  AWS's own rows are untouched.
* An hourly subscription is one ``Usage`` row per active hour; a monthly one is
  a ``Fee`` at the start and at every later month start, each in its own
  billing period.
* No Savings Plan or Reserved Instance ever covers a Marketplace row, even when
  the plan has unused commitment.
* FOCUS carries the same charges, with the seller as ``ServiceProviderName``.
* Ground truth's events integrate to its checkpoints, and the checkpoints'
  Marketplace run rate matches the bill.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb
import pytest
from pydantic import ValidationError

from curgen import cli
from curgen.director import FluxDirector
from curgen.focus_files import focus_filename
from curgen.marketplace import (
    MARKETPLACE_BILLING_ENTITY,
    MarketplacePricing,
    default_product_code,
    marketplace_charges,
    resolve_marketplace_subscriptions,
)
from curgen.observers.cur2 import CUR2Observer
from curgen.observers.focus import FocusObserver
from curgen.observers.ground_truth import GroundTruthObserver
from curgen.scenario import ScenarioConfig, load_scenario, resolve_payer_account_ids
from tests.test_ground_truth_reconciliation import _reconciliation_errors

SCENARIO_PATH = Path(__file__).parent.parent / "scenarios" / "teaching" / "marketplace.yaml"
ACCOUNT = "200000000000"
OBSERVABILITY = "Acme Observability Pro"
SCANNER = "Example Vulnerability Scanner"
TOLERANCE = 1e-6
#: ``line_item_usage_start_date`` as a UTC string. Formatting in SQL keeps the
#: timestamps out of Python, which older duckdb releases cannot do without pytz.
_START = "strftime(line_item_usage_start_date, '%Y-%m-%dT%H:%M:%S')"


_SUBSCRIPTION = {"name": "x", "product_name": "P", "seller": "S", "hourly_fee": "1"}


def _scenario(**overrides: Any) -> ScenarioConfig:
    """The teaching scenario, with top-level keys replaced by ``overrides``."""
    raw = load_scenario(str(SCENARIO_PATH)).model_dump(mode="json", exclude_none=True)
    raw.update(overrides)
    return ScenarioConfig.model_validate(raw)


def _minimal(subscriptions: list[dict[str, Any]], **simulation: Any) -> dict[str, Any]:
    """A raw one-account scenario holding only ``subscriptions``."""
    return {
        "company": "Test Corp",
        "seed": 1,
        "simulation": {
            "start_date": "2024-01-01T00:00:00",
            "duration_hours": 48,
            "accounts": [{"id": ACCOUNT, "name": "Prod", "regions": ["us-east-1", "eu-west-1"]}],
            **simulation,
        },
        "marketplace_subscriptions": subscriptions,
    }


def _run(scenario: ScenarioConfig, output_dir: Path) -> Path:
    """Run ``scenario`` with every observer wired the way the CLI wires them."""
    director = FluxDirector(scenario=scenario, output_dir=output_dir)
    for observer in (
        CUR2Observer(
            output_dir=output_dir,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
            interval_ledger=director.interval_ledger,
            scenario=scenario,
            commitment_ledger=director.commitment_ledger,
        ),
        FocusObserver(
            output_dir=output_dir,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
            interval_ledger=director.interval_ledger,
            scenario=scenario,
            commitment_ledger=director.commitment_ledger,
        ),
        GroundTruthObserver(
            output_dir=output_dir,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
            commitment_ledger=director.commitment_ledger,
            payer_account_ids=resolve_payer_account_ids(scenario.simulation.accounts),
            marketplace_subscriptions=resolve_marketplace_subscriptions(scenario),
        ),
    ):
        director.add_observer(observer)
    director.run()
    return output_dir


def _cur(output_dir: Path, query: str) -> list[tuple[Any, ...]]:
    """Run ``query`` against the run's CUR 2.0 rows, exposed as ``cur``."""
    con = duckdb.connect()
    con.execute("SET TimeZone = 'UTC'")
    con.execute(
        "CREATE VIEW cur AS SELECT * FROM read_parquet("
        f"'{output_dir}/cur2/data/*/*.parquet', hive_partitioning = true)"
    )
    return con.execute(query).fetchall()


def _focus(output_dir: Path, query: str) -> list[tuple[Any, ...]]:
    """Run ``query`` against the run's FOCUS rows, exposed as ``focus``."""
    con = duckdb.connect()
    con.execute("SET TimeZone = 'UTC'")
    con.execute(
        "CREATE VIEW focus AS SELECT * FROM read_parquet("
        f"'{output_dir}/focus/data/*/*.parquet', hive_partitioning = true)"
    )
    return con.execute(query).fetchall()


def _ground_truth(output_dir: Path) -> list[dict[str, Any]]:
    """Every ground-truth record, in file then line order."""
    return [
        json.loads(line)
        for path in sorted((output_dir / "ground_truth").glob("*.jsonl"))
        for line in path.read_text().splitlines()
        if line.strip()
    ]


@pytest.fixture(scope="module")
def run_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The teaching scenario as shipped: a Compute Savings Plan plus two subscriptions."""
    return _run(load_scenario(str(SCENARIO_PATH)), tmp_path_factory.mktemp("marketplace"))


# --------------------------------------------------------------------------- scenario model


@pytest.mark.parametrize(
    ("overrides", "match"),
    [
        ({"hourly_fee": None}, "exactly one of hourly_fee and monthly_fee"),
        ({"monthly_fee": "10"}, "exactly one of hourly_fee and monthly_fee"),
        ({"start_hour": 5, "end_hour": 5}, "end_hour"),
        ({"product_code": "AmazonEC2"}, "looks like an AWS service code"),
        ({"account_id": "999999999999"}, "not a declared account id"),
        ({"region": "ap-south-1"}, "does not declare"),
        ({"start_hour": 48}, "would never bill"),
    ],
)
def test_subscriptions_that_would_bill_wrongly_are_rejected(
    overrides: dict[str, Any], match: str
) -> None:
    """Mistakes that would bill nothing, or the wrong thing, fail at load time."""
    with pytest.raises(ValidationError, match=match):
        ScenarioConfig.model_validate(_minimal([{**_SUBSCRIPTION, **overrides}]))


def test_duplicate_subscription_names_are_rejected() -> None:
    with pytest.raises(ValidationError, match="unique"):
        ScenarioConfig.model_validate(_minimal([_SUBSCRIPTION, _SUBSCRIPTION]))


class TestResolution:
    """Resolved subscriptions fill defaults deterministically and clamp to the run."""

    def test_defaults(self) -> None:
        scenario = ScenarioConfig.model_validate(
            _minimal([{"name": "x", "product_name": "P", "seller": "S", "hourly_fee": "0.5"}])
        )
        (sub,) = resolve_marketplace_subscriptions(scenario)
        assert sub.account_id == ACCOUNT
        assert sub.region == "us-east-1"
        assert sub.product_code == default_product_code("S", "P")
        assert len(sub.product_code) == 25
        assert sub.product_code.isalnum()
        assert sub.product_code.islower() or sub.product_code.isdigit()
        assert sub.agreement_id.startswith("agmt-")
        assert sub.usage_type == "MP:SoftwareUsage-Hrs"
        assert sub.line_item_type == "Usage"
        assert sub.start_time == datetime(2024, 1, 1, tzinfo=UTC)
        assert sub.end_time == datetime(2024, 1, 3, tzinfo=UTC)
        # Same inputs, same identifiers: nothing here draws on run randomness.
        assert resolve_marketplace_subscriptions(scenario) == (sub,)

    def test_monthly_charges_at_start_and_each_month_start(self) -> None:
        scenario = ScenarioConfig.model_validate(
            _minimal(
                [
                    {
                        "name": "m",
                        "product_name": "P",
                        "seller": "S",
                        "monthly_fee": "100",
                        "start_hour": 3,
                    }
                ],
                start_date="2024-01-31T00:00:00",
                duration_hours=24 * 31,
            )
        )
        (sub,) = resolve_marketplace_subscriptions(scenario)
        assert sub.pricing is MarketplacePricing.MONTHLY
        assert sub.charge_times() == [
            datetime(2024, 1, 31, 3, tzinfo=UTC),
            datetime(2024, 2, 1, tzinfo=UTC),
            datetime(2024, 3, 1, tzinfo=UTC),
        ]
        charges = marketplace_charges((sub,), datetime(2024, 2, 1), datetime(2024, 3, 1))
        assert [charge.amount for charge in charges] == [Decimal(100)]

    def test_end_hour_is_clamped_to_the_run(self) -> None:
        scenario = ScenarioConfig.model_validate(
            _minimal(
                [
                    {
                        "name": "x",
                        "product_name": "P",
                        "seller": "S",
                        "hourly_fee": "1",
                        "end_hour": 500,
                    }
                ]
            )
        )
        (sub,) = resolve_marketplace_subscriptions(scenario)
        assert len(sub.charge_times()) == 48


# --------------------------------------------------------------------------- CUR 2.0


class TestCUR2:
    """The bill a Marketplace-aware tool reads."""

    def test_marketplace_rows_carry_marketplace_identity(self, run_dir: Path) -> None:
        rows = _cur(
            run_dir,
            "SELECT line_item_legal_entity, line_item_line_item_type, line_item_usage_type, "
            "pricing_unit, count(*), round(sum(line_item_unblended_cost), 6), "
            "count(DISTINCT line_item_product_code), bool_and(line_item_resource_id IS NULL) "
            "FROM cur WHERE bill_billing_entity = 'AWS Marketplace' GROUP BY ALL ORDER BY 1",
        )
        assert rows == [
            ("Acme Monitoring, Inc.", "Usage", "MP:SoftwareUsage-Hrs", "Hrs", 72, 54.0, 1, True),
            (
                "Example Security LLC",
                "Fee",
                "MP:MonthlySubscription",
                "Months",
                2,
                2400.0,
                1,
                True,
            ),
        ]

    def test_aws_rows_keep_the_aws_identity(self, run_dir: Path) -> None:
        rows = _cur(
            run_dir,
            "SELECT DISTINCT bill_billing_entity, line_item_legal_entity FROM cur "
            "WHERE line_item_product_code IN ('AmazonEC2', 'ComputeSavingsPlans')",
        )
        assert rows == [("AWS", "Amazon Web Services, Inc.")]

    def test_product_map_names_the_listing(self, run_dir: Path) -> None:
        rows = _cur(
            run_dir,
            "SELECT DISTINCT product['product_name'], product_servicecode = "
            "line_item_product_code FROM cur WHERE bill_billing_entity = 'AWS Marketplace' "
            "ORDER BY 1",
        )
        # The monthly Fee row leaves product_servicecode blank; hourly usage keeps it.
        assert rows == [(OBSERVABILITY, True), (SCANNER, None)]
        # Every AWS row carries its AWS service name, never a listing title.
        assert _cur(
            run_dir,
            "SELECT count(*) FROM cur WHERE bill_billing_entity = 'AWS' "
            "AND (product['product_name'] IS NULL "
            f"OR product['product_name'] IN ({OBSERVABILITY!r}, {SCANNER!r}))",
        ) == [(0,)]

    def test_tags_follow_the_subscription(self, run_dir: Path) -> None:
        rows = _cur(
            run_dir,
            "SELECT DISTINCT line_item_legal_entity, resource_tags['user_team'] FROM cur "
            "WHERE bill_billing_entity = 'AWS Marketplace' ORDER BY 1",
        )
        assert rows == [("Acme Monitoring, Inc.", "platform"), ("Example Security LLC", "security")]

    def test_monthly_fee_lands_in_each_billing_period(self, run_dir: Path) -> None:
        rows = _cur(
            run_dir,
            f"SELECT BILLING_PERIOD, {_START}, line_item_unblended_cost FROM cur "
            "WHERE line_item_line_item_type = 'Fee' AND bill_billing_entity = 'AWS Marketplace' "
            "ORDER BY 2",
        )
        assert rows == [
            ("2024-01", "2024-01-30T12:00:00", 1200.0),
            ("2024-02", "2024-02-01T00:00:00", 1200.0),
        ]

    def test_hourly_subscription_stops_when_cancelled(self, run_dir: Path) -> None:
        ((first, last),) = _cur(
            run_dir,
            f"SELECT min({_START}), max({_START}) FROM cur "
            "WHERE line_item_legal_entity = 'Acme Monitoring, Inc.'",
        )
        assert (first, last) == ("2024-01-30T06:00:00", "2024-02-02T05:00:00")

    def test_savings_plan_never_covers_marketplace(self, run_dir: Path) -> None:
        """The plan has commitment to spare every hour, and still covers no Marketplace row."""
        unused = _cur(
            run_dir,
            "SELECT min(savings_plan_total_commitment_to_date - savings_plan_used_commitment) "
            "FROM cur WHERE line_item_line_item_type = 'SavingsPlanRecurringFee'",
        )
        assert unused[0][0] > 0
        rows = _cur(
            run_dir,
            "SELECT line_item_line_item_type, count(*), "
            "bool_and(savings_plan_savings_plan_a_r_n IS NULL), "
            "bool_and(reservation_reservation_a_r_n IS NULL), "
            "bool_and(CASE WHEN line_item_line_item_type = 'Usage' "
            "THEN pricing_public_on_demand_cost = line_item_unblended_cost "
            "ELSE pricing_public_on_demand_cost = 0 END), "
            "bool_and(pricing_term = 'OnDemand') "
            "FROM cur WHERE bill_billing_entity = 'AWS Marketplace' GROUP BY 1 ORDER BY 1",
        )
        assert rows == [("Fee", 2, True, True, True, True), ("Usage", 72, True, True, True, True)]

    def test_identity_ids_are_valid_and_unique_per_interval(self, run_dir: Path) -> None:
        rows = _cur(
            run_dir,
            "SELECT BILLING_PERIOD, identity_line_item_id, identity_time_interval FROM cur",
        )
        by_period: dict[str, list[tuple[str, str]]] = {}
        for period, line_id, interval in rows:
            assert re.fullmatch(r"[a-z2-7]{52}", line_id)
            by_period.setdefault(period, []).append((line_id, interval))
        for period, pairs in by_period.items():
            assert len(set(pairs)) == len(pairs), period

        usage_ids = [
            line_id
            for (line_id,) in _cur(
                run_dir,
                "SELECT identity_line_item_id FROM cur "
                "WHERE line_item_line_item_type = 'Usage' "
                "AND bill_billing_entity = 'AWS Marketplace'",
            )
        ]
        assert len(usage_ids) == 72
        assert len(set(usage_ids)) == 1

        fees = _cur(
            run_dir,
            "SELECT BILLING_PERIOD, identity_line_item_id FROM cur "
            "WHERE line_item_line_item_type = 'Fee' "
            "AND bill_billing_entity = 'AWS Marketplace' ORDER BY BILLING_PERIOD",
        )
        assert [period for period, _ in fees] == ["2024-01", "2024-02"]
        assert fees[0][1] == fees[1][1]

    def test_without_commitments(self, tmp_path: Path) -> None:
        """The on-demand fast path bills the same Marketplace rows."""
        output = _run(_scenario(commitments=[]), tmp_path)
        rows = _cur(
            output,
            "SELECT line_item_line_item_type, count(*), sum(line_item_unblended_cost) FROM cur "
            "WHERE bill_billing_entity = 'AWS Marketplace' GROUP BY 1 ORDER BY 1",
        )
        assert rows == [("Fee", 2, 2400.0), ("Usage", 72, 54.0)]

    @pytest.mark.parametrize("with_commitments", [True, False])
    def test_daily_aggregation_keeps_totals(self, tmp_path: Path, with_commitments: bool) -> None:
        """Rolled up to days, hourly usage keeps its total and each fee stays one row."""
        scenario = _scenario(
            output={"cur": {"aggregation_enabled": True, "hourly_window_days": 1}},
            **({} if with_commitments else {"commitments": []}),
        )
        output = _run(scenario, tmp_path)
        rows = _cur(
            output,
            "SELECT line_item_line_item_type, count(*), round(sum(line_item_usage_amount), 6), "
            "round(sum(line_item_unblended_cost), 6) FROM cur "
            "WHERE bill_billing_entity = 'AWS Marketplace' GROUP BY 1 ORDER BY 1",
        )
        assert rows[0] == ("Fee", 2, 0.0, 2400.0)
        usage_type, usage_rows, hours, cost = rows[1]
        assert (usage_type, hours, cost) == ("Usage", 72.0, 54.0)
        # Three whole days roll up; the last day keeps its six active hours.
        assert usage_rows == 3 + 6


def test_scenario_without_marketplace_is_unchanged(tmp_path: Path) -> None:
    """No subscriptions: no Marketplace rows, no listing name, no extra checkpoint field."""
    output = _run(_scenario(marketplace_subscriptions=[]), tmp_path)
    assert _cur(
        output,
        "SELECT count(*) FROM cur WHERE bill_billing_entity <> 'AWS' "
        "OR product['product_name'] IN ('Acme Observability Pro', 'Example Vulnerability Scanner')",
    ) == [(0,)]
    checkpoints = [r for r in _ground_truth(output) if r["event_type"] == "hourly_checkpoint"]
    assert checkpoints
    assert all("marketplace_cost" not in r for r in checkpoints)
    readme = (output / "focus" / "README.md").read_text()
    assert "AWS Marketplace" not in readme


# --------------------------------------------------------------------------- FOCUS


class TestFocus:
    """FOCUS carries the same Marketplace charges as CUR 2.0."""

    def test_default_run_writes_the_latest_version(self, run_dir: Path) -> None:
        files = {path.name for path in (run_dir / "focus" / "data").rglob("*.parquet")}
        assert files == {focus_filename("1.5")}

    def test_identity_and_charge_shape(self, run_dir: Path) -> None:
        rows = _focus(
            run_dir,
            "SELECT ServiceProviderName, ServiceName, HostProviderName, InvoiceIssuerName, "
            "ChargeCategory, ChargeFrequency, PricingUnit, count(*), sum(BilledCost), "
            "bool_and(EffectiveCost = BilledCost AND ListCost = BilledCost "
            "AND ContractedCost = BilledCost), bool_and(CommitmentDiscountId IS NULL), "
            "count(ConsumedQuantity) FROM focus "
            "WHERE ServiceProviderName <> 'AWS' GROUP BY ALL ORDER BY 1",
        )
        assert rows == [
            (
                "Acme Monitoring, Inc.",
                OBSERVABILITY,
                None,
                "Amazon Web Services, Inc.",
                "Usage",
                "Usage-Based",
                "Hours",
                72,
                Decimal("54"),
                True,
                True,
                72,
            ),
            (
                "Example Security LLC",
                SCANNER,
                None,
                "Amazon Web Services, Inc.",
                "Purchase",
                "Recurring",
                "Months",
                2,
                Decimal("2400"),
                True,
                True,
                0,
            ),
        ]

    def test_billed_cost_matches_cur_per_period(self, run_dir: Path) -> None:
        cur = _cur(
            run_dir,
            "SELECT BILLING_PERIOD, round(sum(line_item_unblended_cost), 6) FROM cur "
            "GROUP BY 1 ORDER BY 1",
        )
        focus = _focus(
            run_dir,
            "SELECT strftime(BillingPeriodStart, '%Y-%m'), round(sum(BilledCost), 6)::DOUBLE "
            "FROM focus GROUP BY 1 ORDER BY 1",
        )
        assert focus == cur

    def test_invoice_detail_ids_are_unique(self, run_dir: Path) -> None:
        ((total, distinct),) = _focus(
            run_dir, "SELECT count(*), count(DISTINCT InvoiceDetailId) FROM focus"
        )
        assert total == distinct

    def test_readme_explains_marketplace(self, run_dir: Path) -> None:
        assert "## AWS Marketplace" in (run_dir / "focus" / "README.md").read_text()


# --------------------------------------------------------------------------- ground truth


class TestGroundTruth:
    """Ground truth explains every Marketplace step in the bill."""

    def test_events(self, run_dir: Path) -> None:
        events = [
            (r["timestamp"], r["event_type"], r["subscription_name"], r.get("cost_delta"))
            for r in _ground_truth(run_dir)
            if r.get("resource_type") == "marketplace_subscription"
        ]
        assert events == [
            ("2024-01-30T06:00:00Z", "state_change", "observability", 0.75),
            ("2024-01-30T12:00:00Z", "state_change", "vulnerability-scanner", 0.0),
            ("2024-01-30T12:00:00Z", "marketplace_charge", "vulnerability-scanner", None),
            ("2024-02-01T00:00:00Z", "marketplace_charge", "vulnerability-scanner", None),
            ("2024-02-02T06:00:00Z", "state_change", "observability", -0.75),
        ]
        charges = [r for r in _ground_truth(run_dir) if r["event_type"] == "marketplace_charge"]
        assert {(r["amount"], r["billing_entity"], r["seller"]) for r in charges} == {
            (1200.0, MARKETPLACE_BILLING_ENTITY, "Example Security LLC")
        }

    def test_checkpoints_match_the_bill(self, run_dir: Path) -> None:
        """Each hour's Marketplace run rate equals that hour's Marketplace Usage in CUR."""
        billed = dict(
            _cur(
                run_dir,
                f"SELECT {_START}, sum(line_item_unblended_cost) FROM cur "
                "WHERE bill_billing_entity = 'AWS Marketplace' "
                "AND line_item_line_item_type = 'Usage' GROUP BY 1",
            )
        )
        checkpoints = [r for r in _ground_truth(run_dir) if r["event_type"] == "hourly_checkpoint"]
        assert len(checkpoints) == 96
        for checkpoint in checkpoints:
            expected = billed.get(checkpoint["timestamp"].removesuffix("Z"), 0.0)
            assert abs(checkpoint["marketplace_cost"] - expected) < TOLERANCE, checkpoint

    def test_reconciles_with_itself(self, tmp_path: Path) -> None:
        """Baseline plus every state_change delta equals each checkpoint total."""
        output = _run(_scenario(commitments=[]), tmp_path)
        assert _reconciliation_errors(_ground_truth(output)) == []


@pytest.mark.parametrize("scenario", ["marketplace", "edp_discount"])
def test_run_summary_names_the_marketplace_product(
    scenario: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The run summary shows the listing's name, not its opaque product code."""
    path = SCENARIO_PATH.with_name(f"{scenario}.yaml")
    assert cli.main(["run", "--scenario", str(path), "--output", str(tmp_path)]) == 0
    (top,) = [ln for ln in capsys.readouterr().out.splitlines() if "Top services" in ln]
    assert OBSERVABILITY in top
    (run,) = tmp_path.iterdir()
    codes = _cur(
        run,
        "SELECT DISTINCT line_item_product_code FROM cur "
        f"WHERE bill_billing_entity = '{MARKETPLACE_BILLING_ENTITY}'",
    )
    assert codes
    assert not any(code in top for (code,) in codes)
