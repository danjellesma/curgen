"""FOCUS output carries the scenario's AWS Support plan fee.

The fee itself is tested by ``tests/test_support.py`` and CUR 2.0 / ground truth
by ``tests/test_support_output.py``. These tests pin the FOCUS side: one
``Usage`` row per billing period whose costs reconcile with CUR 2.0 on every
supported plan shape, at both granularities and spec versions, and with
discounts, commitments, Marketplace, credits, refunds and tax. A run without a
``support`` block writes no Support row.

The row shape is checked against the same FOCUS allowed values the rest of the
conformance suite uses (``tests/focus_helpers.py``).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from curgen.adjustments import resolve_adjustments
from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.discounts import resolve_discount
from curgen.focus_files import read_focus_table
from curgen.focus_metadata import FOCUS_UNIT_MAP
from curgen.marketplace import resolve_marketplace_subscriptions
from curgen.observers.cur2 import CUR2Observer
from curgen.observers.focus import FocusObserver
from curgen.observers.ground_truth import GroundTruthObserver
from curgen.scenario import ScenarioConfig, load_scenario, resolve_payer_account_ids
from curgen.support import resolve_support
from tests.focus_helpers import SERVICE_CATEGORIES, SERVICE_SUBCATEGORIES

PAYER = "100000000001"
MEMBER = "100000000002"
REGION = "us-east-1"
START = "2024-01-01T00:00:00"
JAN = datetime(2024, 1, 1, tzinfo=UTC)
FEB = datetime(2024, 2, 1, tzinfo=UTC)
MAR = datetime(2024, 3, 1, tzinfo=UTC)
TEACHING_PATH = Path(__file__).parent.parent / "scenarios" / "teaching" / "support_plans.yaml"
TOLERANCE = Decimal("0.000001")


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


def _p5(account_id: str = PAYER, count: int = 1) -> dict[str, Any]:
    """A running ``p5.48xlarge`` baseline: $55.04 an hour."""
    return {
        "service": "ec2",
        "account_id": account_id,
        "count": count,
        "instance_type": "p5.48xlarge",
        "state": "running",
    }


def _scenario(
    *,
    support: dict[str, Any] | None = None,
    discount: dict[str, Any] | None = None,
    credits: list[dict[str, Any]] | None = None,
    refunds: list[dict[str, Any]] | None = None,
    tax: list[dict[str, Any]] | None = None,
    marketplace: list[dict[str, Any]] | None = None,
    commitments: list[dict[str, Any]] | None = None,
    accounts: list[dict[str, Any]] | None = None,
    baseline: list[dict[str, Any]] | None = None,
    hours: int = 24,
    start: str = START,
) -> ScenarioConfig:
    """A small scenario varying only what a support test needs."""
    data: dict[str, Any] = {
        "scenario_name": "focus-support",
        "company": "Test Corp",
        "seed": 42,
        "simulation": {
            "start_date": start,
            "duration_hours": hours,
            "accounts": accounts if accounts is not None else _accounts(),
        },
        "baseline": {"resources": baseline if baseline is not None else [_p5()]},
        "marketplace_subscriptions": marketplace or [],
        "credits": credits or [],
        "refunds": refunds or [],
        "tax": tax or [],
        "commitments": commitments or [],
    }
    if support is not None:
        data["support"] = support
    if discount is not None:
        data["discount"] = discount
    return ScenarioConfig.model_validate(data)


def _run(
    tmp_path: Path,
    scenario: ScenarioConfig,
    *,
    name: str = "run",
    versions: tuple[str, ...] = ("1.5",),
    granularity: str = "hourly",
    ground_truth: bool = False,
) -> tuple[
    Path,
    list[dict[str, Any]],
    dict[str, list[dict[str, Any]]],
    list[dict[str, Any]],
]:
    """Run a scenario with CUR 2.0, FOCUS and optionally ground truth."""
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
        FocusObserver(
            output_dir=output_dir,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
            interval_ledger=director.interval_ledger,
            scenario=scenario,
            commitment_ledger=director.commitment_ledger,
            versions=list(versions),
            granularity=granularity,
        )
    )
    if ground_truth:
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
    cur_rows = read_cur2_table(output_dir).to_pylist()
    focus_rows = {
        version: read_focus_table(output_dir, version=version).to_pylist() for version in versions
    }
    records: list[dict[str, Any]] = []
    if ground_truth:
        records = [
            json.loads(line)
            for path in sorted((output_dir / "ground_truth").glob("*.jsonl"))
            for line in path.read_text().splitlines()
            if line.strip()
        ]
    return output_dir, cur_rows, focus_rows, records


def _total(rows: list[dict[str, Any]], column: str) -> Decimal:
    """Sum one numeric column exactly across rows."""
    return sum((Decimal(str(row[column])) for row in rows), Decimal(0))


def _cur_total(rows: list[dict[str, Any]], column: str) -> Decimal:
    """Sum one CUR numeric column, ignoring nulls."""
    return sum(
        (Decimal(str(row[column])) for row in rows if row[column] is not None),
        Decimal(0),
    )


def _assert_close(actual: Decimal, expected: Decimal) -> None:
    """Costs agree to the micro-dollar CURGen writes."""
    assert abs(actual - expected) <= TOLERANCE, (actual, expected)


def _assert_totals_match(cur_rows: list[dict[str, Any]], focus_rows: list[dict[str, Any]]) -> None:
    """FOCUS's billed and list totals equal CUR 2.0's."""
    _assert_close(
        _total(focus_rows, "BilledCost"),
        _cur_total(cur_rows, "line_item_unblended_cost"),
    )
    _assert_close(
        _total(focus_rows, "ListCost"),
        _cur_total(cur_rows, "pricing_public_on_demand_cost"),
    )


def _support_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every FOCUS row whose service subcategory is Support, in file order."""
    return [
        row
        for row in rows
        if row["ServiceCategory"] == "Management and Governance"
        and row["ServiceSubcategory"] == "Support"
    ]


