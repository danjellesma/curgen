"""CUR 2.0 and FOCUS describe the same fee with the same region and charge period.

Both files come from one ledger, but each renderer builds its own fee, tax and
adjustment rows. These tests run teaching scenarios with both outputs and match
those rows one to one on account, cost, region and period.

Two spellings differ by design. FOCUS ends every charge period exclusively, so
a CUR 2.0 end of 23:59:59 is the next midnight. A Savings Plan's recurring fee
has a blank region code in CUR 2.0, with ``global`` in the ``product`` map.
"""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, NamedTuple

import pytest

from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.focus_files import read_focus_table
from curgen.observers.cur2 import CUR2Observer
from curgen.observers.focus import FocusObserver
from curgen.scenario import load_scenario

TEACHING = Path(__file__).parent.parent / "scenarios" / "teaching"

JAN = datetime(2024, 1, 1, tzinfo=UTC)
FEB = datetime(2024, 2, 1, tzinfo=UTC)
MAR = datetime(2024, 3, 1, tzinfo=UTC)

#: Scenario -> the kinds of row it must produce, so no comparison is empty.
SCENARIOS: dict[str, set[str]] = {
    "billing_adjustments": {"Credit", "Refund", "Tax"},
    "commitment_anomalies": {"SavingsPlanRecurringFee"},
    "consolidated_commitments": {"SavingsPlanRecurringFee"},
    "convertible_exchange": {"Fee", "RIFee"},
    "dynamodb_reserved_capacity": {"Fee", "RIFee"},
    "edp_discount": {"SavingsPlanRecurringFee"},
    "marketplace": {"SavingsPlanRecurringFee", "Marketplace fee"},
    "reserved_instances": {"Fee", "RIFee"},
    "savings_plans": {"SavingsPlanRecurringFee"},
    "spot_instances": {"SavingsPlanRecurringFee"},
    "support_plans": {"Support"},
}

_FOCUS_ADJUSTMENTS = {"Credit": "Credit", "Adjustment": "Refund", "Tax": "Tax"}


class Charge(NamedTuple):
    """The parts of a fee row both formats must agree on."""

    kind: str
    account: str
    cost: float
    region: str | None
    start: datetime
    end: datetime


class Run(NamedTuple):
    """One scenario's rows in both formats."""

    cur: list[dict[str, Any]]
    focus: list[dict[str, Any]]


def _cur_charge(row: dict[str, Any]) -> Charge | None:
    """The row as a :class:`Charge`, or ``None`` for ordinary usage."""
    kind = row["line_item_line_item_type"]
    if row["line_item_product_code"].startswith("AWSSupport") and kind == "Usage":
        kind = "Support"
    elif row["bill_billing_entity"] == "AWS Marketplace" and kind == "Fee":
        kind = "Marketplace fee"
    elif kind not in {
        "Credit",
        "Fee",
        "Refund",
        "RIFee",
        "SavingsPlanRecurringFee",
        "SavingsPlanUpfrontFee",
        "Tax",
    }:
        return None
    net = row["line_item_net_unblended_cost"]
    end = row["line_item_usage_end_date"].replace(tzinfo=UTC)
    if end.second == 59:
        end += timedelta(seconds=1)
    return Charge(
        kind,
        row["line_item_usage_account_id"],
        round(float(row["line_item_unblended_cost"] if net is None else net), 6),
        dict(row["product"]).get("region") or row["product_region_code"] or None,
        row["line_item_usage_start_date"].replace(tzinfo=UTC),
        end,
    )


def _focus_charge(row: dict[str, Any]) -> Charge | None:
    """The row as a :class:`Charge`, or ``None`` for ordinary usage."""
    category = row["ChargeCategory"]
    if category in _FOCUS_ADJUSTMENTS:
        kind = _FOCUS_ADJUSTMENTS[category]
    elif row["ServiceSubcategory"] == "Support":
        kind = "Support"
    elif category != "Purchase":
        return None
    elif row["CommitmentDiscountType"] is None:
        kind = "Marketplace fee"
    else:
        plan = row["CommitmentDiscountType"].endswith("Savings Plan")
        kind = {
            (True, "Recurring"): "SavingsPlanRecurringFee",
            (True, "One-Time"): "SavingsPlanUpfrontFee",
            (False, "Recurring"): "RIFee",
            (False, "One-Time"): "Fee",
        }[plan, row["ChargeFrequency"]]
    return Charge(
        kind,
        row["SubAccountId"],
        round(float(row["BilledCost"]), 6),
        row["RegionId"],
        row["ChargePeriodStart"],
        row["ChargePeriodEnd"],
    )


