"""RDS pricing: instance, storage, provisioned IOPS, backups and Multi-AZ."""

from __future__ import annotations

import logging
from collections import defaultdict
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from curgen.billing_interval import (
    extract_billing_key,
    is_billable,
    rds_instance_hours_billable,
)
from curgen.models import RDSResource, RDSState, ResourceState
from curgen.pricing import PricingLoader
from tests.priced_run_helpers import (
    billed,
    monthly,
    resource_cost_by_hour,
    synthetic_pricing,
    tagged,
)
from tests.service_helpers import rates, run_events
from tests.test_ground_truth_reconciliation import _reconciliation_errors

HOURS_PER_MONTH = 730

_RATES = {
    "postgres": {"db.r5.large": {"hourly_price": 0.25}},
    "storage": {
        "gp2_per_gb_month": 0.11,
        "gp3_per_gb_month": 0.12,
        "gp3_per_iops_month": 0.02,
        "io1_per_gb_month": 0.13,
        "io1_per_iops_month": 0.10,
        "io2_per_gb_month": 0.14,
        "io2_per_iops_month": 0.09,
        "backup_per_gb_month": 0.05,
    },
}
_BACKUP = ("RDS:ChargedBackupUsage", "GB-Mo", monthly(0), Decimal("0.05"))
_SINGLE_AZ = ("InstanceUsage:db.r5.large", "Hrs", Decimal(1), Decimal("0.25"))
_MULTI_AZ = ("Multi-AZUsage:db.r5.large", "Hrs", Decimal(1), Decimal("0.5"))


def _costs_by_hour_of_day(costs: dict[int, float]) -> dict[int, float]:
    """Aggregate absolute simulation-hour costs the way run.cost_by_hour keys them."""
    totals: defaultdict[int, float] = defaultdict(float)
    for hour, cost in costs.items():
        totals[hour % 24] += cost
    return dict(totals)


