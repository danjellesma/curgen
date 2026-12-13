"""CUR 2.0 and ground-truth output for the scenario's AWS Support plan (issue #59).

Stage 1 pinned the ``support:`` model and the monthly fee maths
(``tests/test_support.py``). These tests pin what the renderers do with it, on
the Parquet and JSONL a real :class:`~curgen.director.FluxDirector` run writes:

* no ``support`` block, or ``plan: none``, emits no support row and no
  ``support_charge`` record;
* a plan bills one ``Usage`` row per billing period with the plan's product
  code, description and account, the minimum fee when the base is small, and the
  tiered fee when it is not;
* the fee base is the period's *gross* AWS charges: a scenario discount nets the
  rendered support line and adds its own discount row, but never shrinks the base;
* an aggregated plan (Enterprise) sums the payer family, a per-account plan
  (Business) does not;
* Marketplace spend is excluded unless ``include_marketplace`` opts in, and
  credits reduce the base only with ``include_credits``;
* ground truth's tier breakdown reconciles to the gross and net fee.

Every test wires the observers exactly as the CLI does, so the assertions are
ones a consumer of the output would run.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pyarrow as pa  # type: ignore[import-untyped]
import pytest

from curgen.adjustments import resolve_adjustments
from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.discounts import resolve_discount
from curgen.marketplace import resolve_marketplace_subscriptions
from curgen.observers.cur2 import CUR2Observer
from curgen.observers.ground_truth import GroundTruthObserver
from curgen.scenario import ScenarioConfig, load_scenario, resolve_payer_account_ids
from curgen.support import resolve_support

PAYER = "100000000001"
MEMBER = "100000000002"
REGION = "us-east-1"
START = "2024-01-01T00:00:00"
JAN = datetime(2024, 1, 1, tzinfo=UTC)
FEB = datetime(2024, 2, 1, tzinfo=UTC)
TEACHING_PATH = Path(__file__).parent.parent / "scenarios" / "teaching" / "support_plans.yaml"


# --------------------------------------------------------------------------- helpers


def _accounts(*, family: bool = False) -> list[dict[str, Any]]:
    """The scenario's accounts: one payer, or a payer and a member it owns."""
    payer: dict[str, Any] = {"id": PAYER, "name": "Management", "regions": [REGION]}
    if not family:
        return [payer]
    return [
        payer,
        {
            "id": MEMBER,
            "name": "Production",
            "payer_account_id": PAYER,
            "regions": [REGION],
        },
    ]


def _scenario(
    *,
    support: dict[str, Any] | None = None,
    discount: dict[str, Any] | None = None,
    credits: list[dict[str, Any]] | None = None,
    marketplace: list[dict[str, Any]] | None = None,
    accounts: list[dict[str, Any]] | None = None,
    baseline: list[dict[str, Any]] | None = None,
    hours: int = 24,
) -> ScenarioConfig:
    """A small scenario, varying only what a support test needs.

    The default is one ``m5.large`` baseline instance in one account for a day,
    so the gross AWS base is ``$2.304`` -- below every plan minimum.
    """
    data: dict[str, Any] = {
        "scenario_name": "support-output",
        "company": "Test Corp",
        "seed": 42,
        "simulation": {
            "start_date": START,
            "duration_hours": hours,
            "accounts": accounts if accounts is not None else _accounts(),
        },
        "baseline": {
            "resources": baseline
            if baseline is not None
            else [
                {
                    "service": "ec2",
                    "account_id": PAYER,
                    "count": 1,
                    "instance_type": "m5.large",
                    "state": "running",
                }
            ]
        },
        "marketplace_subscriptions": marketplace or [],
        "credits": credits or [],
    }
    if support is not None:
        data["support"] = support
    if discount is not None:
        data["discount"] = discount
    return ScenarioConfig.model_validate(data)