def _cur_support_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every CUR row whose product code is an AWS Support one."""
    return [row for row in rows if str(row["line_item_product_code"]).startswith("AWSSupport")]


def _assert_row_conforms(row: dict[str, Any]) -> None:
    """The row passes the shared FOCUS allowed-value helpers."""
    assert row["ServiceCategory"] in SERVICE_CATEGORIES
    assert row["ServiceSubcategory"] in SERVICE_SUBCATEGORIES[row["ServiceCategory"]]
    units = set(FOCUS_UNIT_MAP.values())
    assert row["PricingUnit"] in units
    assert row["ConsumedUnit"] in units
    assert row["ChargeFrequency"] in {"Usage-Based", "Recurring", "One-Time"}
    assert row["ChargeCategory"] == "Usage"
    assert row["PricingCategory"] == "Standard"
    assert row["ChargeDescription"]
    assert row["BillingAccountName"]
    assert row["SubAccountName"]
    assert row["HostProviderName"] == "AWS"
    assert row["ServiceProviderName"] == "AWS"
    assert row["InvoiceIssuerName"] == "Amazon Web Services, Inc."


def _assert_support_row_shape(
    row: dict[str, Any],
    *,
    service_name: str,
    product_code: str,
    plan: str,
    gross: Decimal,
    net: Decimal | None = None,
    account_id: str = PAYER,
    charge_start: datetime = JAN,
    charge_end: datetime = FEB,
    billing_start: datetime = JAN,
    billing_end: datetime = FEB,
) -> None:
    """One Support row's complete FOCUS shape and costs."""
    _assert_row_conforms(row)
    assert row["ServiceName"] == service_name
    assert row["ChargeCategory"] == "Usage"
    assert row["ChargeFrequency"] == "Usage-Based"
    assert row["PricingCategory"] == "Standard"
    assert row["PricingUnit"] == "Months"
    assert row["ConsumedUnit"] == "Months"
    assert Decimal(str(row["PricingQuantity"])) == Decimal(1)
    assert Decimal(str(row["ConsumedQuantity"])) == Decimal(1)
    assert row["ResourceId"] is None
    assert row["ResourceName"] is None
    assert row["ResourceType"] is None
    assert row["RegionId"] is None
    assert row["RegionName"] is None
    assert row["AvailabilityZone"] is None
    assert row["Tags"] is None
    for col in (
        "CommitmentDiscountId",
        "CommitmentDiscountName",
        "CommitmentDiscountType",
        "CommitmentDiscountStatus",
        "CommitmentDiscountCategory",
        "CommitmentDiscountUnit",
        "CommitmentDiscountQuantity",
        "ChargeClass",
    ):
        assert row[col] is None, col
    assert row["BillingAccountId"] == PAYER
    assert row["SubAccountId"] == account_id
    assert row["ChargeDescription"] == service_name
    assert row["BillingPeriodStart"] == billing_start
    assert row["BillingPeriodEnd"] == billing_end
    assert row["ChargePeriodStart"] == charge_start
    assert row["ChargePeriodEnd"] == charge_end
    assert row["InvoiceId"] and row["InvoiceDetailId"].startswith(row["InvoiceId"] + "-")
    assert row["SkuMeter"] == "Support"
    assert row["SkuId"].startswith("SKU-")
    assert row["SkuPriceId"].startswith("SKUPRICE-")
    details = json.loads(row["SkuPriceDetails"])
    assert details["x_Meter"] == "Support"
    assert details["x_ProductCode"] == product_code
    assert details["x_Plan"] == plan
    amount = net if net is not None else gross
    assert Decimal(str(row["ListUnitPrice"])) == gross
    assert Decimal(str(row["PricingCurrencyListUnitPrice"])) == gross
    assert Decimal(str(row["ListCost"])) == gross
    for column in (
        "ContractedUnitPrice",
        "PricingCurrencyContractedUnitPrice",
        "ContractedCost",
        "BilledCost",
        "EffectiveCost",
        "PricingCurrencyEffectiveCost",
    ):
        assert Decimal(str(row[column])) == amount, column


