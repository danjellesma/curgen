"""DynamoDB reserved capacity: what it covers, and how it is billed and recorded."""

from __future__ import annotations

import json
from collections import defaultdict
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from curgen.commitments.models import (
    PaymentOption,
    ReservedInstanceCommitment,
    default_payment_option,
)
from curgen.commitments.pricing import CommitmentPricingProvider
from curgen.scenario import ScenarioConfig
from tests.bill_run_helpers import (
    BillRun,
    assert_deltas_add_up,
    assert_outputs_agree,
    run_bill,
    teaching_scenario,
)

PAYER = "100000000000"
MEMBER = "200000000000"


def table(account_id: str = PAYER, **fields: Any) -> dict[str, Any]:
    return {
        "service": "dynamodb",
        "account_id": account_id,
        "billing_mode": "PROVISIONED",
        "read_capacity_units": 100,
        "write_capacity_units": 100,
        "storage_gb": 0,
        **fields,
    }


def reserved(kind: str = "read", count: int = 100, **fields: Any) -> dict[str, Any]:
    return {
        "type": "reserved_instance",
        "service": "dynamodb",
        "region": "us-east-1",
        "instance_type": f"dynamodb.{kind}",
        "count": count,
        "owner_account_id": PAYER,
        **fields,
    }


def config(
    tables: list[dict[str, Any]], commitments: list[dict[str, Any]], **blocks: Any
) -> dict[str, Any]:
    base = teaching_scenario("dynamodb_reserved_capacity")
    base["simulation"]["duration_hours"] = 2
    base["baseline"] = {"resources": tables}
    base["commitments"] = commitments
    base["scripted_events"] = []
    return base | blocks


def covered(run: BillRun, hour: int = 0) -> dict[tuple[str, str], float]:
    """Covered capacity units in one hour by account and unit."""
    units: defaultdict[tuple[str, str], float] = defaultdict(float)
    for row in run.cur:
        if (
            row["line_item_line_item_type"] == "DiscountedUsage"
            and run.hour(row["line_item_usage_start_date"]) == hour
        ):
            key = (row["line_item_usage_account_id"], row["pricing_unit"])
            units[key] += row["line_item_usage_amount"]
    return dict(units)


READ, WRITE = "ReadCapacityUnit-Hrs", "WriteCapacityUnit-Hrs"


