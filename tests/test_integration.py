"""One real run of ``cost_change_detection.yaml``, checked against the scenario's arithmetic.

The scenario launches 10 t3.micro at hour 0 and 5 m5.large at hour 12, then
terminates 5 t3.micro at hour 24, stops 2 m5.large at hour 36 and tags
everything at hour 48. Each hour's answer is therefore known by hand.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest

if TYPE_CHECKING:
    from tests.conftest import CUR2Run

T3_MICRO = 0.0104
M5_LARGE = 0.096


@pytest.fixture(scope="module")
def checkpoints(cur2_run: CUR2Run) -> list[dict[str, Any]]:
    """The run's hourly checkpoints, in hour order."""
    rows: list[dict[str, Any]] = [
        r for r in cur2_run.ground_truth_records if r["event_type"] == "hourly_checkpoint"
    ]
    assert [row["hour"] for row in rows] == list(range(72))
    return rows


def _expected_rate(hour: int) -> float:
    """The hourly rate at ``hour``; a launch is pending at its own tick and bills from the next."""
    micros = 0 if hour < 1 else 10 if hour < 24 else 5
    larges = 0 if hour < 13 else 5 if hour < 36 else 3
    return micros * T3_MICRO + larges * M5_LARGE


def test_every_checkpoint_reports_the_known_cost(checkpoints: list[dict[str, Any]]) -> None:
    """Launch, terminate and stop each move the total by the scenario's stated amount."""
    assert [row["total_expected_cost"] for row in checkpoints] == pytest.approx(
        [_expected_rate(hour) for hour in range(72)], abs=1e-9
    )


def test_checkpoint_deltas_are_the_hour_on_hour_change(checkpoints: list[dict[str, Any]]) -> None:
    assert [row["cost_delta_from_previous_hour"] for row in checkpoints] == pytest.approx(
        [_expected_rate(h) - (_expected_rate(h - 1) if h else 0.0) for h in range(72)], abs=1e-9
    )


def test_changes_are_counted_in_the_hour_they_land(checkpoints: list[dict[str, Any]]) -> None:
    """A launch, stop or terminate counts once when requested and once when it completes."""
    changes = {row["hour"]: row["changes_this_hour"] for row in checkpoints}
    assert {hour: count for hour, count in changes.items() if count} == {
        0: 10,
        1: 10,
        12: 5,
        13: 5,
        24: 5,
        25: 5,
        36: 2,
        37: 2,
        48: 10,
    }


def test_manifest_contents(cur2_run: CUR2Run) -> None:
    """The keys tools read, including the effective defaults of a run without CLI overrides."""
    manifest = json.loads((cur2_run.output_dir / "manifest.json").read_text())
    assert set(manifest) == {
        "scenario_path",
        "seed",
        "version",
        "start_time",
        "end_time",
        "duration_hours",
        "total_resources_created",
        "total_events_executed",
        "output",
        "demand",
        "expected_cost_changes",
        "diagnostics",
    }
    assert manifest["seed"] == 42
    assert manifest["duration_hours"] == 72
    assert manifest["total_resources_created"] == 15
    assert manifest["total_events_executed"] == 5
    assert manifest["output"] == {
        "ground_truth_enabled": True,
        "cur": {
            "aggregation_enabled": False,
            "hourly_window_days": 7,
            "compression": "zstd",
        },
        "focus_enabled": False,
        "focus_versions": [],
        "focus_granularity": None,
        "split_cost_allocation": False,
        "focus_files": [],
    }
    assert manifest["demand"] == {
        "enabled": True,
        "cadence": {
            "profile": "business",
            "timezone": "America/New_York",
            "hours": "09:00-18:00",
            "ramp_hours": 2.0,
        },
    }