# --------------------------------------------------------------------------- tests


def test_teaching_scenario_totals_row_and_versions(tmp_path: Path) -> None:
    """The shipped Enterprise+EDP scenario reconciles at 1.4 and 1.5 with one Support row."""
    scenario = load_scenario(TEACHING_PATH)
    _, cur_rows, focus_by_version, records = _run(
        tmp_path,
        scenario,
        name="teaching",
        versions=("1.4", "1.5"),
        ground_truth=True,
    )

    _assert_close(_cur_total(cur_rows, "line_item_unblended_cost"), Decimal("165405.7008"))
    _assert_close(_cur_total(cur_rows, "pricing_public_on_demand_cost"), Decimal("174111.264"))

    for version in ("1.4", "1.5"):
        focus_rows = focus_by_version[version]
        _assert_totals_match(cur_rows, focus_rows)
        rows = _support_rows(focus_rows)
        assert len(rows) == 1, version
        _assert_support_row_shape(
            rows[0],
            service_name="AWS Support (Enterprise)",
            product_code="AWSSupportEnterprise",
            plan="enterprise",
            gross=Decimal("15596.064"),
            net=Decimal("14816.2608"),
            charge_start=JAN,
            charge_end=datetime(2024, 1, 31, tzinfo=UTC),
        )

    # Both spec versions carry the same Support row values on their shared columns.
    v14 = _support_rows(focus_by_version["1.4"])[0]
    v15 = _support_rows(focus_by_version["1.5"])[0]
    assert {key: v14[key] for key in v14} == {
        key: value for key, value in v15.items() if key in v14
    }

    charge = [r for r in records if r["event_type"] == "support_charge"]
    assert len(charge) == 1
    assert Decimal(str(charge[0]["fee"])) == Decimal("15596.064")
    assert Decimal(str(charge[0]["net_fee"])) == Decimal("14816.2608")