def _run(
    tmp_path: Path, scenario: ScenarioConfig, name: str = "run"
) -> tuple[pa.Table, list[dict[str, Any]]]:
    """Run ``scenario`` with the CLI's observers and read both outputs back."""
    output_dir = tmp_path / name
    director = FluxDirector(scenario=scenario, output_dir=output_dir)
    director.add_observer(
        CUR2Observer(
            output_dir=output_dir,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
            interval_ledger=director.interval_ledger,
            scenario=scenario,
            commitment_ledger=director.commitment_ledger,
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
    return read_cur2_table(output_dir), _ground_truth(output_dir)


def _ground_truth(root: Path) -> list[dict[str, Any]]:
    """Every ground-truth record, in file then line order."""
    return [
        json.loads(line)
        for path in sorted((root / "ground_truth").glob("*.jsonl"))
        for line in path.read_text().splitlines()
        if line.strip()
    ]


def _support_rows(table: pa.Table) -> list[dict[str, Any]]:
    """Every CUR row whose product code is an AWS Support one, in file order."""
    return [
        row
        for row in table.to_pylist()
        if str(row["line_item_product_code"]).startswith("AWSSupport")
    ]


def _support_charges(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every ground-truth ``support_charge`` record."""
    return [record for record in records if record["event_type"] == "support_charge"]


def _one_support_charge(records: list[dict[str, Any]]) -> dict[str, Any]:
    """The run's single ``support_charge`` record."""
    charges = _support_charges(records)
    assert len(charges) == 1
    return charges[0]


# --------------------------------------------------------------------------- off by default


@pytest.mark.parametrize(
    "support",
    [None, {"plan": "none"}],
    ids=["no-block", "plan-none"],
)
def test_support_is_off_by_default(tmp_path: Path, support: dict[str, Any] | None) -> None:
    """No block, or ``plan: none``, emits no support row and no answer key."""
    table, records = _run(tmp_path, _scenario(support=support))

    assert _support_rows(table) == []
    assert _support_charges(records) == []


# --------------------------------------------------------------------------- the fee


def test_developer_plan_bills_its_minimum(tmp_path: Path) -> None:
    """A low base pays the Developer minimum as one January Usage row."""
    scenario = _scenario(support={"plan": "developer"}, hours=720)
    table, _ = _run(tmp_path, scenario)

    rows = _support_rows(table)
    assert len(rows) == 1
    row = rows[0]
    assert row["line_item_product_code"] == "AWSSupportDeveloper"
    assert row["line_item_line_item_type"] == "Usage"
    assert row["line_item_usage_type"] == "Dollar"
    assert row["line_item_operation"] == "Support"
    assert row["line_item_line_item_description"] == "AWS Support (Developer)"
    assert row["line_item_usage_account_id"] == PAYER
    assert row["line_item_unblended_cost"] == 29.0
    assert row["line_item_net_unblended_cost"] == 29.0
    assert row["discount_total_discount"] is None
    assert row["line_item_resource_id"] is None
    assert row["line_item_usage_amount"] == 1.0
    assert row["pricing_unit"] == "Dollar"
    assert row["product_pricing_unit"] == "Dollar"
    assert row["product_product_family"] == "Support"
    assert row["pricing_term"] == "On-Demand"
    # The charge period is the simulated window; the bill stays the whole month.
    assert row["line_item_usage_start_date"] == JAN
    assert row["line_item_usage_end_date"] == datetime(2024, 1, 31, tzinfo=UTC)
    assert row["bill_billing_period_start_date"] == JAN
    assert row["bill_billing_period_end_date"] == FEB


def test_discount_nets_the_support_line_but_not_the_fee_base(tmp_path: Path) -> None:
    """A 10% EDP keeps the base gross and adds one negative support discount row."""
    scenario = _scenario(support={"plan": "developer"}, discount={"percent": 10}, hours=720)
    table, records = _run(tmp_path, scenario)

    rows = _support_rows(table)
    assert [row["line_item_line_item_type"] for row in rows] == ["Usage", "EdpDiscount"]
    charge, discount_row = rows
    assert charge["line_item_unblended_cost"] == pytest.approx(29.0)
    assert charge["line_item_net_unblended_cost"] == pytest.approx(26.1)
    assert charge["discount_total_discount"] == pytest.approx(-2.9)
    assert discount_row["line_item_unblended_cost"] == pytest.approx(-2.9)
    assert discount_row["line_item_net_unblended_cost"] == pytest.approx(0.0)

    record = _one_support_charge(records)
    assert record["fee"] == pytest.approx(29.0)
    assert record["net_fee"] == pytest.approx(26.1)
    assert record["discount_rate"] == pytest.approx(0.1)
    assert record["gross_base"] == pytest.approx(69.12)
    # The base is the gross charges, not the after-discount ones.
    assert record["fee_base"] == pytest.approx(69.12)
    assert record["credits_applied"] == 0.0


def test_enterprise_aggregates_the_payer_family(tmp_path: Path) -> None:
    """An aggregated plan bills the payer on both accounts' gross usage."""
    scenario = _scenario(
        support={"plan": "enterprise"},
        accounts=_accounts(family=True),
        baseline=[
            {
                "service": "ec2",
                "account_id": PAYER,
                "count": 1,
                "instance_type": "m5.large",
                "state": "running",
            },
            {
                "service": "ec2",
                "account_id": MEMBER,
                "count": 1,
                "instance_type": "m5.large",
                "state": "running",
            },
        ],
    )
    table, records = _run(tmp_path, scenario)

    rows = [row for row in _support_rows(table) if row["line_item_line_item_type"] == "Usage"]
    assert len(rows) == 1
    assert rows[0]["line_item_product_code"] == "AWSSupportEnterprise"
    assert rows[0]["line_item_usage_account_id"] == PAYER
    assert rows[0]["line_item_unblended_cost"] == 15000.0

    record = _one_support_charge(records)
    assert record["fee"] == 15000.0
    assert record["tiered_fee"] == pytest.approx(4.608 * 0.10)
    # One m5.large in each account for 24 hours: $0.096 * 24 * 2.
    assert record["fee_base"] == pytest.approx(4.608, rel=1e-9)


def test_business_plan_bills_one_account_only(tmp_path: Path) -> None:
    """A per-account plan's base is the billing account's own charges."""
    scenario = _scenario(
        support={"plan": "business"},
        accounts=_accounts(family=True),
        baseline=[
            {
                "service": "ec2",
                "account_id": PAYER,
                "count": 1,
                "instance_type": "m5.large",
                "state": "running",
            },
            {
                "service": "ec2",
                "account_id": MEMBER,
                "count": 1,
                "instance_type": "m5.large",
                "state": "running",
            },
        ],
    )
    _, records = _run(tmp_path, scenario)

    record = _one_support_charge(records)
    assert record["fee_base"] == pytest.approx(2.304, rel=1e-9)
    assert record["fee"] == 100.0


def test_marketplace_is_excluded_unless_opted_in(tmp_path: Path) -> None:
    """Third-party spend joins the fee base only with ``include_marketplace``."""
    marketplace = [
        {
            "name": "observability",
            "product_name": "Acme Observability Pro",
            "seller": "Acme Monitoring, Inc.",
            "hourly_fee": "0.50",
        }
    ]
    default_scenario = _scenario(
        support={"plan": "developer"}, marketplace=marketplace, baseline=[]
    )
    included_scenario = _scenario(
        support={"plan": "developer", "include_marketplace": True},
        marketplace=marketplace,
        baseline=[],
    )

    _, default_records = _run(tmp_path, default_scenario, name="default")
    _, included_records = _run(tmp_path, included_scenario, name="included")

    default = _one_support_charge(default_records)
    included = _one_support_charge(included_records)
    assert default["fee_base"] == 0.0
    assert included["fee_base"] == pytest.approx(12.0, rel=1e-9)  # $0.50 * 24h


def test_credits_reduce_the_base_only_when_included(tmp_path: Path) -> None:
    """``include_credits`` decides whether a declared credit shrinks the base."""
    credit = [{"name": "support-credit", "amount": "5.00"}]
    ignored_scenario = _scenario(support={"plan": "developer"}, credits=credit, hours=720)
    applied_scenario = _scenario(
        support={"plan": "developer", "include_credits": True}, credits=credit, hours=720
    )

    _, ignored_records = _run(tmp_path, ignored_scenario, name="ignored")
    _, applied_records = _run(tmp_path, applied_scenario, name="applied")

    ignored = _one_support_charge(ignored_records)
    applied = _one_support_charge(applied_records)
    assert ignored["gross_base"] == pytest.approx(69.12)
    assert ignored["credits_applied"] == 0.0
    assert ignored["fee_base"] == pytest.approx(ignored["gross_base"])
    assert applied["gross_base"] == pytest.approx(69.12)
    assert applied["credits_applied"] > 0
    assert applied["fee_base"] == pytest.approx(applied["gross_base"] - applied["credits_applied"])


def test_tier_breakdown_reconciles_the_teaching_scenario(tmp_path: Path) -> None:
    """The teaching scenario's tiers, base and discount reconcile to its fee."""
    scenario = load_scenario(TEACHING_PATH)
    assert resolve_support(scenario) is not None
    table, records = _run(tmp_path, scenario, name="teaching")

    rows = _support_rows(table)
    assert [row["line_item_line_item_type"] for row in rows] == ["Usage", "EdpDiscount"]
    charge, discount_row = rows
    assert charge["line_item_unblended_cost"] == pytest.approx(15596.064)
    assert charge["line_item_net_unblended_cost"] == pytest.approx(14816.2608)
    assert discount_row["line_item_unblended_cost"] == pytest.approx(-779.8032)

    record = _one_support_charge(records)
    assert record["gross_base"] == pytest.approx(158515.20)
    assert record["fee_base"] == pytest.approx(158515.20)
    assert record["credits_applied"] == 0.0
    assert record["discount_rate"] == pytest.approx(0.05)
    assert record["fee"] == pytest.approx(15596.064)
    assert record["net_fee"] == pytest.approx(14816.2608)
    assert record["minimum_fee"] == 15000.0
    assert len(record["tiers"]) == 4
    assert sum(tier["amount"] for tier in record["tiers"]) == pytest.approx(record["tiered_fee"])
    assert record["fee"] == pytest.approx(max(record["minimum_fee"], record["tiered_fee"]))
