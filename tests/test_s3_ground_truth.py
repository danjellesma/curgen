"""S3 storage updates must emit ground-truth cost deltas (issue #97).

``update_s3_bucket_storage`` changes an S3 bucket's bill without changing its
base ``ResourceState``. Ground truth learns the new rate from a same-state
``state_change`` record, matching the ``_record_billing_change`` +
``_notify_state_change(resource, old_state, old_state, timestamp)`` pattern the
other in-place update handlers use. These tests pin the delta value, that
deltas integrate to the hourly checkpoints, and that the S3 demand-variation
cache does not count the same change twice.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

import pytest

from curgen.director import FluxDirector
from curgen.observers.ground_truth import GroundTruthObserver
from curgen.pricing import sum_line_items
from curgen.scenario import ScenarioConfig

_ACCOUNT = "123456789012"
_REGION = "us-east-1"
_START = "2024-01-01T00:00:00"


def _run(
    events: list[dict[str, Any]],
    *,
    duration_hours: int = 4,
    demand: dict[str, Any] | None = None,
) -> tuple[FluxDirector, list[dict[str, Any]]]:
    output = Path(tempfile.mkdtemp())
    scenario = ScenarioConfig.model_validate(
        {
            "seed": 42,
            "company": "Test Corp",
            "simulation": {
                "start_date": _START,
                "duration_hours": duration_hours,
                "accounts": [{"id": _ACCOUNT, "name": "test", "regions": [_REGION]}],
            },
            "demand": demand if demand is not None else {"enabled": False},
            "scripted_events": events,
        }
    )
    director = FluxDirector(scenario=scenario, output_dir=output)
    director.add_observer(
        GroundTruthObserver(
            output_dir=output,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
        )
    )
    director.run()
    records: list[dict[str, Any]] = []
    for path in sorted((output / "ground_truth").glob("*.jsonl")):
        records.extend(json.loads(line) for line in path.read_text().splitlines() if line.strip())
    return director, records


def _s3_hourly_cost(director: FluxDirector, storage_gb: float) -> float:
    return sum_line_items(
        director.pricing_loader.price_s3(
            storage_class="STANDARD", storage_gb=storage_gb, region=_REGION
        )
    )


def _checkpoint(records: list[dict[str, Any]], hour: int) -> dict[str, Any]:
    matches = [
        record
        for record in records
        if record["event_type"] == "hourly_checkpoint" and record["hour"] == hour
    ]
    assert len(matches) == 1
    return matches[0]


def test_update_writes_one_state_change_with_the_exact_delta() -> None:
    """The hour-2 update emits one non-zero S3 delta equal to the new hourly rate."""
    director, records = _run(
        [
            {"hour": 0, "action": "create_s3_buckets", "bucket_name": "updating-bucket"},
            {
                "hour": 2,
                "action": "update_s3_bucket_storage",
                "selector": "resource_type=s3",
                "storage_gb": 5000,
            },
        ]
    )
    expected = _s3_hourly_cost(director, 5000.0)
    s3_changes = [
        record
        for record in records
        if record["event_type"] == "state_change" and record["resource_type"] == "s3"
    ]
    nonzero = [record for record in s3_changes if record["cost_delta"] != 0.0]
    assert len(nonzero) == 1
    update = nonzero[0]
    assert update["timestamp"].startswith("2024-01-01T02:00:00")
    assert update["previous_state"] == update["new_state"] == "active"
    assert update["cost_delta"] == pytest.approx(expected, rel=0, abs=1e-9)
    assert update["cost_delta"] > 0


def test_update_deltas_add_up_to_hourly_checkpoints() -> None:
    """The emitted delta reconciles the checkpoint series exactly."""
    director, records = _run(
        [
            {"hour": 0, "action": "create_s3_buckets", "bucket_name": "reconciling-bucket"},
            {
                "hour": 2,
                "action": "update_s3_bucket_storage",
                "selector": "resource_type=s3",
                "storage_gb": 5000,
            },
        ]
    )
    expected = _s3_hourly_cost(director, 5000.0)
    checkpoint = _checkpoint(records, 3)
    assert float(checkpoint["total_expected_cost"]) == pytest.approx(expected, rel=0, abs=1e-9)

    cutoff = checkpoint["timestamp"]
    deltas = [
        record
        for record in records
        if record["event_type"] == "state_change" and record["timestamp"] <= cutoff
    ]
    assert sum(float(record["cost_delta"]) for record in deltas) == pytest.approx(
        float(checkpoint["total_expected_cost"]), rel=0, abs=1e-6
    )


def test_update_delta_is_incremental_from_existing_storage() -> None:
    """An update from 1000 GB to 5000 GB records only the 4000 GB difference."""
    director, records = _run(
        [
            {
                "hour": 0,
                "action": "create_s3_buckets",
                "bucket_name": "growing-bucket",
                "storage_gb": 1000,
            },
            {
                "hour": 2,
                "action": "update_s3_bucket_storage",
                "selector": "resource_type=s3",
                "storage_gb": 5000,
            },
        ]
    )
    old_cost = _s3_hourly_cost(director, 1000.0)
    new_cost = _s3_hourly_cost(director, 5000.0)
    update_changes = [
        record
        for record in records
        if record["event_type"] == "state_change"
        and record["resource_type"] == "s3"
        and record["timestamp"].startswith("2024-01-01T02:00:00")
    ]
    assert len(update_changes) == 1
    assert float(update_changes[0]["cost_delta"]) == pytest.approx(
        new_cost - old_cost, rel=0, abs=1e-9
    )
    assert float(_checkpoint(records, 3)["total_expected_cost"]) == pytest.approx(
        new_cost, rel=0, abs=1e-9
    )


def test_update_does_not_double_count_s3_demand_variation() -> None:
    """With demand enabled, the scripted update rebases storage and reconciles once."""
    director, records = _run(
        [
            {
                "hour": 0,
                "action": "create_s3_buckets",
                "bucket_name": "demand-bucket",
                "storage_gb": 1000,
            },
            {
                "hour": 2,
                "action": "update_s3_bucket_storage",
                "selector": "resource_type=s3",
                "storage_gb": 5000,
            },
        ],
        duration_hours=5,
    )
    expected = _s3_hourly_cost(director, 5000.0)
    checkpoint = _checkpoint(records, 3)
    assert float(checkpoint["total_expected_cost"]) == pytest.approx(expected, rel=0, abs=1e-9)
    assert float(checkpoint["demand_variation_cost"]) == pytest.approx(0.0, abs=1e-9)

    cutoff = checkpoint["timestamp"]
    deltas = [
        record
        for record in records
        if record["event_type"] == "state_change" and record["timestamp"] <= cutoff
    ]
    assert sum(float(record["cost_delta"]) for record in deltas) == pytest.approx(
        float(checkpoint["total_expected_cost"]), rel=0, abs=1e-6
    )