@pytest.mark.parametrize(
    ("plan", "service_name", "product_code", "gross"),
    [
        ("developer", "AWS Support (Developer)", "AWSSupportDeveloper", Decimal("1981.44")),
        ("business", "AWS Support (Business)", "AWSSupportBusiness", Decimal("4923.36")),
        (
            "enterprise_on_ramp",
            "AWS Enterprise On Ramp",
            "AWSSupportEnterprise",
            Decimal("6604.8"),
        ),
        ("enterprise", "AWS Support (Enterprise)", "AWSSupportEnterprise", Decimal("15000")),
    ],
)
def test_every_plan_type_renders_one_matching_row(
    tmp_path: Path,
    plan: str,
    service_name: str,
    product_code: str,
    gross: Decimal,
) -> None:
    """Each plan writes one Usage/Months row whose cost reconciles with CUR 2.0."""
    # 4 * $55.04/hr * 300h = $66,048 gross, above every plan except Enterprise's
    # minimum (which wins here; the teaching scenario covers Enterprise's tiers).
    scenario = _scenario(support={"plan": plan}, baseline=[_p5(count=4)], hours=300)
    _, cur_rows, focus_by_version, _ = _run(tmp_path, scenario)

    focus_rows = focus_by_version["1.5"]
    _assert_totals_match(cur_rows, focus_rows)
    rows = _support_rows(focus_rows)
    assert len(rows) == 1
    _assert_support_row_shape(
        rows[0],
        service_name=service_name,
        product_code=product_code,
        plan=plan,
        gross=gross,
        charge_end=datetime(2024, 1, 13, 12, tzinfo=UTC),
    )
    cur_support = _cur_support_rows(cur_rows)
    assert len(cur_support) == 1
    _assert_close(
        Decimal(str(cur_support[0]["line_item_unblended_cost"])),
        gross,
    )


def test_multi_account_plans_bill_the_right_accounts(tmp_path: Path) -> None:
    """Business is per account, Enterprise aggregates the payer family; one row each."""
    business = _scenario(
        support={"plan": "business"},
        accounts=_accounts(family=True),
        baseline=[_p5(PAYER), _p5(MEMBER)],
        hours=300,
    )
    enterprise = _scenario(
        support={"plan": "enterprise"},
        accounts=_accounts(family=True),
        baseline=[_p5(PAYER), _p5(MEMBER)],
        hours=300,
    )
    _, cur_b, focus_b, _ = _run(tmp_path, business, name="business")
    _, cur_e, focus_e, _ = _run(tmp_path, enterprise, name="enterprise")

    _assert_totals_match(cur_b, focus_b["1.5"])
    rows_b = _support_rows(focus_b["1.5"])
    assert len(rows_b) == 1
    # The payer's own $16,512 base is all Business sees: 10% to $10K, 7% above.
    _assert_support_row_shape(
        rows_b[0],
        service_name="AWS Support (Business)",
        product_code="AWSSupportBusiness",
        plan="business",
        gross=Decimal("1455.84"),
        charge_end=datetime(2024, 1, 13, 12, tzinfo=UTC),
    )

    _assert_totals_match(cur_e, focus_e["1.5"])
    rows_e = _support_rows(focus_e["1.5"])
    assert len(rows_e) == 1
    _assert_support_row_shape(
        rows_e[0],
        service_name="AWS Support (Enterprise)",
        product_code="AWSSupportEnterprise",
        plan="enterprise",
        gross=Decimal("15000"),
        charge_end=datetime(2024, 1, 13, 12, tzinfo=UTC),
    )
    assert [row["SubAccountId"] for row in rows_b] == [PAYER]
    assert [row["SubAccountId"] for row in rows_e] == [PAYER]