@pytest.fixture(scope="module", params=["flat", "demand"])
def teaching_run(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> BillRun:
    scenario = teaching_scenario("dynamodb_reserved_capacity")
    if request.param == "demand":
        scenario["demand"] = {"enabled": True}
    return run_bill(scenario, tmp_path_factory.mktemp("dynamodb"))


def test_bill_focus_and_ground_truth_agree(teaching_run: BillRun) -> None:
    assert_outputs_agree(teaching_run)
    assert_deltas_add_up(teaching_run)
    assert teaching_run.warnings() == []


def test_used_and_unused_units_add_up_to_the_reservation(teaching_run: BillRun) -> None:
    used: defaultdict[str, float] = defaultdict(float)
    for row in teaching_run.cur:
        if row["line_item_line_item_type"] == "DiscountedUsage":
            used[row["reservation_reservation_a_r_n"]] += row["line_item_usage_amount"]
    fees = [r for r in teaching_run.cur if r["line_item_line_item_type"] == "RIFee"]
    assert {fee["line_item_usage_type"]: fee["line_item_usage_amount"] for fee in fees} == {
        "HeavyUsage:dynamodb.read": 200 * 96,
        "HeavyUsage:dynamodb.write": 100 * 72,
    }
    for fee in fees:
        assert used[fee["reservation_reservation_a_r_n"]] + fee[
            "reservation_unused_quantity"
        ] == pytest.approx(fee["line_item_usage_amount"])


def test_the_owner_is_covered_first(tmp_path: Path) -> None:
    run = run_bill(teaching_scenario("dynamodb_reserved_capacity"), tmp_path)
    assert covered(run) == {(PAYER, READ): 150, (MEMBER, READ): 50}
    assert covered(run, 24) == {
        (PAYER, READ): 150,
        (MEMBER, READ): 50,
        (PAYER, WRITE): 100,
    }
    assert covered(run, 95) == {
        (PAYER, READ): 40,
        (MEMBER, READ): 100,
        (PAYER, WRITE): 100,
    }


def test_fee_rows(tmp_path: Path) -> None:
    run = run_bill(teaching_scenario("dynamodb_reserved_capacity"), tmp_path)
    (upfront,) = [r for r in run.cur if r["line_item_line_item_type"] == "Fee"]
    assert upfront["line_item_unblended_cost"] == pytest.approx(150)
    assert upfront["pricing_purchase_option"] == "Heavy Utilization"
    (write,) = [
        r
        for r in run.cur
        if r["line_item_line_item_type"] == "RIFee"
        and r["line_item_usage_type"] == "HeavyUsage:dynamodb.write"
    ]
    assert write["line_item_unblended_cost"] == pytest.approx(100 * 72 * 0.000128)
    assert write["pricing_unit"] == WRITE
    # Capacity units are not normalized units.
    assert write["reservation_total_reserved_normalized_units"] == ""
    assert write["line_item_normalization_factor"] == 0
    assert write["product_instance_type"] is None


@pytest.mark.parametrize(
    "fields",
    [
        {"table_class": "STANDARD_IA"},
        {"billing_mode": "PAY_PER_REQUEST"},
        {"account_id": MEMBER, "sharing": False},
    ],
    ids=["infrequent-access", "on-demand", "not-shared"],
)
def test_what_reserved_capacity_leaves_alone(tmp_path: Path, fields: dict[str, Any]) -> None:
    sharing = fields.pop("sharing", True)
    commitment = reserved(sharing_enabled=sharing)
    run = run_bill(config([table(**fields)], [commitment]), tmp_path)
    assert covered(run) == {}
    (fee,) = [r for r in run.cur if r["line_item_line_item_type"] == "RIFee"]
    assert fee["reservation_unused_quantity"] == 200
    assert_outputs_agree(run)


def test_capacity_units_stay_out_of_instance_utilization(tmp_path: Path) -> None:
    """Read units and normalized instance units cannot share one percentage."""
    instance = {
        "type": "reserved_instance",
        "region": "us-east-1",
        "instance_type": "m5.large",
        "count": 2,
        "owner_account_id": PAYER,
    }
    resources = [table(), {"service": "ec2", "account_id": PAYER, "instance_type": "m5.large"}]
    run = run_bill(config(resources, [reserved(count=400), instance]), tmp_path)
    assert {r["ri_utilization_pct"] for r in run.checkpoints().values()} == {50.0}
    document = json.loads((run.output_dir / "ground_truth" / "contract_truth.json").read_text())
    (period,) = document["billing_periods"]
    totals = period["reserved_instances"]
    assert totals["reserved_normalized_unit_hours"] == 16
    assert totals["dynamodb_reserved_capacity_unit_hours"] == 800
    assert totals["dynamodb_used_capacity_unit_hours"] == 200
    assert totals["dynamodb_utilization_pct"] == 25


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"count": 150}, "multiple of 100"),
        ({"instance_type": "m5.large"}, "instance_type must be one of"),
        ({"offering_class": "convertible"}, "no convertible offering"),
        ({"payment_option": "All Upfront"}, "is not sold"),
        ({"scope": "Availability Zone", "availability_zone": "us-east-1a"}, "regional"),
        ({"service": "ec2", "payment_option": "Heavy Utilization"}, "only valid for dynamodb"),
    ],
)
def test_reservations_aws_does_not_sell(fields: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        ScenarioConfig.model_validate(config([], [reserved() | fields]))
    event = {k: v for k, v in (reserved() | fields).items() if k not in ("type",)}
    event["account_id"] = event.pop("owner_account_id")
    event |= {"hour": 0, "action": "purchase_reserved_instance"}
    with pytest.raises(ValidationError, match=message):
        ScenarioConfig.model_validate(config([], []) | {"scripted_events": [event]})


def _published(region: str, **fields: Any) -> bool:
    """Whether a rate is published for reserved reads in ``region``."""
    provider = CommitmentPricingProvider()
    ri = ReservedInstanceCommitment.model_validate(
        {
            "commitment_id": "ri",
            "arn": "arn",
            "subscription_id": "1",
            "start_time": "2024-01-01T00:00:00Z",
            "end_time": "2025-01-01T00:00:00Z",
            **{k: v for k, v in reserved(region=region).items() if k != "type"},
            **fields,
        }
    )
    provider.get_ri_rates(ri, od_rate=Decimal(1))
    return provider.fallback_count == 0


def test_the_payment_option_differs_by_region() -> None:
    assert default_payment_option("dynamodb") is PaymentOption.HEAVY_UTILIZATION
    assert _published("us-east-1")
    assert _published("us-east-1", term="3yr")
    assert not _published("ap-southeast-6")
    assert _published("ap-southeast-6", payment_option="Partial Upfront")
