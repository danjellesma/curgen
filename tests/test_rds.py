"""RDS pricing: instance, storage, provisioned IOPS, backups and Multi-AZ."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from curgen.models import ResourceState
from curgen.pricing import PricingLoader
from tests.priced_run_helpers import (
    billed,
    monthly,
    resource_cost_by_hour,
    synthetic_pricing,
    tagged,
)
from tests.service_helpers import run_events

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


def test_stopped_instance_can_be_deleted_without_billing_again(tmp_path: Path) -> None:
    """Scripted settings price the instance; deleting it from STOPPED adds nothing."""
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
    expected = run.director.pricing_loader.get_rds_hourly_price(
        "postgres", "db.m5.large", 200, "gp3", multi_az=True
    )
    assert resource_cost_by_hour(run, instance.id) == pytest.approx({1: expected})