def test_multi_month_and_partial_month_write_one_row_per_period(tmp_path: Path) -> None:
    """A run crossing a month boundary emits one row per calendar month, clipped."""
    scenario = _scenario(
        support={"plan": "business"},
        baseline=[_p5()],
        hours=720,
        start="2024-01-20T00:00:00",
    )
    _, cur_rows, focus_by_version, _ = _run(tmp_path, scenario)
    focus_rows = focus_by_version["1.5"]

    _assert_totals_match(cur_rows, focus_rows)
    rows = _support_rows(focus_rows)
    assert len(rows) == 2
    _assert_support_row_shape(
        rows[0],
        service_name="AWS Support (Business)",
        product_code="AWSSupportBusiness",
        plan="business",
        gross=Decimal("1409.6064"),
        charge_start=datetime(2024, 1, 20, tzinfo=UTC),
        charge_end=FEB,
        billing_start=JAN,
        billing_end=FEB,
    )
    _assert_support_row_shape(
        rows[1],
        service_name="AWS Support (Business)",
        product_code="AWSSupportBusiness",
        plan="business",
        gross=Decimal("1964.4096"),
        charge_start=FEB,
        charge_end=datetime(2024, 2, 19, tzinfo=UTC),
        billing_start=FEB,
        billing_end=MAR,
    )
    cur_support = _cur_support_rows(cur_rows)
    assert [Decimal(str(row["line_item_unblended_cost"])) for row in cur_support] == [
        Decimal("1409.6064"),
        Decimal("1964.4096"),
    ]


def test_versions_and_daily_granularity_preserve_the_support_row(tmp_path: Path) -> None:
    """Both spec versions and daily rollup keep the Support row and totals."""
    scenario = _scenario(support={"plan": "developer"}, hours=48)
    _, cur_rows, hourly, _ = _run(tmp_path, scenario, name="hourly", versions=("1.4", "1.5"))
    _, daily_cur, daily, _ = _run(
        tmp_path, scenario, name="daily", versions=("1.5",), granularity="daily"
    )
    # The same scenario produces identical CUR output both ways.
    assert _cur_total(cur_rows, "line_item_unblended_cost") == _cur_total(
        daily_cur, "line_item_unblended_cost"
    )

    hourly_row = _support_rows(hourly["1.5"])[0]
    _assert_support_row_shape(
        hourly_row,
        service_name="AWS Support (Developer)",
        product_code="AWSSupportDeveloper",
        plan="developer",
        gross=Decimal("79.2576"),
        charge_end=datetime(2024, 1, 3, tzinfo=UTC),
    )
    daily_row = _support_rows(daily["1.5"])[0]
    assert daily_row == {**hourly_row, "InvoiceDetailId": daily_row["InvoiceDetailId"]}
    _assert_totals_match(daily_cur, daily["1.5"])
    assert _total(daily["1.5"], "BilledCost") == _total(hourly["1.5"], "BilledCost")
    assert _total(daily["1.5"], "ListCost") == _total(hourly["1.5"], "ListCost")

    v14_row = _support_rows(hourly["1.4"])[0]
    assert {key: v14_row[key] for key in v14_row} == {
        key: value for key, value in hourly_row.items() if key in v14_row
    }
    _assert_totals_match(cur_rows, hourly["1.4"])
    _assert_totals_match(cur_rows, hourly["1.5"])


def test_discount_nets_the_support_row_not_the_fee_base(tmp_path: Path) -> None:
    """A 10% EDP leaves the gross fee and its tier, netting the row's billed figures."""
    plain = _scenario(support={"plan": "developer"}, baseline=[_p5()], hours=300)
    discounted = _scenario(
        support={"plan": "developer"},
        discount={"type": "edp", "percent": 10},
        baseline=[_p5()],
        hours=300,
    )
    _, cur_plain, focus_plain, _ = _run(tmp_path, plain, name="plain")
    _, cur_disc, focus_disc, _ = _run(tmp_path, discounted, name="discounted")

    _assert_totals_match(cur_plain, focus_plain["1.5"])
    _assert_totals_match(cur_disc, focus_disc["1.5"])
    assert len(_support_rows(focus_plain["1.5"])) == 1
    assert len(_support_rows(focus_disc["1.5"])) == 1
    _assert_support_row_shape(
        _support_rows(focus_plain["1.5"])[0],
        service_name="AWS Support (Developer)",
        product_code="AWSSupportDeveloper",
        plan="developer",
        gross=Decimal("495.36"),
        charge_end=datetime(2024, 1, 13, 12, tzinfo=UTC),
    )
    _assert_support_row_shape(
        _support_rows(focus_disc["1.5"])[0],
        service_name="AWS Support (Developer)",
        product_code="AWSSupportDeveloper",
        plan="developer",
        gross=Decimal("495.36"),
        net=Decimal("445.824"),
        charge_end=datetime(2024, 1, 13, 12, tzinfo=UTC),
    )


