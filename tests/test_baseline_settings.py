"""Baseline resource settings reach the resource and bill from hour 0.

``BaselineResource`` fields other than identity/placement used to be accepted and
silently dropped. These tests drive the real director, read the CUR rows and check
quantities and costs computed from the bundled rates rather than from the pricing
methods under test. Baseline and scripted creation with the same settings must bill
the same hourly amount.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from curgen.director import FluxDirector
from curgen.models import RDSState, ResourceState, S3StorageClass
from curgen.observers.ground_truth import GroundTruthObserver
from curgen.scenario import BaselineResource, ScenarioConfig
from tests.service_helpers import ServiceRun, rates, run_events
from tests.test_ground_truth_reconciliation import _reconciliation_errors

GIB = 1024**3
HOURS_PER_MONTH = 730


def _tagged(run: ServiceRun, key: str, value: str) -> list[Any]:
    return [r for r in run.director.world.get_all_resources() if r.tags.get(key) == value]


def _rows_for(
    run: ServiceRun, resource_id: str, hour: int, usage_type: str | None = None
) -> list[dict[str, Any]]:
    rows = [
        row
        for row in run.cur_rows
        if row["line_item_resource_id"] == resource_id
        and row["line_item_usage_start_date"].hour == hour
    ]
    if usage_type is not None:
        rows = [row for row in rows if row["line_item_usage_type"] == usage_type]
    return rows


def _single_row(run: ServiceRun, resource_id: str, hour: int, usage_type: str) -> dict[str, Any]:
    (row,) = _rows_for(run, resource_id, hour, usage_type)
    return row


def _usage_types_at_sim_hour(run: ServiceRun, resource_id: str, sim_hour: int) -> set[str]:
    start = run.director.scenario.simulation.start_date.replace(tzinfo=None)
    return {
        row["line_item_usage_type"]
        for row in run.cur_rows
        if row["line_item_resource_id"] == resource_id
        and int(
            (row["line_item_usage_start_date"].replace(tzinfo=None) - start).total_seconds() // 3600
        )
        == sim_hour
    }


def _resource_hour_cost(run: ServiceRun, resource_id: str, hour: int) -> float:
    return sum(float(row["line_item_unblended_cost"]) for row in _rows_for(run, resource_id, hour))


def _elb_hourly(loader: Any, lb_type: str, lcu_hours: float) -> float:
    rate = rates(loader, "elb")[lb_type]
    return float(rate["hourly_price"]) + lcu_hours * float(rate["lcu_hour_price"])


def _s3_hourly(loader: Any, storage_gb: float, storage_class: str) -> float:
    rate = float(rates(loader, "s3")["storage"][storage_class]["per_gb_month"])
    return storage_gb * rate / HOURS_PER_MONTH


def _ddb_hourly(loader: Any, rcu: int, wcu: int, storage_gb: float) -> float:
    rate = rates(loader, "dynamodb")
    return (
        rcu * float(rate["provisioned"]["read_capacity_unit_per_hour"])
        + wcu * float(rate["provisioned"]["write_capacity_unit_per_hour"])
        + storage_gb * float(rate["storage"]["gb_per_hour"])
    )


def _rds_hourly(
    loader: Any,
    engine: str,
    db_instance_class: str,
    allocated_storage: int,
    storage_type: str,
    iops: int | None,
) -> float:
    region = rates(loader, "rds")
    storage = region["storage"]
    total = float(region[engine][db_instance_class]["hourly_price"])
    total += allocated_storage * float(storage[f"{storage_type}_per_gb_month"]) / HOURS_PER_MONTH
    if storage_type in ("io1", "io2") and iops is not None:
        total += iops * float(storage[f"{storage_type}_per_iops_month"]) / HOURS_PER_MONTH
    elif storage_type == "gp3" and iops is not None and iops > 3000:
        total += (iops - 3000) * float(storage["gp3_per_iops_month"]) / HOURS_PER_MONTH
    return total


def _run_with_demand(tmp_path: Path, baseline: list[dict[str, Any]]) -> list[dict[str, Any]]:
    scenario = ScenarioConfig.model_validate(
        {
            "company": "Test Corp",
            "seed": 42,
            "simulation": {
                "start_date": "2024-01-15T00:00:00Z",
                "duration_hours": 1,
                "accounts": [{"id": "123456789012", "name": "test", "regions": ["us-east-1"]}],
            },
            "baseline": {"resources": baseline},
        }
    )
    director = FluxDirector(scenario=scenario, output_dir=tmp_path)
    director.add_observer(
        GroundTruthObserver(
            output_dir=tmp_path,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
        )
    )
    director.run()
    return [
        json.loads(line)
        for path in sorted((tmp_path / "ground_truth").glob("*.jsonl"))
        for line in path.read_text().splitlines()
        if line.strip()
    ]


# --------------------------------------------------------------------------- ELB


def test_baseline_elb_lcu_hours_bills_capacity_units(tmp_path: Path) -> None:
    run = run_events(
        tmp_path,
        [],
        hours=2,
        baseline=[
            {
                "service": "elb",
                "count": 1,
                "lb_type": "application",
                "lcu_hours": 50.0,
                "tags": {"Svc": "elb"},
            }
        ],
    )
    (load_balancer,) = _tagged(run, "Svc", "elb")
    assert load_balancer.lcu_hours == 50.0

    rate = rates(run.director.pricing_loader, "elb")["application"]
    expected_hourly = float(rate["hourly_price"]) + 50.0 * float(rate["lcu_hour_price"])
    for hour in (0, 1):
        fixed = _single_row(run, load_balancer.id, hour, "LoadBalancerUsage")
        assert float(fixed["line_item_usage_amount"]) == 1.0
        assert float(fixed["line_item_unblended_rate"]) == pytest.approx(rate["hourly_price"])
        assert float(fixed["line_item_unblended_cost"]) == pytest.approx(rate["hourly_price"])

        capacity = _single_row(run, load_balancer.id, hour, "LCUUsage")
        assert float(capacity["line_item_usage_amount"]) == 50.0
        assert float(capacity["line_item_unblended_rate"]) == pytest.approx(rate["lcu_hour_price"])
        assert float(capacity["line_item_unblended_cost"]) == pytest.approx(
            50.0 * float(rate["lcu_hour_price"])
        )
        assert _resource_hour_cost(run, load_balancer.id, hour) == pytest.approx(expected_hourly)

    checkpoints = run.checkpoints()
    assert checkpoints[0] == pytest.approx(expected_hourly)
    assert checkpoints[1] == pytest.approx(expected_hourly)


# --------------------------------------------------------------------------- S3


def test_baseline_s3_storage_gb_bills_storage_from_hour_zero(tmp_path: Path) -> None:
    run = run_events(
        tmp_path,
        [],
        hours=2,
        baseline=[
            {
                "service": "s3",
                "count": 1,
                "storage_gb": 1000,
                "tags": {"Svc": "s3"},
            }
        ],
    )
    (bucket,) = _tagged(run, "Svc", "s3")
    assert bucket.storage_bytes == 1000 * GIB

    rate = float(rates(run.director.pricing_loader, "s3")["storage"]["STANDARD"]["per_gb_month"])
    expected_hourly = 1000 * rate / HOURS_PER_MONTH
    for hour in (0, 1):
        row = _single_row(run, bucket.id, hour, "TimedStorage-ByteHrs")
        assert float(row["line_item_usage_amount"]) == pytest.approx(1000 / HOURS_PER_MONTH)
        assert float(row["line_item_unblended_rate"]) == pytest.approx(rate)
        assert float(row["line_item_unblended_cost"]) == pytest.approx(expected_hourly)
        assert _resource_hour_cost(run, bucket.id, hour) == pytest.approx(expected_hourly)
    assert run.checkpoints()[0] == pytest.approx(expected_hourly)


def test_baseline_s3_storage_class_selects_the_rate_and_usage_type(tmp_path: Path) -> None:
    run = run_events(
        tmp_path,
        [],
        hours=1,
        baseline=[
            {
                "service": "s3",
                "count": 1,
                "storage_gb": 250,
                "storage_class": "GLACIER",
                "tags": {"Svc": "s3"},
            }
        ],
    )
    (bucket,) = _tagged(run, "Svc", "s3")
    assert bucket.storage_class is S3StorageClass.GLACIER

    rate = float(rates(run.director.pricing_loader, "s3")["storage"]["GLACIER"]["per_gb_month"])
    expected_hourly = 250 * rate / HOURS_PER_MONTH
    row = _single_row(run, bucket.id, 0, "TimedStorage-GlacierByteHrs")
    assert float(row["line_item_usage_amount"]) == pytest.approx(250 / HOURS_PER_MONTH)
    assert float(row["line_item_unblended_rate"]) == pytest.approx(rate)
    assert float(row["line_item_unblended_cost"]) == pytest.approx(expected_hourly)
    assert run.checkpoints()[0] == pytest.approx(expected_hourly)


def test_baseline_s3_bucket_name_is_used_as_given(tmp_path: Path) -> None:
    run = run_events(
        tmp_path,
        [],
        hours=1,
        baseline=[{"service": "s3", "count": 1, "bucket_name": "custom-bucket"}],
    )
    (bucket,) = run.director.world.get_all_resources()
    assert bucket.bucket_name == "custom-bucket"
    assert bucket.id == "custom-bucket"


# --------------------------------------------------------------------------- DynamoDB


def test_baseline_dynamodb_storage_gb_alias_bills_storage(tmp_path: Path) -> None:
    run = run_events(
        tmp_path,
        [],
        hours=2,
        baseline=[
            {
                "service": "dynamodb",
                "count": 1,
                "billing_mode": "PROVISIONED",
                "read_capacity_units": 10,
                "write_capacity_units": 20,
                "storage_gb": 25.5,
                "tags": {"Svc": "ddb"},
            }
        ],
    )
    (table,) = _tagged(run, "Svc", "ddb")
    assert table.storage_gb == 25.5

    rate = rates(run.director.pricing_loader, "dynamodb")
    read_cost = 10 * float(rate["provisioned"]["read_capacity_unit_per_hour"])
    write_cost = 20 * float(rate["provisioned"]["write_capacity_unit_per_hour"])
    storage_cost = 25.5 * float(rate["storage"]["gb_per_hour"])
    for hour in (0, 1):
        read = _single_row(run, table.id, hour, "ReadCapacityUnit-Hrs")
        assert float(read["line_item_usage_amount"]) == 10.0
        assert float(read["line_item_unblended_rate"]) == pytest.approx(
            rate["provisioned"]["read_capacity_unit_per_hour"]
        )
        assert float(read["line_item_unblended_cost"]) == pytest.approx(read_cost)

        write = _single_row(run, table.id, hour, "WriteCapacityUnit-Hrs")
        assert float(write["line_item_usage_amount"]) == 20.0
        assert float(write["line_item_unblended_rate"]) == pytest.approx(
            rate["provisioned"]["write_capacity_unit_per_hour"]
        )
        assert float(write["line_item_unblended_cost"]) == pytest.approx(write_cost)

        storage = _single_row(run, table.id, hour, "TimedStorage-ByteHrs")
        assert float(storage["line_item_usage_amount"]) == pytest.approx(25.5 / HOURS_PER_MONTH)
        assert float(storage["line_item_unblended_rate"]) == pytest.approx(
            rate["storage"]["gb_per_hour"] * HOURS_PER_MONTH
        )
        assert float(storage["line_item_unblended_cost"]) == pytest.approx(storage_cost)
        assert _resource_hour_cost(run, table.id, hour) == pytest.approx(
            read_cost + write_cost + storage_cost
        )

    assert run.checkpoints()[0] == pytest.approx(read_cost + write_cost + storage_cost)


@pytest.mark.parametrize(
    "storage_fields",
    [
        {"storage_gb": 12.5},
        {"storage_gb_ddb": 12.5},
        {"storage_gb": 12.5, "storage_gb_ddb": 12.5},
    ],
    ids=["storage_gb", "storage_gb_ddb", "both-equal"],
)
def test_baseline_dynamodb_storage_synonyms_both_work(
    tmp_path: Path, storage_fields: dict[str, Any]
) -> None:
    run = run_events(
        tmp_path,
        [],
        hours=1,
        baseline=[
            {
                "service": "dynamodb",
                "count": 1,
                "billing_mode": "PROVISIONED",
                "read_capacity_units": 5,
                "write_capacity_units": 5,
                **storage_fields,
            }
        ],
    )
    (table,) = run.director.world.get_all_resources()
    assert table.storage_gb == 12.5


def test_baseline_dynamodb_conflicting_storage_synonyms_is_a_load_error() -> None:
    with pytest.raises(ValidationError, match="synonyms"):
        BaselineResource(service="dynamodb", storage_gb=10.0, storage_gb_ddb=20.0)


# --------------------------------------------------------------------------- RDS


def test_baseline_rds_iops_bills_provisioned_iops(tmp_path: Path) -> None:
    run = run_events(
        tmp_path,
        [],
        hours=2,
        baseline=[
            {
                "service": "rds",
                "count": 1,
                "db_instance_class": "db.m5.large",
                "engine": "postgres",
                "allocated_storage": 200,
                "storage_type": "io1",
                "iops": 5000,
                "tags": {"Svc": "rds"},
            }
        ],
    )
    (instance,) = _tagged(run, "Svc", "rds")
    assert instance.iops == 5000

    region = rates(run.director.pricing_loader, "rds")
    storage_rates = region["storage"]
    instance_cost = float(region["postgres"]["db.m5.large"]["hourly_price"])
    storage_cost = 200 * float(storage_rates["io1_per_gb_month"]) / HOURS_PER_MONTH
    iops_cost = 5000 * float(storage_rates["io1_per_iops_month"]) / HOURS_PER_MONTH
    expected_hourly = instance_cost + storage_cost + iops_cost

    for hour in (0, 1):
        compute_row = _single_row(run, instance.id, hour, "InstanceUsage:db.m5.large")
        assert float(compute_row["line_item_usage_amount"]) == 1.0
        assert float(compute_row["line_item_unblended_rate"]) == pytest.approx(instance_cost)
        assert float(compute_row["line_item_unblended_cost"]) == pytest.approx(instance_cost)

        storage_row = _single_row(run, instance.id, hour, "RDS:PIOPS-Storage")
        assert float(storage_row["line_item_usage_amount"]) == pytest.approx(200 / HOURS_PER_MONTH)
        assert float(storage_row["line_item_unblended_rate"]) == pytest.approx(
            storage_rates["io1_per_gb_month"]
        )
        assert float(storage_row["line_item_unblended_cost"]) == pytest.approx(storage_cost)

        iops_row = _single_row(run, instance.id, hour, "RDS:PIOPS")
        assert float(iops_row["line_item_usage_amount"]) == pytest.approx(5000 / HOURS_PER_MONTH)
        assert float(iops_row["line_item_unblended_rate"]) == pytest.approx(
            storage_rates["io1_per_iops_month"]
        )
        assert float(iops_row["line_item_unblended_cost"]) == pytest.approx(iops_cost)
        assert _resource_hour_cost(run, instance.id, hour) == pytest.approx(expected_hourly)

    assert run.checkpoints()[0] == pytest.approx(expected_hourly)


def test_baseline_rds_stopped_bills_storage_and_iops_only(tmp_path: Path) -> None:
    run = run_events(
        tmp_path,
        [],
        hours=2,
        baseline=[
            {
                "service": "rds",
                "count": 1,
                "db_instance_class": "db.m5.large",
                "engine": "postgres",
                "allocated_storage": 200,
                "storage_type": "io1",
                "iops": 5000,
                "state": "stopped",
                "tags": {"Svc": "rds"},
            }
        ],
    )
    (instance,) = _tagged(run, "Svc", "rds")
    assert instance.state is ResourceState.STOPPED
    assert instance.rds_state is RDSState.STOPPED

    region = rates(run.director.pricing_loader, "rds")
    storage_rates = region["storage"]
    storage_cost = 200 * float(storage_rates["io1_per_gb_month"]) / HOURS_PER_MONTH
    iops_cost = 5000 * float(storage_rates["io1_per_iops_month"]) / HOURS_PER_MONTH
    expected_hourly = storage_cost + iops_cost

    for hour in (0, 1):
        usage_types = {row["line_item_usage_type"] for row in _rows_for(run, instance.id, hour)}
        assert usage_types == {"RDS:PIOPS-Storage", "RDS:PIOPS"}
        storage_row = _single_row(run, instance.id, hour, "RDS:PIOPS-Storage")
        assert float(storage_row["line_item_usage_amount"]) == pytest.approx(200 / HOURS_PER_MONTH)
        assert float(storage_row["line_item_unblended_rate"]) == pytest.approx(
            storage_rates["io1_per_gb_month"]
        )
        assert float(storage_row["line_item_unblended_cost"]) == pytest.approx(storage_cost)
        iops_row = _single_row(run, instance.id, hour, "RDS:PIOPS")
        assert float(iops_row["line_item_usage_amount"]) == pytest.approx(5000 / HOURS_PER_MONTH)
        assert float(iops_row["line_item_unblended_rate"]) == pytest.approx(
            storage_rates["io1_per_iops_month"]
        )
        assert float(iops_row["line_item_unblended_cost"]) == pytest.approx(iops_cost)
        assert _resource_hour_cost(run, instance.id, hour) == pytest.approx(expected_hourly)
    assert run.checkpoints() == pytest.approx({0: expected_hourly, 1: expected_hourly})


def test_baseline_rds_stopped_restarts_seven_days_from_simulation_start(tmp_path: Path) -> None:
    """A baseline stopped instance restarts at 7 days from start, not from age_days."""
    run = run_events(
        tmp_path,
        [],
        hours=174,
        baseline=[
            {
                "service": "rds",
                "count": 1,
                "db_instance_class": "db.m5.large",
                "engine": "postgres",
                "allocated_storage": 200,
                "storage_type": "gp3",
                "iops": 4000,
                "state": "stopped",
                "age_days": 300,
                "tags": {"Svc": "rds"},
            }
        ],
    )
    (instance,) = _tagged(run, "Svc", "rds")
    assert run.director.refused_actions == []
    assert instance.state is ResourceState.ACTIVE
    assert instance.rds_state is RDSState.AVAILABLE

    region = rates(run.director.pricing_loader, "rds")
    storage_rates = region["storage"]
    instance_cost = float(region["postgres"]["db.m5.large"]["hourly_price"])
    storage_cost = 200 * float(storage_rates["gp3_per_gb_month"]) / HOURS_PER_MONTH
    iops_cost = (4000 - 3000) * float(storage_rates["gp3_per_iops_month"]) / HOURS_PER_MONTH
    storage_and_iops = storage_cost + iops_cost
    full_hourly = instance_cost + storage_and_iops

    # The timer fires at t=168h (simulation start + 7 days) even though
    # created_at is 300 days earlier; the start completes mid-hour and the
    # resumed instance billing anchors at hour 169.
    expected = {
        **dict.fromkeys(range(0, 169), storage_and_iops),
        **dict.fromkeys(range(169, 174), full_hourly),
    }
    expected_by_hour_of_day: dict[int, float] = {}
    for hour, cost in expected.items():
        key = hour % 24
        expected_by_hour_of_day[key] = expected_by_hour_of_day.get(key, 0.0) + cost
    assert run.cost_by_hour() == pytest.approx(expected_by_hour_of_day)
    assert run.checkpoints()[168] == pytest.approx(storage_and_iops)
    assert run.checkpoints()[169] == pytest.approx(full_hourly)

    for hour in (0, 167, 168):
        assert _usage_types_at_sim_hour(run, instance.id, hour) == {
            "RDS:GP3-Storage",
            "RDS:GP3-PIOPS",
        }
    for hour in (169, 170, 173):
        assert _usage_types_at_sim_hour(run, instance.id, hour) == {
            "InstanceUsage:db.m5.large",
            "RDS:GP3-Storage",
            "RDS:GP3-PIOPS",
        }

    # Baseline priming starts ground truth at storage+IOPS, so the automatic
    # restart's AVAILABLE transition adds exactly the instance hourly price.
    assert run.cost_deltas() == pytest.approx([instance_cost])
    assert _reconciliation_errors(run.ground_truth) == []


def test_baseline_rds_stopped_can_be_started_and_bills_from_the_restart(tmp_path: Path) -> None:
    run = run_events(
        tmp_path,
        [
            {
                "hour": 2,
                "action": "start_rds_instances",
                "selector": "tag:Svc=rds",
            }
        ],
        hours=6,
        baseline=[
            {
                "service": "rds",
                "count": 1,
                "db_instance_class": "db.m5.large",
                "engine": "postgres",
                "allocated_storage": 200,
                "storage_type": "gp3",
                "iops": 4000,
                "state": "stopped",
                "tags": {"Svc": "rds"},
            }
        ],
    )
    (instance,) = _tagged(run, "Svc", "rds")
    assert run.director.refused_actions == []
    assert instance.state is ResourceState.ACTIVE
    assert instance.rds_state is RDSState.AVAILABLE

    region = rates(run.director.pricing_loader, "rds")
    storage_rates = region["storage"]
    instance_cost = float(region["postgres"]["db.m5.large"]["hourly_price"])
    storage_cost = 200 * float(storage_rates["gp3_per_gb_month"]) / HOURS_PER_MONTH
    iops_cost = 1000 * float(storage_rates["gp3_per_iops_month"]) / HOURS_PER_MONTH
    storage_and_iops = storage_cost + iops_cost
    expected_hourly = instance_cost + storage_and_iops

    assert run.cost_by_hour() == pytest.approx(
        {
            0: storage_and_iops,
            1: storage_and_iops,
            2: storage_and_iops,
            3: expected_hourly,
            4: expected_hourly,
            5: expected_hourly,
        }
    )
    checkpoints = run.checkpoints()
    assert {hour: checkpoints[hour] for hour in range(6)} == pytest.approx(
        {
            0: storage_and_iops,
            1: storage_and_iops,
            2: storage_and_iops,
            3: expected_hourly,
            4: expected_hourly,
            5: expected_hourly,
        }
    )

    for hour in (0, 1, 2):
        usage_types = {row["line_item_usage_type"] for row in _rows_for(run, instance.id, hour)}
        assert usage_types == {"RDS:GP3-Storage", "RDS:GP3-PIOPS"}

    compute_row = _single_row(run, instance.id, 3, "InstanceUsage:db.m5.large")
    assert float(compute_row["line_item_unblended_cost"]) == pytest.approx(instance_cost)
    storage_row = _single_row(run, instance.id, 3, "RDS:GP3-Storage")
    assert float(storage_row["line_item_usage_amount"]) == pytest.approx(200 / HOURS_PER_MONTH)
    assert float(storage_row["line_item_unblended_cost"]) == pytest.approx(storage_cost)
    iops_row = _single_row(run, instance.id, 3, "RDS:GP3-PIOPS")
    assert float(iops_row["line_item_usage_amount"]) == pytest.approx(1000 / HOURS_PER_MONTH)
    assert float(iops_row["line_item_unblended_rate"]) == pytest.approx(
        storage_rates["gp3_per_iops_month"]
    )
    assert float(iops_row["line_item_unblended_cost"]) == pytest.approx(iops_cost)

    # Baseline priming starts ground truth at storage+IOPS, so the start event is
    # free and only the AVAILABLE transition adds the instance hour.
    assert run.cost_deltas() == pytest.approx([instance_cost])


# --------------------------------------------------------------------------- explicit zero / defaults / bounds


def test_baseline_explicit_zero_values_are_honoured(tmp_path: Path) -> None:
    run = run_events(
        tmp_path,
        [],
        hours=1,
        baseline=[
            {"service": "s3", "count": 1, "storage_gb": 0, "tags": {"Svc": "s3zero"}},
            {
                "service": "dynamodb",
                "count": 1,
                "billing_mode": "PROVISIONED",
                "read_capacity_units": 1,
                "write_capacity_units": 1,
                "storage_gb": 0,
                "tags": {"Svc": "ddbzero"},
            },
            {
                "service": "elb",
                "count": 1,
                "lb_type": "application",
                "lcu_hours": 0,
                "tags": {"Svc": "elbzero"},
            },
        ],
    )
    (bucket,) = _tagged(run, "Svc", "s3zero")
    (table,) = _tagged(run, "Svc", "ddbzero")
    (load_balancer,) = _tagged(run, "Svc", "elbzero")
    assert bucket.storage_bytes == 0
    assert table.storage_gb == 0.0
    assert load_balancer.lcu_hours == 0.0

    ddb_rate = rates(run.director.pricing_loader, "dynamodb")
    expected_ddb = 1 * float(ddb_rate["provisioned"]["read_capacity_unit_per_hour"]) + 1 * float(
        ddb_rate["provisioned"]["write_capacity_unit_per_hour"]
    )
    elb_rate = rates(run.director.pricing_loader, "elb")["application"]
    expected_elb = float(elb_rate["hourly_price"])
    assert _resource_hour_cost(run, bucket.id, 0) == pytest.approx(0.0)
    assert _resource_hour_cost(run, table.id, 0) == pytest.approx(expected_ddb)
    assert _resource_hour_cost(run, load_balancer.id, 0) == pytest.approx(expected_elb)
    assert run.checkpoints()[0] == pytest.approx(expected_ddb + expected_elb)


def test_baseline_omitting_new_fields_keeps_old_defaults(tmp_path: Path) -> None:
    run = run_events(
        tmp_path,
        [],
        hours=1,
        baseline=[
            {"service": "s3", "count": 1, "tags": {"Svc": "s3"}},
            {"service": "dynamodb", "count": 1, "tags": {"Svc": "ddb"}},
            {"service": "elb", "count": 1, "tags": {"Svc": "elb"}},
            {"service": "rds", "count": 1, "tags": {"Svc": "rds"}},
        ],
    )
    (bucket,) = _tagged(run, "Svc", "s3")
    (table,) = _tagged(run, "Svc", "ddb")
    (load_balancer,) = _tagged(run, "Svc", "elb")
    (instance,) = _tagged(run, "Svc", "rds")
    assert bucket.storage_bytes == 0
    assert bucket.storage_class is S3StorageClass.STANDARD
    assert table.storage_gb == 1.0
    assert load_balancer.lcu_hours == 0.0
    assert instance.iops is None


@pytest.mark.parametrize(
    ("fields", "valid"),
    [
        ({"service": "s3", "storage_gb": 0}, True),
        ({"service": "s3", "storage_gb": -1}, False),
        ({"service": "dynamodb", "storage_gb": 0}, True),
        ({"service": "dynamodb", "storage_gb": -0.5}, False),
        ({"service": "elb", "lcu_hours": 0}, True),
        ({"service": "elb", "lcu_hours": -0.1}, False),
        ({"service": "s3", "storage_class": "GLACIER"}, True),
    ],
)
def test_baseline_new_field_bounds(fields: dict[str, Any], valid: bool) -> None:
    if valid:
        BaselineResource(**fields)
    else:
        with pytest.raises(ValidationError):
            BaselineResource(**fields)


@pytest.mark.parametrize("count", [1, 2])
def test_baseline_s3_bucket_name_collision_is_a_load_error(count: int) -> None:
    if count == 1:
        BaselineResource(service="s3", count=1, bucket_name="one-bucket")
    else:
        with pytest.raises(ValidationError, match="bucket_name.*count"):
            BaselineResource(service="s3", count=count, bucket_name="one-bucket")


# --------------------------------------------------------------------------- baseline == scripted


@pytest.mark.parametrize(
    ("baseline_entry", "scripted_event", "expected_hourly"),
    [
        pytest.param(
            {"service": "elb", "lb_type": "application", "lcu_hours": 50.0},
            {"action": "create_load_balancers", "lb_type": "application", "lcu_hours": 50.0},
            lambda loader: _elb_hourly(loader, "application", 50.0),
            id="elb-lcu",
        ),
        pytest.param(
            {"service": "s3", "storage_gb": 1000, "storage_class": "GLACIER"},
            {"action": "create_s3_buckets", "storage_gb": 1000, "storage_class": "GLACIER"},
            lambda loader: _s3_hourly(loader, 1000, "GLACIER"),
            id="s3-storage",
        ),
        pytest.param(
            {
                "service": "dynamodb",
                "billing_mode": "PROVISIONED",
                "read_capacity_units": 10,
                "write_capacity_units": 20,
                "storage_gb": 25,
            },
            {
                "action": "create_tables",
                "billing_mode": "PROVISIONED",
                "rcu": 10,
                "wcu": 20,
                "storage_gb": 25,
            },
            lambda loader: _ddb_hourly(loader, 10, 20, 25),
            id="ddb-storage",
        ),
        pytest.param(
            {
                "service": "rds",
                "db_instance_class": "db.m5.large",
                "engine": "postgres",
                "allocated_storage": 200,
                "storage_type": "io1",
                "iops": 5000,
            },
            {
                "action": "create_rds_instances",
                "db_instance_class": "db.m5.large",
                "engine": "postgres",
                "allocated_storage": 200,
                "storage_type": "io1",
                "iops": 5000,
            },
            lambda loader: _rds_hourly(loader, "postgres", "db.m5.large", 200, "io1", 5000),
            id="rds-iops",
        ),
    ],
)
def test_baseline_and_scripted_creation_bill_the_same_per_hour(
    tmp_path: Path,
    baseline_entry: dict[str, Any],
    scripted_event: dict[str, Any],
    expected_hourly: Any,
) -> None:
    baseline_run = run_events(
        tmp_path / "baseline",
        [],
        hours=2,
        baseline=[{"count": 1, "tags": {"Svc": "x"}, **baseline_entry}],
    )
    scripted_run = run_events(
        tmp_path / "scripted",
        [{"hour": 0, "count": 1, "tags": {"Svc": "x"}, **scripted_event}],
        hours=2,
    )
    loader = baseline_run.director.pricing_loader
    expected = expected_hourly(loader)
    (baseline_resource,) = _tagged(baseline_run, "Svc", "x")
    (scripted_resource,) = _tagged(scripted_run, "Svc", "x")

    baseline_cost = _resource_hour_cost(baseline_run, baseline_resource.id, 1)
    scripted_cost = _resource_hour_cost(scripted_run, scripted_resource.id, 1)
    assert baseline_cost == pytest.approx(expected)
    assert scripted_cost == pytest.approx(expected)
    assert baseline_cost == pytest.approx(scripted_cost)


def test_demand_keeps_baseline_settings_as_its_baseline(tmp_path: Path) -> None:
    """Demand variation re-prices a baseline's declared value, never resets it."""
    records = _run_with_demand(
        tmp_path,
        [
            {"service": "s3", "count": 1, "storage_gb": 1000, "tags": {"Svc": "s3"}},
            {
                "service": "elb",
                "count": 1,
                "lb_type": "application",
                "lcu_hours": 50.0,
                "tags": {"Svc": "elb"},
            },
        ],
    )
    demand_records = [
        record
        for record in records
        if record.get("event_type") == "state_change" and record.get("cause") == "demand"
    ]
    attributes = {
        name: values
        for record in demand_records
        for name, values in record["demand"]["attributes"].items()
    }
    assert attributes["storage_bytes"]["baseline"] == pytest.approx(1000 * GIB)
    assert attributes["storage_bytes"]["value"] > 0
    assert attributes["lcu_hours"]["baseline"] == pytest.approx(50.0)
    assert attributes["lcu_hours"]["value"] > 0
