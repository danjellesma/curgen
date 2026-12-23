"""RDS pricing: instance, storage, provisioned IOPS, backups and Multi-AZ."""

from __future__ import annotations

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
