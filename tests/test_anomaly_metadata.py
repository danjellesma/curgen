"""Anomaly definitions: what the model rejects, and the ``anomalies.json`` it becomes."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

from curgen.observers.ground_truth import GroundTruthObserver
from curgen.scenario import AnomalyDefinition, SchedulePattern


def _definition(**overrides: Any) -> dict[str, Any]:
    return {
        "name": "spike",
        "day": 1,
        "hour": 12,
        "description": "Ten instances launched",
        "severity": "high",
        "events": [{"action": "launch_instances", "count": 10}],
        **overrides,
    }


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"severity": "extreme"}, "severity must be one of"),
        ({"day": -1}, "greater than or equal to 0"),
        ({"hour": 24}, "less than or equal to 23"),
        ({"hour": -1}, "greater than or equal to 0"),
        ({"unknown": 1}, "Extra inputs are not permitted"),
        (
            {
                "expected_detection": {
                    "cost_delta_per_hour": 1,
                    "explanation": "x",
                    "service": "ec2",
                }
            },
            "Extra inputs are not permitted",
        ),
    ],
)
def test_invalid_definitions_are_rejected(overrides: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        AnomalyDefinition.model_validate(_definition(**overrides))


@pytest.mark.parametrize("severity", ["low", "medium", "high", "critical"])
def test_every_documented_severity_is_accepted(severity: str) -> None:
    AnomalyDefinition.model_validate(_definition(severity=severity))


def test_schedule_pattern_rejects_a_misspelled_key() -> None:
    """A typo in ``actions_on_end`` would otherwise leave the pattern running forever."""
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        SchedulePattern.model_validate(
            {"name": "p", "schedule": "daily 10:00", "action_on_end": []}
        )


def _observer(output_dir: Path) -> GroundTruthObserver:
    return GroundTruthObserver(
        output_dir=output_dir, world_state=MagicMock(), pricing_loader=MagicMock()
    )


def test_finalize_writes_every_definition(tmp_path: Path) -> None:
    detection = {
        "cost_delta_per_hour": -9.6,
        "explanation": "10 m5.large instances",
        "affected_service": "ec2",
        "affected_team": "platform",
    }
    observer = _observer(tmp_path)
    observer.set_anomaly_definitions(
        [
            AnomalyDefinition.model_validate(_definition(expected_detection=detection)),
            AnomalyDefinition.model_validate(_definition(name="later", day=3, hour=0)),
        ]
    )
    observer.finalize()

    entries = json.loads((tmp_path / "ground_truth" / "anomalies.json").read_text())
    for entry in entries:
        entry.pop("observed")
    common = {"description": "Ten instances launched", "severity": "high"}
    assert entries == [
        {
            "name": "spike",
            "day": 1,
            "hour": 12,
            "sim_hour": 36,
            **common,
            "expected_detection": detection,
        },
        {"name": "later", "day": 3, "hour": 0, "sim_hour": 72, **common},
    ]


def test_finalize_without_anomalies_writes_no_file(tmp_path: Path) -> None:
    _observer(tmp_path).finalize()
    assert not (tmp_path / "ground_truth" / "anomalies.json").exists()