def _run(name: str, granularity: str, output: Path) -> Run:
    """Run a teaching scenario with both renderers at one granularity."""
    scenario = load_scenario(str(TEACHING / f"{name}.yaml"))
    director = FluxDirector(scenario=scenario, output_dir=output)
    shared: dict[str, Any] = {
        "output_dir": output,
        "world_state": director.world,
        "pricing_loader": director.pricing_loader,
        "interval_ledger": director.interval_ledger,
        "scenario": scenario,
        "commitment_ledger": director.commitment_ledger,
    }
    scenario.output.cur.granularity = granularity  # type: ignore[assignment]
    scenario.output.focus_granularity = granularity  # type: ignore[assignment]
    director.add_observer(CUR2Observer(**shared))
    director.add_observer(FocusObserver(**shared))
    director.run()
    return Run(read_cur2_table(output).to_pylist(), read_focus_table(output).to_pylist())


@pytest.fixture(scope="module", params=["hourly", "daily"])
def granularity(request: pytest.FixtureRequest) -> str:
    """The row granularity both formats are written at."""
    return str(request.param)


@pytest.fixture(scope="module", params=sorted(SCENARIOS))
def scenario_name(request: pytest.FixtureRequest) -> str:
    """The teaching scenario under test."""
    return str(request.param)


@pytest.fixture(scope="module")
def run(scenario_name: str, granularity: str, tmp_path_factory: pytest.TempPathFactory) -> Run:
    """The scenario's rows in both formats."""
    return _run(scenario_name, granularity, tmp_path_factory.mktemp(scenario_name))


def test_fee_rows_share_region_and_charge_period(run: Run, scenario_name: str) -> None:
    """Every fee, tax and adjustment row has a FOCUS twin with the same region and period."""
    # An All Upfront commitment's zero recurring fee has no FOCUS purchase row.
    cur = Counter(c for row in run.cur if (c := _cur_charge(row)) and c.cost)
    focus = Counter(c for row in run.focus if (c := _focus_charge(row)))
    assert {charge.kind for charge in cur} >= SCENARIOS[scenario_name]
    assert focus == cur


def test_savings_plan_fee_and_unused_rows_are_global(run: Run, scenario_name: str) -> None:
    """A plan's recurring fee and unused commitment belong to no region, whatever the plan."""
    fees = [r for r in run.cur if r["line_item_line_item_type"] == "SavingsPlanRecurringFee"]
    if "SavingsPlanRecurringFee" not in SCENARIOS[scenario_name]:
        assert not fees
        return
    assert {r["product_location"] for r in fees} == {"Any"}
    plan_rows = [
        r
        for r in run.focus
        if (r["CommitmentDiscountType"] or "").endswith("Savings Plan")
        and (r["CommitmentDiscountStatus"] == "Unused" or r["ChargeFrequency"] == "Recurring")
    ]
    assert {r["CommitmentDiscountStatus"] for r in plan_rows} == {"Unused", None}
    assert {(r["RegionId"], r["RegionName"]) for r in plan_rows} == {("global", "Any")}
    # An unused row lies inside its plan's fee period. A daily one can be shorter: it
    # spans only the hours that left commitment unused.
    fee_periods = {
        (
            r["savings_plan_savings_plan_a_r_n"],
            r["line_item_usage_start_date"].replace(tzinfo=UTC),
            r["line_item_usage_end_date"].replace(tzinfo=UTC),
        )
        for r in fees
    }
    for row in plan_rows:
        assert any(
            arn == row["CommitmentDiscountId"]
            and start <= row["ChargePeriodStart"] < row["ChargePeriodEnd"] <= end
            for arn, start, end in fee_periods
        )


def test_no_description_names_an_unknown_region(run: Run) -> None:
    """A charge without a region leaves it out of the description."""
    assert not [r for r in run.focus if "Unknown Region" in r["ChargeDescription"]]


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("billing_adjustments", {("Tax", JAN, FEB), ("Tax", FEB, MAR), ("Refund", JAN, FEB)}),
        ("support_plans", {("Support", JAN, FEB)}),
        (
            "marketplace",
            {
                ("Marketplace fee", datetime(2024, 1, 30, 12, tzinfo=UTC), FEB),
                ("Marketplace fee", FEB, MAR),
            },
        ),
        (
            "reserved_instances",
            {
                (
                    "Fee",
                    datetime(2024, 1, 2, 12, tzinfo=UTC),
                    datetime(2025, 1, 1, 12, tzinfo=UTC),
                )
            },
        ),
    ],
)
def test_focus_periods_are_the_whole_billed_interval(
    name: str, expected: set[tuple[str, datetime, datetime]], tmp_path: Path
) -> None:
    """The exact FOCUS periods, so both formats cannot drift together."""
    charges = [c for row in _run(name, "hourly", tmp_path).focus if (c := _focus_charge(row))]
    kinds = {kind for kind, _, _ in expected}
    assert {(c.kind, c.start, c.end) for c in charges if c.kind in kinds} == expected