def test_commitments_are_part_of_the_focus_support_base(tmp_path: Path) -> None:
    """RI and Savings Plan rows feed the same gross base CUR 2.0 uses."""
    scenario = _scenario(
        support={"plan": "developer"},
        baseline=[_p5(count=2)],
        hours=300,
        commitments=[
            {
                "type": "reserved_instance",
                "region": REGION,
                "instance_type": "p5.48xlarge",
                "count": 1,
                "payment_option": "Partial Upfront",
                "term": "1yr",
                "discount_rate": "0.25",
                "name": "ri",
            },
            {
                "type": "savings_plan",
                "offering_type": "ComputeSavingsPlans",
                "hourly_commitment": "10",
                "payment_option": "No Upfront",
                "term": "1yr",
                "discount_rate": "0.1",
                "name": "sp",
            },
        ],
    )
    _, cur_rows, focus_by_version, _ = _run(tmp_path, scenario)
    focus_rows = focus_by_version["1.5"]

    assert any(row["CommitmentDiscountId"] is not None for row in focus_rows)
    _assert_totals_match(cur_rows, focus_rows)
    rows = _support_rows(focus_rows)
    assert len(rows) == 1
    _assert_support_row_shape(
        rows[0],
        service_name="AWS Support (Developer)",
        product_code="AWSSupportDeveloper",
        plan="developer",
        gross=Decimal("671.12"),
        charge_end=datetime(2024, 1, 13, 12, tzinfo=UTC),
    )


def test_marketplace_joins_the_support_base_only_when_included(tmp_path: Path) -> None:
    """Marketplace spend moves the fee only with ``include_marketplace``."""
    marketplace = [
        {
            "name": "observability",
            "product_name": "Acme Observability Pro",
            "seller": "Acme Monitoring, Inc.",
            "hourly_fee": "50.00",
        }
    ]
    excluded = _scenario(
        support={"plan": "developer"},
        marketplace=marketplace,
        baseline=[],
        hours=24,
    )
    included = _scenario(
        support={"plan": "developer", "include_marketplace": True},
        marketplace=marketplace,
        baseline=[],
        hours=24,
    )
    _, cur_out, focus_out, _ = _run(tmp_path, excluded, name="excluded")
    _, cur_in, focus_in, _ = _run(tmp_path, included, name="included")

    _assert_totals_match(cur_out, focus_out["1.5"])
    _assert_totals_match(cur_in, focus_in["1.5"])
    out_row = _support_rows(focus_out["1.5"])[0]
    in_row = _support_rows(focus_in["1.5"])[0]
    _assert_support_row_shape(
        out_row,
        service_name="AWS Support (Developer)",
        product_code="AWSSupportDeveloper",
        plan="developer",
        gross=Decimal("29"),
        charge_end=datetime(2024, 1, 2, tzinfo=UTC),
    )
    _assert_support_row_shape(
        in_row,
        service_name="AWS Support (Developer)",
        product_code="AWSSupportDeveloper",
        plan="developer",
        gross=Decimal("36"),
        charge_end=datetime(2024, 1, 2, tzinfo=UTC),
    )
    assert any(row["BillingAccountId"] == PAYER for row in focus_out["1.5"])
    assert any(row["ServiceName"] == "Acme Observability Pro" for row in focus_in["1.5"])