def _usage_types_by_hour(run: Any, resource_id: str) -> dict[int, set[str]]:
    """Usage types per absolute simulation hour for one resource."""
    sim_start = run.director.scenario.simulation.start_date.replace(tzinfo=None)
    usage_by_hour: defaultdict[int, set[str]] = defaultdict(set)
    for row in run.cur_rows:
        if row["line_item_resource_id"] != resource_id:
            continue
        usage_start = row["line_item_usage_start_date"].replace(tzinfo=None)
        hour = int((usage_start - sim_start).total_seconds() // 3600)
        usage_by_hour[hour].add(row["line_item_usage_type"])
    return dict(usage_by_hour)


@pytest.mark.parametrize(
    ("storage_type", "options", "expected"),
    [
        pytest.param(
            "gp2",
            {"backup_storage_gb": 40},
            [
                _SINGLE_AZ,
                ("RDS:GP2-Storage", "GB-Mo", monthly(100), Decimal("0.11")),
                ("RDS:ChargedBackupUsage", "GB-Mo", monthly(40), Decimal("0.05")),
            ],
            id="gp2-has-no-iops-line",
        ),
        pytest.param(
            "gp3",
            {"iops": 3000},
            [
                _SINGLE_AZ,
                ("RDS:GP3-Storage", "GB-Mo", monthly(100), Decimal("0.12")),
                ("RDS:GP3-PIOPS", "IOPS-Mo", monthly(0), Decimal("0.02")),
                _BACKUP,
            ],
            id="gp3-baseline-iops-are-free",
        ),
        pytest.param(
            "gp3",
            {"iops": 3001, "multi_az": True},
            [
                _MULTI_AZ,
                ("RDS:Multi-AZ-GP3-Storage", "GB-Mo", monthly(100), Decimal("0.12")),
                ("RDS:Multi-AZ-GP3-PIOPS", "IOPS-Mo", monthly(1), Decimal("0.02")),
                _BACKUP,
            ],
            id="multi-az-gp3-doubles-only-the-instance",
        ),
        pytest.param(
            "io1",
            {"iops": 2000},
            [
                _SINGLE_AZ,
                ("RDS:PIOPS-Storage", "GB-Mo", monthly(100), Decimal("0.13")),
                ("RDS:PIOPS", "IOPS-Mo", monthly(2000), Decimal("0.1")),
                _BACKUP,
            ],
            id="io1-bills-every-iops",
        ),
        pytest.param(
            "io2",
            {"iops": 2000, "multi_az": True},
            [
                _MULTI_AZ,
                ("RDS:Multi-AZ-PIOPS-Storage-IO2", "GB-Mo", monthly(100), Decimal("0.14")),
                ("RDS:Multi-AZ-IO2-PIOPS", "IOPS-Mo", monthly(2000), Decimal("0.09")),
                _BACKUP,
            ],
            id="multi-az-io2",
        ),
    ],
)
def test_instance_line_items(
    tmp_path: Path,
    storage_type: str,
    options: dict[str, Any],
    expected: list[tuple[str, str, Decimal, Decimal]],
) -> None:
    """Each component bills under AWS's own usage type for the deployment option."""
    prices = synthetic_pricing(tmp_path, "rds", _RATES)
    items = prices.price_rds("postgres", "db.r5.large", 100, storage_type, **options)
    assert billed(items) == expected


def test_unknown_class_falls_back_and_says_so() -> None:
    """An unpriced instance class uses the engine default, and the fallback is recorded."""
    prices = PricingLoader()
    instance = prices.price_rds("mysql", "db.made.up", 50, "gp2")[0]
    assert instance.rate == Decimal("0.171")
    assert ("rds", "us-east-1", "mysql.db.made.up.hourly_price") in prices.fallbacks


def test_sqlserver_class_without_a_licence_price_never_undercuts_ec2() -> None:
    """The snapshot omits licence-excluded SQL Server classes; the fallback covers the host."""
    prices = PricingLoader()
    instance = prices.price_rds("sqlserver-ee", "db.m7i.2xlarge", 0, "gp2")[0]
    assert float(instance.rate) >= prices.get_hourly_price("ec2", "us-east-1", "m7i.2xlarge")
    key = "sqlserver-ee.db.m7i.2xlarge.hourly_price"
    assert ("rds", "us-east-1", key) in prices.fallbacks


def test_stopped_instance_keeps_billing_storage_until_deleted(tmp_path: Path) -> None:
    """A stopped RDS instance bills storage in STOPPING/STOPPED and nothing after delete."""
    on = {"selector": "tag:Svc=rds"}
    events = [
        {
            "hour": 0,
            "action": "create_rds_instances",
            "count": 1,
            "db_instance_class": "db.m5.large",
            "engine": "postgres",
            "allocated_storage": 200,
            "storage_type": "gp3",
            "multi_az": True,
            "tags": {"Svc": "rds"},
        },
        {"hour": 2, "action": "stop_rds_instances", **on},
        {"hour": 4, "action": "delete_rds_instances", **on},
    ]
    run = run_events(tmp_path, events, hours=7)

    (instance,) = tagged(run, "rds")
    assert instance.state is ResourceState.TERMINATED
    assert run.director.refused_actions == []

    region = rates(run.director.pricing_loader, "rds")
    instance_cost = 2.0 * float(region["postgres"]["db.m5.large"]["hourly_price"])
    storage_cost = 200 * float(region["storage"]["gp3_per_gb_month"]) / HOURS_PER_MONTH
    assert resource_cost_by_hour(run, instance.id) == pytest.approx(
        {
            1: instance_cost + storage_cost,
            2: storage_cost,
            3: storage_cost,
        }
    )

    usage_by_hour: dict[int, set[str]] = defaultdict(set)
    for row in run.cur_rows:
        if row["line_item_resource_id"] == instance.id:
            usage_by_hour[row["line_item_usage_start_date"].hour].add(row["line_item_usage_type"])
    assert dict(usage_by_hour) == {
        1: {"Multi-AZUsage:db.m5.large", "RDS:Multi-AZ-GP3-Storage"},
        2: {"RDS:Multi-AZ-GP3-Storage"},
        3: {"RDS:Multi-AZ-GP3-Storage"},
    }


def test_full_rds_lifecycle_keeps_storage_and_iops_through_stop_and_start(tmp_path: Path) -> None:
    """Stop/start drops only instance hours; storage and IOPS continue until delete."""
    on = {"selector": "tag:Svc=rds"}
    events = [
        {
            "hour": 0,
            "action": "create_rds_instances",
            "count": 1,
            "db_instance_class": "db.m5.large",
            "engine": "postgres",
            "allocated_storage": 200,
            "storage_type": "gp3",
            "iops": 4000,
            "tags": {"Svc": "rds"},
        },
        {"hour": 2, "action": "stop_rds_instances", **on},
        {"hour": 4, "action": "start_rds_instances", **on},
        {"hour": 7, "action": "delete_rds_instances", **on},
    ]
    run = run_events(tmp_path, events, hours=9)
    (instance,) = tagged(run, "rds")
    assert run.director.refused_actions == []

    region = rates(run.director.pricing_loader, "rds")
    instance_cost = float(region["postgres"]["db.m5.large"]["hourly_price"])
    storage_rate = float(region["storage"]["gp3_per_gb_month"])
    iops_rate = float(region["storage"]["gp3_per_iops_month"])
    storage_cost = 200 * storage_rate / HOURS_PER_MONTH
    iops_cost = (4000 - 3000) * iops_rate / HOURS_PER_MONTH
    direct_cost = storage_cost + iops_cost
    full_cost = instance_cost + direct_cost

    expected = {
        1: full_cost,
        2: direct_cost,
        3: direct_cost,
        4: direct_cost,
        5: full_cost,
        6: full_cost,
    }
    assert resource_cost_by_hour(run, instance.id) == pytest.approx(expected)
    assert run.cost_by_hour() == pytest.approx(expected)

    rows_by_hour: dict[int, dict[str, dict[str, Any]]] = defaultdict(dict)
    for row in run.cur_rows:
        if row["line_item_resource_id"] == instance.id:
            rows_by_hour[row["line_item_usage_start_date"].hour][row["line_item_usage_type"]] = row
    assert {hour: set(rows) for hour, rows in rows_by_hour.items()} == {
        1: {"InstanceUsage:db.m5.large", "RDS:GP3-Storage", "RDS:GP3-PIOPS"},
        2: {"RDS:GP3-Storage", "RDS:GP3-PIOPS"},
        3: {"RDS:GP3-Storage", "RDS:GP3-PIOPS"},
        4: {"RDS:GP3-Storage", "RDS:GP3-PIOPS"},
        5: {"InstanceUsage:db.m5.large", "RDS:GP3-Storage", "RDS:GP3-PIOPS"},
        6: {"InstanceUsage:db.m5.large", "RDS:GP3-Storage", "RDS:GP3-PIOPS"},
    }

    for hour in (2, 3, 4):
        assert "InstanceUsage:db.m5.large" not in rows_by_hour[hour]
        storage_row = rows_by_hour[hour]["RDS:GP3-Storage"]
        assert float(storage_row["line_item_usage_amount"]) == pytest.approx(200 / HOURS_PER_MONTH)
        assert float(storage_row["line_item_unblended_rate"]) == pytest.approx(storage_rate)
        assert float(storage_row["line_item_unblended_cost"]) == pytest.approx(storage_cost)

        iops_row = rows_by_hour[hour]["RDS:GP3-PIOPS"]
        assert float(iops_row["line_item_usage_amount"]) == pytest.approx(1000 / HOURS_PER_MONTH)
        assert float(iops_row["line_item_unblended_rate"]) == pytest.approx(iops_rate)
        assert float(iops_row["line_item_unblended_cost"]) == pytest.approx(iops_cost)

    # FOCUS renders the same hourly totals and rows as CUR 2.0.
    assert run.focus_cost_by_hour() == pytest.approx(expected, abs=1e-9)
    assert sum(run.focus_cost_by_hour().values()) == pytest.approx(
        sum(run.cost_by_hour().values()), abs=1e-9
    )


def test_ground_truth_deltas_match_rds_stop_start_and_delete(tmp_path: Path) -> None:
    """Stop/start moves only instance hours; deleting a stopped instance drops storage+IOPS."""
    on = {"selector": "tag:Svc=rds"}
    events = [
        {
            "hour": 0,
            "action": "create_rds_instances",
            "count": 1,
            "db_instance_class": "db.m5.large",
            "engine": "postgres",
            "allocated_storage": 200,
            "storage_type": "gp3",
            "iops": 4000,
            "tags": {"Svc": "rds"},
        },
        {"hour": 2, "action": "stop_rds_instances", **on},
        {"hour": 4, "action": "start_rds_instances", **on},
        {"hour": 6, "action": "stop_rds_instances", **on},
        {"hour": 8, "action": "delete_rds_instances", **on},
    ]
    run = run_events(tmp_path, events, hours=10)
    (instance,) = tagged(run, "rds")
    assert run.director.refused_actions == []

    region = rates(run.director.pricing_loader, "rds")
    instance_cost = float(region["postgres"]["db.m5.large"]["hourly_price"])
    storage_cost = 200 * float(region["storage"]["gp3_per_gb_month"]) / HOURS_PER_MONTH
    iops_cost = (4000 - 3000) * float(region["storage"]["gp3_per_iops_month"]) / HOURS_PER_MONTH
    direct_cost = storage_cost + iops_cost

    deltas = [
        float(record["cost_delta"])
        for record in run.ground_truth
        if record["event_type"] == "state_change"
        and record["resource_id"] == instance.id
        and record["cost_delta"]
    ]
    assert deltas == pytest.approx(
        [
            instance_cost + direct_cost,
            -instance_cost,
            instance_cost,
            -instance_cost,
            -direct_cost,
        ]
    )
    assert _reconciliation_errors(run.ground_truth) == []


def test_stopped_rds_instance_restarts_after_seven_days(tmp_path: Path) -> None:
    """AWS restarts a stopped instance after seven days, resuming instance-hour billing."""
    on = {"selector": "tag:Svc=rds"}
    events = [
        {
            "hour": 0,
            "action": "create_rds_instances",
            "count": 1,
            "db_instance_class": "db.m5.large",
            "engine": "postgres",
            "allocated_storage": 200,
            "storage_type": "gp3",
            "iops": 4000,
            "tags": {"Svc": "rds"},
        },
        {"hour": 2, "action": "stop_rds_instances", **on},
    ]
    run = run_events(tmp_path, events, hours=175)
    (instance,) = tagged(run, "rds")
    assert run.director.refused_actions == []
    assert instance.state is ResourceState.ACTIVE
    assert instance.rds_state is RDSState.AVAILABLE

    region = rates(run.director.pricing_loader, "rds")
    storage_rates = region["storage"]
    instance_cost = float(region["postgres"]["db.m5.large"]["hourly_price"])
    storage_cost = 200 * float(storage_rates["gp3_per_gb_month"]) / HOURS_PER_MONTH
    iops_cost = (4000 - 3000) * float(storage_rates["gp3_per_iops_month"]) / HOURS_PER_MONTH
    direct_cost = storage_cost + iops_cost
    full_cost = instance_cost + direct_cost

    # Stop completes in the same hour (2), the seven-day timer fires during
    # hour 170, and the start completes within that hour; hourly rows anchor
    # the resumed instance billing at hour 171.
    expected = {
        1: full_cost,
        **dict.fromkeys(range(2, 171), direct_cost),
        **dict.fromkeys(range(171, 175), full_cost),
    }
    assert resource_cost_by_hour(run, instance.id) == pytest.approx(expected)
    expected_by_hour_of_day = _costs_by_hour_of_day(expected)
    assert run.cost_by_hour() == pytest.approx(expected_by_hour_of_day)
    assert run.focus_cost_by_hour() == pytest.approx(expected_by_hour_of_day, abs=1e-9)
    assert sum(run.focus_cost_by_hour().values()) == pytest.approx(
        sum(run.cost_by_hour().values()), abs=1e-6
    )

    usage_types_by_hour = _usage_types_by_hour(run, instance.id)
    full_types = {"InstanceUsage:db.m5.large", "RDS:GP3-Storage", "RDS:GP3-PIOPS"}
    direct_types = {"RDS:GP3-Storage", "RDS:GP3-PIOPS"}
    for hour in (1, 171, 174):
        assert usage_types_by_hour[hour] == full_types
    for hour in (2, 100, 170):
        assert usage_types_by_hour[hour] == direct_types

    states = [transition.state for transition in instance.state_transitions]
    assert states == [
        RDSState.CREATING,
        RDSState.AVAILABLE,
        RDSState.STOPPING,
        RDSState.STOPPED,
        RDSState.STARTING,
        RDSState.AVAILABLE,
    ]

    assert run.cost_deltas() == pytest.approx([full_cost, -instance_cost, instance_cost])
    state_changes = [
        record
        for record in run.ground_truth
        if record["event_type"] == "state_change" and record["resource_id"] == instance.id
    ]
    assert any(
        record["previous_state"] == "stopped" and record["new_state"] == "pending"
        for record in state_changes
    )
    assert any(
        record["previous_state"] == "pending"
        and record["new_state"] == "active"
        and float(record["cost_delta"]) == pytest.approx(instance_cost)
        for record in state_changes
    )
    assert _reconciliation_errors(run.ground_truth) == []


def test_rds_instance_stays_stopped_just_before_seven_days(tmp_path: Path) -> None:
    """A stop lasting just under seven days does not restart at the 170-hour mark."""
    on = {"selector": "tag:Svc=rds"}
    events = [
        {
            "hour": 0,
            "action": "create_rds_instances",
            "count": 1,
            "db_instance_class": "db.m5.large",
            "engine": "postgres",
            "allocated_storage": 200,
            "storage_type": "gp3",
            "iops": 4000,
            "tags": {"Svc": "rds"},
        },
        {"hour": 2, "action": "stop_rds_instances", **on},
    ]
    run = run_events(tmp_path, events, hours=170)
    (instance,) = tagged(run, "rds")
    assert run.director.refused_actions == []
    assert instance.state is ResourceState.STOPPED
    assert instance.rds_state is RDSState.STOPPED

    region = rates(run.director.pricing_loader, "rds")
    storage_rates = region["storage"]
    instance_cost = float(region["postgres"]["db.m5.large"]["hourly_price"])
    storage_cost = 200 * float(storage_rates["gp3_per_gb_month"]) / HOURS_PER_MONTH
    iops_cost = (4000 - 3000) * float(storage_rates["gp3_per_iops_month"]) / HOURS_PER_MONTH
    direct_cost = storage_cost + iops_cost
    expected = {1: instance_cost + direct_cost, **dict.fromkeys(range(2, 170), direct_cost)}
    assert resource_cost_by_hour(run, instance.id) == pytest.approx(expected)
    usage_types_by_hour = _usage_types_by_hour(run, instance.id)
    assert all(
        usage_types == {"RDS:GP3-Storage", "RDS:GP3-PIOPS"}
        for hour, usage_types in usage_types_by_hour.items()
        if hour >= 2
    )


def test_rds_manual_restart_then_second_stop_gets_a_full_seven_day_window(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A manual start cancels the old timer; a later stop gets its own full seven days."""
    on = {"selector": "tag:Svc=rds"}
    events = [
        {
            "hour": 0,
            "action": "create_rds_instances",
            "count": 1,
            "db_instance_class": "db.m5.large",
            "engine": "postgres",
            "allocated_storage": 200,
            "storage_type": "gp3",
            "iops": 4000,
            "tags": {"Svc": "rds"},
        },
        {"hour": 2, "action": "stop_rds_instances", **on},
        {"hour": 5, "action": "start_rds_instances", **on},
        {"hour": 8, "action": "stop_rds_instances", **on},
    ]
    with caplog.at_level(logging.DEBUG, logger="curgen.director.services.rds"):
        run = run_events(tmp_path, events, hours=180)
    (instance,) = tagged(run, "rds")
    assert run.director.refused_actions == []
    assert instance.state is ResourceState.ACTIVE
    assert instance.rds_state is RDSState.AVAILABLE

    rds_logs = [
        record for record in caplog.records if record.name == "curgen.director.services.rds"
    ]
    assert not [record for record in rds_logs if record.levelno >= logging.WARNING]
    assert any(
        record.levelno == logging.DEBUG and "stale" in record.getMessage() for record in rds_logs
    )

    region = rates(run.director.pricing_loader, "rds")
    storage_rates = region["storage"]
    instance_cost = float(region["postgres"]["db.m5.large"]["hourly_price"])
    storage_cost = 200 * float(storage_rates["gp3_per_gb_month"]) / HOURS_PER_MONTH
    iops_cost = (4000 - 3000) * float(storage_rates["gp3_per_iops_month"]) / HOURS_PER_MONTH
    direct_cost = storage_cost + iops_cost
    full_cost = instance_cost + direct_cost

    # The stale timer from the first stop fires during hour 170 and does
    # nothing. The second stop's timer fires during hour 176 and completes in
    # that hour, so instance hours resume at the anchored hour 177.
    running_hours = {1, 6, 7, 177, 178, 179}
    expected = {hour: full_cost if hour in running_hours else direct_cost for hour in range(1, 180)}
    assert resource_cost_by_hour(run, instance.id) == pytest.approx(expected)
    assert run.cost_by_hour() == pytest.approx(_costs_by_hour_of_day(expected))
    assert run.cost_deltas() == pytest.approx(
        [
            full_cost,
            -instance_cost,
            instance_cost,
            -instance_cost,
            instance_cost,
        ]
    )
    assert _reconciliation_errors(run.ground_truth) == []


def test_deleted_stopped_rds_instance_is_not_restarted_by_stale_timer(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Deleting a stopped instance invalidates the timer; it fires silently after seven days."""
    on = {"selector": "tag:Svc=rds"}
    events = [
        {
            "hour": 0,
            "action": "create_rds_instances",
            "count": 1,
            "db_instance_class": "db.m5.large",
            "engine": "postgres",
            "allocated_storage": 200,
            "storage_type": "gp3",
            "iops": 4000,
            "tags": {"Svc": "rds"},
        },
        {"hour": 2, "action": "stop_rds_instances", **on},
        {"hour": 3, "action": "delete_rds_instances", **on},
    ]
    with caplog.at_level(logging.DEBUG, logger="curgen.director.services.rds"):
        run = run_events(tmp_path, events, hours=171)
    (instance,) = tagged(run, "rds")
    assert run.director.refused_actions == []
    assert instance.state is ResourceState.TERMINATED
    assert instance.rds_state is RDSState.DELETED

    rds_logs = [
        record for record in caplog.records if record.name == "curgen.director.services.rds"
    ]
    assert not [record for record in rds_logs if record.levelno >= logging.WARNING]
    assert any(
        record.levelno == logging.DEBUG and "stale" in record.getMessage() for record in rds_logs
    )

    region = rates(run.director.pricing_loader, "rds")
    storage_rates = region["storage"]
    instance_cost = float(region["postgres"]["db.m5.large"]["hourly_price"])
    storage_cost = 200 * float(storage_rates["gp3_per_gb_month"]) / HOURS_PER_MONTH
    iops_cost = (4000 - 3000) * float(storage_rates["gp3_per_iops_month"]) / HOURS_PER_MONTH
    direct_cost = storage_cost + iops_cost
    assert resource_cost_by_hour(run, instance.id) == pytest.approx(
        {1: instance_cost + direct_cost, 2: direct_cost}
    )
    assert set(_usage_types_by_hour(run, instance.id)) == {1, 2}
    assert _reconciliation_errors(run.ground_truth) == []


def test_rds_stop_shorter_than_seven_days_unchanged(tmp_path: Path) -> None:
    """A stop that ends before seven days keeps billing only storage and IOPS."""
    on = {"selector": "tag:Svc=rds"}
    events = [
        {
            "hour": 0,
            "action": "create_rds_instances",
            "count": 1,
            "db_instance_class": "db.m5.large",
            "engine": "postgres",
            "allocated_storage": 200,
            "storage_type": "gp3",
            "iops": 4000,
            "tags": {"Svc": "rds"},
        },
        {"hour": 2, "action": "stop_rds_instances", **on},
    ]
    run = run_events(tmp_path, events, hours=50)
    (instance,) = tagged(run, "rds")
    assert run.director.refused_actions == []
    assert instance.state is ResourceState.STOPPED
    assert instance.rds_state is RDSState.STOPPED

    region = rates(run.director.pricing_loader, "rds")
    storage_rates = region["storage"]
    instance_cost = float(region["postgres"]["db.m5.large"]["hourly_price"])
    storage_cost = 200 * float(storage_rates["gp3_per_gb_month"]) / HOURS_PER_MONTH
    iops_cost = (4000 - 3000) * float(storage_rates["gp3_per_iops_month"]) / HOURS_PER_MONTH
    direct_cost = storage_cost + iops_cost
    expected = {1: instance_cost + direct_cost, **dict.fromkeys(range(2, 50), direct_cost)}
    assert resource_cost_by_hour(run, instance.id) == pytest.approx(expected)


def test_rds_stays_running_after_automatic_restart(tmp_path: Path) -> None:
    """After the automatic restart completes, no extra stop or restart occurs."""
    on = {"selector": "tag:Svc=rds"}
    events = [
        {
            "hour": 0,
            "action": "create_rds_instances",
            "count": 1,
            "db_instance_class": "db.m5.large",
            "engine": "postgres",
            "allocated_storage": 200,
            "storage_type": "gp3",
            "iops": 4000,
            "tags": {"Svc": "rds"},
        },
        {"hour": 2, "action": "stop_rds_instances", **on},
    ]
    run = run_events(tmp_path, events, hours=180)
    (instance,) = tagged(run, "rds")
    assert run.director.refused_actions == []
    assert instance.state is ResourceState.ACTIVE
    assert instance.rds_state is RDSState.AVAILABLE

    region = rates(run.director.pricing_loader, "rds")
    storage_rates = region["storage"]
    instance_cost = float(region["postgres"]["db.m5.large"]["hourly_price"])
    storage_cost = 200 * float(storage_rates["gp3_per_gb_month"]) / HOURS_PER_MONTH
    iops_cost = (4000 - 3000) * float(storage_rates["gp3_per_iops_month"]) / HOURS_PER_MONTH
    direct_cost = storage_cost + iops_cost
    full_cost = instance_cost + direct_cost
    expected = {
        1: full_cost,
        **dict.fromkeys(range(2, 171), direct_cost),
        **dict.fromkeys(range(171, 180), full_cost),
    }
    assert resource_cost_by_hour(run, instance.id) == pytest.approx(expected)
    assert run.cost_deltas() == pytest.approx([full_cost, -instance_cost, instance_cost])

    states = [transition.state for transition in instance.state_transitions]
    assert states.count(RDSState.STOPPING) == 1
    assert states.count(RDSState.STOPPED) == 1
    assert states.count(RDSState.STARTING) == 1
    assert states.count(RDSState.AVAILABLE) == 2
    assert _reconciliation_errors(run.ground_truth) == []


@pytest.mark.parametrize(
    ("base_state", "rds_state"),
    [
        (ResourceState.ACTIVE, RDSState.AVAILABLE),
        (ResourceState.ACTIVE, RDSState.STOPPING),
        (ResourceState.STOPPED, RDSState.STOPPED),
        (ResourceState.PENDING, RDSState.STARTING),
    ],
)
def test_billable_rds_states_include_stop_and_start_transitions(
    base_state: ResourceState, rds_state: RDSState
) -> None:
    """Both resource and key forms accept the four states that still bill storage/IOPS."""
    resource = RDSResource(
        id="rds-1",
        resource_type="rds",
        account_id="111122223333",
        region="us-east-1",
        state=base_state,
        created_at=datetime(2026, 1, 1),
        db_instance_identifier="d",
        db_instance_arn="arn:d",
        db_instance_class="db.r5.large",
        engine="postgres",
        allocated_storage=100,
        storage_type="gp3",
        iops=3000,
        multi_az=True,
        rds_state=rds_state,
    )
    assert is_billable(resource=resource) is True
    assert is_billable(key=extract_billing_key(resource)) is True


@pytest.mark.parametrize(
    ("base_state", "rds_state"),
    [
        (ResourceState.CREATING, RDSState.CREATING),
        (ResourceState.DELETING, RDSState.DELETING),
        (ResourceState.TERMINATED, RDSState.DELETED),
        (ResourceState.TERMINATED, RDSState.AVAILABLE),
        (ResourceState.ACTIVE, RDSState.DELETING),
        (ResourceState.CREATING, RDSState.AVAILABLE),
        (ResourceState.DELETING, RDSState.AVAILABLE),
    ],
)
def test_non_billable_rds_states_never_bill(base_state: ResourceState, rds_state: RDSState) -> None:
    """Creating/deleting/deleted and any terminated instance are free in both call forms."""
    resource = RDSResource(
        id="rds-1",
        resource_type="rds",
        account_id="111122223333",
        region="us-east-1",
        state=base_state,
        created_at=datetime(2026, 1, 1),
        db_instance_identifier="d",
        db_instance_arn="arn:d",
        db_instance_class="db.r5.large",
        engine="postgres",
        allocated_storage=100,
        storage_type="gp3",
        iops=3000,
        multi_az=True,
        rds_state=rds_state,
    )
    assert is_billable(resource=resource) is False
    assert is_billable(key=extract_billing_key(resource)) is False


@pytest.mark.parametrize(
    ("rds_state", "expected"),
    [
        (RDSState.AVAILABLE, True),
        ("available", True),
        (RDSState.STOPPING, False),
        (RDSState.STOPPED, False),
        (RDSState.STARTING, False),
        (RDSState.CREATING, False),
        (RDSState.DELETING, False),
        (RDSState.DELETED, False),
        ("stopped", False),
    ],
)
def test_rds_instance_hours_bill_only_in_available(
    rds_state: RDSState | str, expected: bool
) -> None:
    """The shared helper is the single AVAILABLE-only rule for instance hours/Support."""
    assert rds_instance_hours_billable(rds_state) is expected
