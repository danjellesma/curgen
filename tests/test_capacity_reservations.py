"""EC2 On-Demand Capacity Reservations: who fills them, and how each hour is billed."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from curgen.models import CapacityReservationResource, EC2Resource, ResourceState
from curgen.pricing import PricingLoader
from curgen.scenario import ScenarioConfig
from tests.bill_run_helpers import (
    USAGE_TYPES,
    BillRun,
    assert_deltas_add_up,
    assert_outputs_agree,
    run_bill,
    teaching_scenario,
)
from tests.cli_helpers import run_cli

ACCOUNT = "111111111111"
OTHER_ACCOUNT = "222222222222"
ZONE = "us-east-1a"
M5_LARGE = 0.096

STATUS = "capacity_reservation_capacity_reservation_status"
ARN = "capacity_reservation_capacity_reservation_arn"


def instances(count: int = 1, name: str = "web", **fields: Any) -> dict[str, Any]:
    return {
        "service": "ec2",
        "count": count,
        "instance_type": "m5.large",
        "availability_zone": ZONE,
        "tags": {"Name": name},
        **fields,
    }


def reservation(instance_count: int, name: str = "hold", **fields: Any) -> dict[str, Any]:
    return {
        "service": "capacity_reservation",
        "instance_type": "m5.large",
        "instance_count": instance_count,
        "availability_zone": ZONE,
        "tags": {"Name": name},
        **fields,
    }


def event(hour: int, action: str, **fields: Any) -> dict[str, Any]:
    return {"hour": hour, "action": action, **fields}


def scenario(
    resources: list[dict[str, Any]],
    events: list[dict[str, Any]] | None = None,
    *,
    hours: int = 6,
    **blocks: Any,
) -> dict[str, Any]:
    return {
        "scenario_name": "capacity",
        "company": "Test Corp",
        "seed": 11,
        "simulation": {
            "start_date": "2024-01-01T00:00:00",
            "duration_hours": hours,
            "accounts": [
                {"id": ACCOUNT, "name": "One", "regions": ["us-east-1"]},
                {
                    "id": OTHER_ACCOUNT,
                    "name": "Two",
                    "regions": ["us-east-1"],
                    "payer_account_id": ACCOUNT,
                },
            ],
        },
        "baseline": {"resources": resources},
        "scripted_events": events or [],
        **blocks,
    }


def quantities(run: BillRun) -> dict[int, dict[str, float]]:
    """Instance hours per simulation hour and reservation status ('' for none)."""
    totals: defaultdict[int, Counter[str]] = defaultdict(Counter)
    for row in run.cur:
        if row["line_item_line_item_type"] in USAGE_TYPES:
            hour = run.hour(row["line_item_usage_start_date"])
            totals[hour][row[STATUS] or ""] += row["line_item_usage_amount"]
    return {hour: dict(counts) for hour, counts in totals.items()}


def in_reservation(run: BillRun, hour: int) -> set[str]:
    """Names of the instances billed inside a reservation in one hour."""
    return {
        dict(row["resource_tags"])["user_name"]
        for row in run.cur
        if run.hour(row["line_item_usage_start_date"]) == hour and row[STATUS] == "Used"
    }


# --- the teaching scenario, as a whole ----------------------------------------------------


@pytest.fixture(scope="module", params=["plain", "savings_plan", "demand"])
def teaching_run(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> BillRun:
    config = teaching_scenario("capacity_reservations")
    if request.param == "savings_plan":
        config["commitments"].append(
            {
                "type": "savings_plan",
                "offering_type": "ComputeSavingsPlans",
                "hourly_commitment": "0.05",
                "owner_account_id": "200000000000",
                "payment_option": "No Upfront",
                "term": "1yr",
            }
        )
    if request.param == "demand":
        config["demand"] = {"cadence": {"profile": "business"}}
    return run_bill(config, tmp_path_factory.mktemp("capacity"))


def test_bill_focus_and_ground_truth_agree(teaching_run: BillRun) -> None:
    assert_outputs_agree(teaching_run)
    assert_deltas_add_up(teaching_run)
    assert teaching_run.warnings() == []


def test_used_and_unused_add_up_to_the_reservation(teaching_run: BillRun) -> None:
    # An instance launched at hour 24 bills, and fills capacity, from the next hour.
    expected = {range(25): (2, 2), range(25, 48): (4, 0), range(48, 72): (0, 4)}
    counts = quantities(teaching_run)
    for hours, (used, unused) in expected.items():
        for hour in hours:
            assert counts[hour].get("Reserved") == 4, hour
            assert counts[hour].get("Used", 0) == used, hour
            assert counts[hour].get("Unused", 0) == unused, hour
    assert counts[72]["Reserved"] == counts[72]["Unused"] == 1
    assert set(counts[84]) == {""}


def test_a_reservation_is_not_a_discount(teaching_run: BillRun) -> None:
    """Terminating the instances leaves the On-Demand cost where it was."""
    costs = {
        hour: record["total_on_demand_cost"] for hour, record in teaching_run.checkpoints().items()
    }
    assert costs[0] == pytest.approx(costs[24]) == pytest.approx(costs[48])
    assert costs[84] == pytest.approx(0.192)


def test_commitments_cover_running_instances_before_unused_capacity(teaching_run: BillRun) -> None:
    covered: defaultdict[int, float] = defaultdict(float)
    for row in teaching_run.cur:
        if row["line_item_line_item_type"] == "DiscountedUsage" and row[STATUS] == "Unused":
            covered[teaching_run.hour(row["line_item_usage_start_date"])] += row[
                "line_item_usage_amount"
            ]
    # Hours 0-47 have 24 or 16 running normalized units for a 12-unit reservation.
    assert dict(covered) == dict.fromkeys(range(48, 84), 1.0)


# --- rows ---------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def simple_run(tmp_path_factory: pytest.TempPathFactory) -> BillRun:
    config = scenario(
        [
            instances(),
            reservation(3),
            instances(name="win", operating_system="Windows"),
            reservation(2, name="win-hold", operating_system="Windows"),
        ],
        hours=2,
    )
    return run_bill(config, tmp_path_factory.mktemp("rows"))


def _first_hour(run: BillRun, status: str, operating_system: str = "Linux") -> dict[str, Any]:
    (row,) = [
        row
        for row in run.cur
        if row[STATUS] == status
        and run.hour(row["line_item_usage_start_date"]) == 0
        and dict(row["product"])["operating_system"] == operating_system
    ]
    return row


def test_cur_rows_for_each_status(simple_run: BillRun) -> None:
    used, unused, reserved = (_first_hour(simple_run, s) for s in ("Used", "Unused", "Reserved"))
    assert used[ARN] == unused[ARN] == reserved[ARN]
    assert used[ARN].startswith(f"arn:aws:ec2:us-east-1:{ACCOUNT}:capacity-reservation/cr-")
    assert unused["line_item_resource_id"] == reserved["line_item_resource_id"] == unused[ARN]
    assert used["line_item_resource_id"].startswith("i-")
    assert {row["capacity_reservation_capacity_reservation_type"] for row in simple_run.cur} == {
        "ODCR"
    }

    assert [row["line_item_usage_type"] for row in (used, unused, reserved)] == [
        "BoxUsage:m5.large",
        "UnusedBox:m5.large",
        "Reservation:m5.large",
    ]
    assert [row["line_item_usage_amount"] for row in (used, unused, reserved)] == [1, 2, 3]
    assert [row["line_item_unblended_cost"] for row in (used, unused, reserved)] == pytest.approx(
        [M5_LARGE, 2 * M5_LARGE, 0]
    )
    assert unused["line_item_line_item_description"] == (
        "$0.096 per Unused Reservation Linux m5.large Instance Hour"
    )
    assert reserved["line_item_line_item_description"] == (
        "$0.00 per Reservation Linux m5.large Instance Hour"
    )
    assert {row["line_item_operation"] for row in (used, unused, reserved)} == {"RunInstances"}
    assert dict(unused["product"])["capacitystatus"] == "UnusedCapacityReservation"
    assert dict(reserved["product"])["capacitystatus"] == "AllocatedCapacityReservation"
    assert len({row["product_sku"] for row in (used, unused, reserved)}) == 3


def test_platform_prices_unused_capacity(simple_run: BillRun) -> None:
    unused = _first_hour(simple_run, "Unused", "Windows")
    used = _first_hour(simple_run, "Used", "Windows")
    assert unused["line_item_unblended_rate"] == used["line_item_unblended_rate"]
    assert float(unused["line_item_unblended_rate"]) > M5_LARGE
    assert unused["line_item_operation"] == "RunInstances:0002"


def test_focus_reports_used_and_unused_only(simple_run: BillRun) -> None:
    rows = [row for row in simple_run.focus if row["CapacityReservationId"] is not None]
    assert Counter(row["CapacityReservationStatus"] for row in rows) == {"Used": 4, "Unused": 4}
    assert len(rows) == len(simple_run.focus)
    for row in rows:
        is_unused = row["CapacityReservationStatus"] == "Unused"
        assert (row["ResourceId"] == row["CapacityReservationId"]) is is_unused
        assert row["PricingCategory"] == "Standard"


def test_rows_outside_a_reservation_leave_the_columns_null(tmp_path: Path) -> None:
    run = run_bill(scenario([instances()], hours=1), tmp_path)
    assert {row[STATUS] for row in run.cur} == {row[ARN] for row in run.cur} == {None}
    assert {row["CapacityReservationId"] for row in run.focus} == {None}


def test_reserved_and_unused_items_share_the_instance_price() -> None:
    loader = PricingLoader()
    (box,) = loader.price_ec2(region="eu-west-1", instance_type="c5.xlarge")
    reserved, unused = loader.price_capacity_reservation(
        region="eu-west-1", instance_type="c5.xlarge", instance_count=5, used_count=2
    )
    assert (reserved.usage_type, reserved.quantity, reserved.rate) == (
        "EU-Reservation:c5.xlarge",
        5,
        0,
    )
    assert (unused.usage_type, unused.quantity, unused.rate) == (
        "EU-UnusedBox:c5.xlarge",
        3,
        box.rate,
    )


# --- matching -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "difference",
    [
        {"instance_type": "m5.xlarge"},
        {"availability_zone": "us-east-1b"},
        {"operating_system": "Windows"},
        {"account_id": OTHER_ACCOUNT},
        {"purchase_option": "spot"},
        {"tenancy": "Dedicated"},
        {"state": "stopped"},
    ],
    ids=lambda difference: next(iter(difference)),
)
def test_an_instance_that_differs_does_not_use_the_reservation(
    tmp_path: Path, difference: dict[str, Any]
) -> None:
    config = scenario(
        [instances(**difference), reservation(1)], hours=1, spot={"discount_percent": 60}
    )
    assert quantities(run_bill(config, tmp_path))[0]["Unused"] == 1


def test_capacity_moves_with_the_instances(tmp_path: Path) -> None:
    """One reservation for one instance, followed hour by hour."""
    run = run_bill(
        scenario(
            [instances(name="first"), instances(name="second")],
            [
                # Takes in an instance that is already running, the earliest launched.
                event(
                    1,
                    "create_capacity_reservations",
                    instance_type="m5.large",
                    instance_count=1,
                    availability_zone=ZONE,
                    tags={"Name": "hold"},
                ),
                # Stopping the instance hands the place to the one still running.
                event(2, "stop_instances", selector="tag:Name=first"),
                # Starting it again finds the reservation full.
                event(3, "start_instances", selector="tag:Name=first"),
                event(4, "modify_capacity_reservations", instance_count=2),
                # Reducing it below the capacity in use releases the last one launched.
                event(5, "modify_capacity_reservations", instance_count=1),
                event(6, "cancel_capacity_reservations"),
            ],
            hours=8,
        ),
        tmp_path,
    )
    assert run.warnings() == []
    assert [sorted(in_reservation(run, hour)) for hour in range(8)] == [
        [],
        ["first"],
        ["second"],
        ["second"],
        ["first", "second"],
        ["first"],
        [],
        [],
    ]
    assert_outputs_agree(run)
    assert_deltas_add_up(run)
    assert all(len(ids) == 0 for ids in [_open_capacity(run)])


def _open_capacity(run: BillRun) -> list[str]:
    """Reservations still active, and instances still pointing at one."""
    return [
        resource.id
        for resource in run.director.world.resources.values()
        if (
            isinstance(resource, CapacityReservationResource)
            and (resource.state is ResourceState.ACTIVE or resource.used_count)
        )
        or (isinstance(resource, EC2Resource) and resource.capacity_reservation_arn)
    ]


def test_the_earliest_reservation_fills_first(tmp_path: Path) -> None:
    run = run_bill(scenario([reservation(2, "a"), reservation(2, "b"), instances(3)]), tmp_path)
    unused = {
        dict(row["resource_tags"])["user_name"]: row["line_item_usage_amount"]
        for row in run.cur
        if row[STATUS] == "Unused"
    }
    assert unused == {"b": 1}


def test_a_cancelled_reservation_cannot_be_changed(tmp_path: Path) -> None:
    run = run_bill(scenario([reservation(1)]), tmp_path)
    (held,) = run.director.world.resources.values()
    assert run.director.cancel_capacity_reservation(held.id)
    assert not run.director.cancel_capacity_reservation(held.id)
    assert not run.director.modify_capacity_reservation(held.id, 3)


# --- commitments and discounts --------------------------------------------------------------


@pytest.mark.parametrize(
    ("scope", "covered"),
    [({}, 1.0), ({"scope": "Availability Zone", "availability_zone": ZONE}, 0)],
)
def test_only_a_regional_reservation_covers_unused_capacity(
    tmp_path: Path, scope: dict[str, str], covered: float
) -> None:
    commitment = {
        "type": "reserved_instance",
        "region": "us-east-1",
        "instance_type": "m5.large",
        "owner_account_id": ACCOUNT,
        **scope,
    }
    run = run_bill(scenario([reservation(1)], hours=1, commitments=[commitment]), tmp_path)
    discounted = [r for r in run.cur if r["line_item_line_item_type"] == "DiscountedUsage"]
    assert sum(row["line_item_usage_amount"] for row in discounted) == covered
    assert_outputs_agree(run)


@pytest.mark.parametrize(
    "plan",
    [
        {"offering_type": "ComputeSavingsPlans"},
        {
            "offering_type": "EC2InstanceSavingsPlans",
            "region": "us-east-1",
            "instance_type_family": "m5",
        },
    ],
    ids=["compute", "ec2"],
)
def test_savings_plans_cover_unused_capacity(tmp_path: Path, plan: dict[str, str]) -> None:
    commitment = {
        "type": "savings_plan",
        "hourly_commitment": "1",
        "owner_account_id": ACCOUNT,
        **plan,
    }
    run = run_bill(scenario([reservation(2)], hours=1, commitments=[commitment]), tmp_path)
    covered = [r for r in run.cur if r["line_item_line_item_type"] == "SavingsPlanCoveredUsage"]
    assert [(row[STATUS], row["line_item_usage_amount"]) for row in covered] == [("Unused", 2)]
    assert_outputs_agree(run)


def test_an_ec2_discount_applies_to_unused_capacity(tmp_path: Path) -> None:
    discount = {"type": "edp", "percent": 0, "services": {"ec2": 10}}
    run = run_bill(scenario([reservation(1)], hours=1, discount=discount), tmp_path)
    assert sum(row["line_item_unblended_cost"] for row in run.cur) == pytest.approx(0.9 * M5_LARGE)
    assert float(sum(row["BilledCost"] for row in run.focus)) == pytest.approx(0.9 * M5_LARGE)


# --- daily rows, ground truth, validation ---------------------------------------------------


def test_daily_rows_keep_reserved_and_other_hours_apart(tmp_path: Path) -> None:
    """An instance that enters a reservation at noon has one row for each half of the day."""
    create = event(
        12,
        "create_capacity_reservations",
        instance_type="m5.large",
        instance_count=2,
        availability_zone=ZONE,
    )
    config = scenario([instances()], [create], hours=48)
    hourly = run_bill(config, tmp_path / "hourly")
    config["output"] = {
        "cur": {"granularity": "daily"},
        "focus_granularity": "daily",
    }
    daily = run_bill(config, tmp_path / "daily")

    def totals(run: BillRun) -> dict[str | None, tuple[float, float]]:
        sums: defaultdict[str | None, list[float]] = defaultdict(lambda: [0.0, 0.0])
        for row in run.cur:
            sums[row[STATUS]][0] += row["line_item_usage_amount"]
            sums[row[STATUS]][1] += row["line_item_unblended_cost"]
        return {status: (round(q, 6), round(c, 6)) for status, (q, c) in sums.items()}

    assert totals(daily) == totals(hourly)
    assert len(daily.cur) < len(hourly.cur) / 4
    keys = Counter((r["identity_line_item_id"], r["identity_time_interval"]) for r in daily.cur)
    assert set(keys.values()) == {1}
    first_day = [row for row in daily.cur if row["line_item_usage_start_date"].day == 1]
    assert {row[STATUS] for row in first_day} == {None, "Used", "Unused", "Reserved"}
    billed = sum(row["line_item_unblended_cost"] for row in daily.cur)
    assert float(sum(row["BilledCost"] for row in daily.focus)) == pytest.approx(billed)
    ids = Counter(row["InvoiceDetailId"] for row in daily.focus)
    assert set(ids.values()) == {1}


def test_ground_truth_says_what_filled_the_reservation(tmp_path: Path) -> None:
    launch = event(2, "launch_instances", instance_type="m5.large", availability_zone=ZONE, count=1)
    run = run_bill(scenario([reservation(2)], [launch]), tmp_path)
    (change,) = run.changes(cause="capacity_reservation")
    assert change["resource_type"] == "capacity_reservation"
    assert (change["instance_count"], change["used_count"]) == (2, 1)
    assert change["cost_delta"] == pytest.approx(-M5_LARGE)
    assert change["previous_state"] == change["new_state"] == "active"
    started = [r for r in run.changes() if r["resource_type"] == "ec2" and r["cost_delta"]]
    assert started[0]["capacity_reservation_arn"] == change["resource_id"]
    assert_deltas_add_up(run)


@pytest.mark.parametrize(
    ("action", "expected"),
    [
        # What the instance costs, less the unused capacity it fills.
        ({"action": "launch_instances", "count": 2, "instance_type": "m5.large"}, M5_LARGE),
        ({"action": "cancel_capacity_reservations"}, -M5_LARGE),
    ],
    ids=["launch", "cancel"],
)
def test_an_anomaly_owns_the_capacity_it_moves(
    tmp_path: Path, action: dict[str, Any], expected: float
) -> None:
    if action["action"] == "launch_instances":
        action = {**action, "availability_zone": ZONE}
    anomaly = {
        "name": "change",
        "description": "A change in reserved capacity",
        "severity": "low",
        "day": 0,
        "hour": 3,
        "events": [action],
    }
    config = scenario([reservation(1)], anomalies=[anomaly])
    path = tmp_path / "scenario.yaml"
    path.write_text(json.dumps(config))
    result = run_cli("run", "--scenario", path, "--output", tmp_path / "out", "--strict")
    assert result.code == 0, result.err
    (written,) = (tmp_path / "out").glob("*/ground_truth/anomalies.json")
    (observed,) = json.loads(written.read_text())
    assert observed["observed"]["status"] == "fired"
    assert observed["observed"]["cost_delta_per_hour"] == pytest.approx(expected)


@pytest.mark.parametrize(
    ("missing", "message"),
    [
        ({"instance_type": None}, "instance_type"),
        ({"availability_zone": None}, "availability_zone"),
        ({"tenancy": "Dedicated"}, "Shared"),
    ],
)
def test_what_a_reservation_needs(missing: dict[str, Any], message: str) -> None:
    fields = {k: v for k, v in {**reservation(1), **missing}.items() if v is not None}
    with pytest.raises(ValidationError, match=message):
        ScenarioConfig.model_validate(scenario([fields]))
    del fields["service"]
    create = event(1, "create_capacity_reservations", **fields)
    with pytest.raises(ValidationError, match=message):
        ScenarioConfig.model_validate(scenario([], [create]))