def test_support_stays_outside_credit_refund_and_tax_bases(tmp_path: Path) -> None:
    """Adjustment rows match CUR 2.0 and never include the Support fee."""
    scenario = _scenario(
        support={"plan": "developer"},
        baseline=[_p5()],
        hours=24,
        credits=[{"name": "c", "amount": "1.00"}],
        refunds=[
            {
                "name": "r",
                "amount": "0.5",
                "date": "2024-01-01",
                "account_id": PAYER,
                "product_code": "AmazonEC2",
            }
        ],
        tax=[{"tax_type": "VAT", "rate": "0.1"}],
    )
    _, cur_rows, focus_by_version, _ = _run(tmp_path, scenario)
    focus_rows = focus_by_version["1.5"]

    _assert_close(
        _total(focus_rows, "BilledCost"),
        _cur_total(cur_rows, "line_item_unblended_cost"),
    )
    rows = _support_rows(focus_rows)
    assert len(rows) == 1
    assert Decimal(str(rows[0]["ListCost"])) == Decimal("39.6288")
    # The only list-basis difference from CUR is the pre-existing adjustment
    # row shape: CUR gives adjustment rows a zero public cost.
    adjustment_rows = [
        row for row in focus_rows if row["ChargeCategory"] in {"Credit", "Adjustment", "Tax"}
    ]
    assert adjustment_rows
    _assert_close(
        _total(focus_rows, "ListCost"),
        _cur_total(cur_rows, "pricing_public_on_demand_cost") + _total(adjustment_rows, "ListCost"),
    )

    cur_type_to_category = {"Credit": "Credit", "Refund": "Adjustment", "Tax": "Tax"}
    cur_adjustments = {
        (
            cur_type_to_category[row["line_item_line_item_type"]],
            (
                f"{row['line_item_tax_type']} on {row['bill_billing_entity']} charges"
                if row["line_item_line_item_type"] == "Tax"
                else row["line_item_line_item_description"]
            ),
        ): Decimal(str(row["line_item_unblended_cost"]))
        for row in cur_rows
        if row["line_item_line_item_type"] in cur_type_to_category
    }
    assert cur_adjustments
    for row in adjustment_rows:
        key = (row["ChargeCategory"], row["ChargeDescription"])
        assert key in cur_adjustments, key
        _assert_close(Decimal(str(row["BilledCost"])), cur_adjustments[key])


def test_include_credits_reduces_the_fee_only_when_opted_in(tmp_path: Path) -> None:
    """``include_credits`` lowers the gross base the tiers see, as in CUR 2.0."""
    credit = [{"name": "support-credit", "amount": "1000"}]
    ignored = _scenario(
        support={"plan": "developer"},
        credits=credit,
        baseline=[_p5()],
        hours=300,
    )
    applied = _scenario(
        support={"plan": "developer", "include_credits": True},
        credits=credit,
        baseline=[_p5()],
        hours=300,
    )
    _, cur_ignored, focus_ignored, _ = _run(tmp_path, ignored, name="ignored")
    _, cur_applied, focus_applied, _ = _run(tmp_path, applied, name="applied")

    for cur_rows, focus_by_version in (
        (cur_ignored, focus_ignored),
        (cur_applied, focus_applied),
    ):
        focus_rows = focus_by_version["1.5"]
        _assert_close(
            _total(focus_rows, "BilledCost"),
            _cur_total(cur_rows, "line_item_unblended_cost"),
        )
    ignored_row = _support_rows(focus_ignored["1.5"])[0]
    applied_row = _support_rows(focus_applied["1.5"])[0]
    assert Decimal(str(ignored_row["ListCost"])) == Decimal("495.36")
    assert Decimal(str(applied_row["ListCost"])) == Decimal("465.36")


def test_without_support_block_writes_no_support_row(tmp_path: Path) -> None:
    """A run without a ``support:`` block has no Support row and is unchanged."""
    scenario = _scenario(baseline=[_p5()], hours=24)
    _, cur_rows, focus_by_version, _ = _run(tmp_path, scenario)
    assert _support_rows(focus_by_version["1.5"]) == []
    _assert_totals_match(cur_rows, focus_by_version["1.5"])
