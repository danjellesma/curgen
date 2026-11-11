"""Tests for anomaly model validation and ground truth metadata output.

This module tests:
- AnomalyDefinition model validation
- ExpectedDetection model validation
- Severity validation
- GroundTruthObserver anomaly metadata writing
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

from curgen.scenario import (
    AnomalyDefinition,
    ExpectedDetection,
    PatternAction,
    SchedulePattern,
)

# ===========================================================================
# AnomalyDefinition model validation
# ===========================================================================


class TestAnomalyDefinitionModel:
    """Tests for AnomalyDefinition Pydantic model."""

    def test_valid_anomaly_minimal(self) -> None:
        """Minimal valid anomaly definition."""
        anomaly = AnomalyDefinition(
            name="test-anomaly",
            day=1,
            description="Test anomaly",
            severity="low",
            events=[PatternAction(action="launch_instances", count=1)],
        )
        assert anomaly.name == "test-anomaly"
        assert anomaly.day == 1
        assert anomaly.hour == 0  # default
        assert anomaly.severity == "low"
        assert len(anomaly.events) == 1

    def test_valid_anomaly_full(self) -> None:
        """Fully specified anomaly definition."""
        anomaly = AnomalyDefinition(
            name="runaway-scaling",
            day=3,
            hour=14,
            description="Auto-scaling launched excess instances",
            severity="critical",
            events=[
                PatternAction(
                    action="launch_instances",
                    count=50,
                    instance_type="c5.4xlarge",
                    tags={"team": "platform"},
                ),
            ],
            expected_detection=ExpectedDetection(
                cost_delta_per_hour=34.0,
                explanation="50 c5.4xlarge instances launched unexpectedly",
                affected_service="ec2",
                affected_team="platform",
            ),
        )
        assert anomaly.day == 3
        assert anomaly.hour == 14
        assert anomaly.severity == "critical"
        assert anomaly.expected_detection is not None
        assert anomaly.expected_detection.cost_delta_per_hour == 34.0
        assert anomaly.expected_detection.affected_service == "ec2"

    def test_invalid_severity_rejected(self) -> None:
        """Invalid severity values should be rejected."""
        with pytest.raises(ValidationError, match="severity must be one of"):
            AnomalyDefinition(
                name="bad-severity",
                day=0,
                description="Bad severity",
                severity="extreme",
                events=[PatternAction(action="launch_instances", count=1)],
            )

    def test_all_valid_severities(self) -> None:
        """All four severity levels should be accepted."""
        for sev in ("low", "medium", "high", "critical"):
            anomaly = AnomalyDefinition(
                name=f"sev-{sev}",
                day=0,
                description=f"Severity {sev}",
                severity=sev,
                events=[PatternAction(action="launch_instances", count=1)],
            )
            assert anomaly.severity == sev

    def test_negative_day_rejected(self) -> None:
        """Negative day values should be rejected."""
        with pytest.raises(ValidationError):
            AnomalyDefinition(
                name="negative-day",
                day=-1,
                description="Invalid day",
                severity="low",
                events=[PatternAction(action="launch_instances", count=1)],
            )

    def test_hour_out_of_range_rejected(self) -> None:
        """Hour values outside 0-23 should be rejected."""
        with pytest.raises(ValidationError):
            AnomalyDefinition(
                name="bad-hour",
                day=0,
                hour=24,
                description="Invalid hour",
                severity="low",
                events=[PatternAction(action="launch_instances", count=1)],
            )

    def test_extra_fields_rejected(self) -> None:
        """AnomalyDefinition should reject extra fields (extra='forbid')."""
        with pytest.raises(ValidationError):
            AnomalyDefinition(
                name="extra-field",
                day=0,
                description="Has extra",
                severity="low",
                events=[PatternAction(action="launch_instances", count=1)],
                unknown_field="bad",
            )


# ===========================================================================
# ExpectedDetection model validation
# ===========================================================================


class TestExpectedDetectionModel:
    """Tests for ExpectedDetection Pydantic model."""

    def test_valid_expected_detection_minimal(self) -> None:
        """Minimal valid expected detection."""
        ed = ExpectedDetection(
            cost_delta_per_hour=10.5,
            explanation="Cost increased due to new instances",
        )
        assert ed.cost_delta_per_hour == 10.5
        assert ed.affected_service is None
        assert ed.affected_team is None

    def test_valid_expected_detection_full(self) -> None:
        """Fully specified expected detection."""
        ed = ExpectedDetection(
            cost_delta_per_hour=-5.0,
            explanation="Instances were terminated",
            affected_service="ec2",
            affected_team="engineering",
        )
        assert ed.cost_delta_per_hour == -5.0
        assert ed.affected_service == "ec2"
        assert ed.affected_team == "engineering"

    def test_negative_cost_delta_allowed(self) -> None:
        """Negative cost deltas (cost reductions) should be allowed."""
        ed = ExpectedDetection(
            cost_delta_per_hour=-100.0,
            explanation="Cost decrease",
        )
        assert ed.cost_delta_per_hour == -100.0

    def test_zero_cost_delta_allowed(self) -> None:
        """Zero cost delta should be allowed."""
        ed = ExpectedDetection(
            cost_delta_per_hour=0.0,
            explanation="No cost change",
        )
        assert ed.cost_delta_per_hour == 0.0

    def test_extra_fields_rejected(self) -> None:
        """ExpectedDetection should reject extra fields."""
        with pytest.raises(ValidationError):
            ExpectedDetection(
                cost_delta_per_hour=10.0,
                explanation="Test",
                unknown="bad",
            )


# ===========================================================================
# PatternAction model validation
# ===========================================================================


class TestPatternActionModel:
    """Tests for PatternAction Pydantic model."""

    def test_minimal_action(self) -> None:
        """Minimal valid pattern action."""
        action = PatternAction(action="launch_instances")
        assert action.action == "launch_instances"
        assert action.count is None

    def test_action_with_extra_fields(self) -> None:
        """PatternAction should allow extra fields for service-specific params."""
        action = PatternAction(
            action="create_rds_instances",
            count=1,
            db_instance_class="db.r5.xlarge",
            engine="postgres",
        )
        assert action.action == "create_rds_instances"
        # Extra fields should be in model_extra
        assert action.model_extra is not None
        assert "db_instance_class" in action.model_extra
        assert "engine" in action.model_extra


# ===========================================================================
# SchedulePattern model validation
# ===========================================================================


class TestSchedulePatternModel:
    """Tests for SchedulePattern Pydantic model."""

    def test_valid_schedule_pattern(self) -> None:
        """Valid schedule pattern with start and end actions."""
        pattern = SchedulePattern(
            name="business-hours",
            schedule="weekdays 08:00-20:00",
            actions_on_start=[PatternAction(action="launch_instances", count=5)],
            actions_on_end=[PatternAction(action="terminate_instances", count=5)],
        )
        assert pattern.name == "business-hours"
        assert len(pattern.actions_on_start) == 1
        assert len(pattern.actions_on_end) == 1

    def test_pattern_empty_actions_default(self) -> None:
        """Pattern with no actions should use empty lists."""
        pattern = SchedulePattern(
            name="empty-pattern",
            schedule="daily 10:00",
        )
        assert pattern.actions_on_start == []
        assert pattern.actions_on_end == []

    def test_pattern_rejects_extra_fields(self) -> None:
        """SchedulePattern should reject extra fields."""
        with pytest.raises(ValidationError):
            SchedulePattern(
                name="bad",
                schedule="daily 10:00",
                unknown_field="bad",
            )


# ===========================================================================
# GroundTruthObserver anomaly metadata output
# ===========================================================================


class TestGroundTruthAnomalyMetadata:
    """Tests for GroundTruthObserver writing anomalies.json."""

    def test_write_anomaly_metadata(self, tmp_path: Path) -> None:
        """GroundTruthObserver should write anomalies.json with correct structure."""
        from curgen.observers.ground_truth import GroundTruthObserver

        # Create a mock world state and pricing loader
        mock_world = MagicMock()
        mock_pricing = MagicMock()

        observer = GroundTruthObserver(
            output_dir=tmp_path,
            world_state=mock_world,
            pricing_loader=mock_pricing,
        )

        anomalies = [
            AnomalyDefinition(
                name="test-anomaly-1",
                day=1,
                hour=12,
                description="First test anomaly",
                severity="high",
                events=[PatternAction(action="launch_instances", count=10)],
                expected_detection=ExpectedDetection(
                    cost_delta_per_hour=9.6,
                    explanation="10 m5.large instances launched",
                    affected_service="ec2",
                    affected_team="platform",
                ),
            ),
            AnomalyDefinition(
                name="test-anomaly-2",
                day=3,
                hour=0,
                description="Second test anomaly",
                severity="low",
                events=[PatternAction(action="launch_instances", count=1)],
            ),
        ]

        observer.write_anomaly_metadata(anomalies)

        anomalies_path = tmp_path / "ground_truth" / "anomalies.json"
        assert anomalies_path.exists()

        metadata = json.loads(anomalies_path.read_text())
        assert len(metadata) == 2

        # Check first anomaly
        assert metadata[0]["name"] == "test-anomaly-1"
        assert metadata[0]["day"] == 1
        assert metadata[0]["hour"] == 12
        assert metadata[0]["sim_hour"] == 36
        assert metadata[0]["severity"] == "high"
        assert "expected_detection" in metadata[0]
        assert metadata[0]["expected_detection"]["cost_delta_per_hour"] == 9.6
        assert metadata[0]["expected_detection"]["affected_service"] == "ec2"

        # Check second anomaly (no expected_detection)
        assert metadata[1]["name"] == "test-anomaly-2"
        assert metadata[1]["sim_hour"] == 72
        assert "expected_detection" not in metadata[1]

    def test_finalize_writes_anomalies_if_set(self, tmp_path: Path) -> None:
        """Finalize should write anomalies.json if anomaly definitions were set."""
        from curgen.observers.ground_truth import GroundTruthObserver

        mock_world = MagicMock()
        mock_pricing = MagicMock()

        observer = GroundTruthObserver(
            output_dir=tmp_path,
            world_state=mock_world,
            pricing_loader=mock_pricing,
        )

        anomalies = [
            AnomalyDefinition(
                name="finalize-test",
                day=0,
                hour=6,
                description="Written during finalize",
                severity="medium",
                events=[PatternAction(action="launch_instances", count=5)],
            ),
        ]

        observer.set_anomaly_definitions(anomalies)
        observer.finalize()

        anomalies_path = tmp_path / "ground_truth" / "anomalies.json"
        assert anomalies_path.exists()

        metadata = json.loads(anomalies_path.read_text())
        assert len(metadata) == 1
        assert metadata[0]["name"] == "finalize-test"

    def test_finalize_without_anomalies_no_file(self, tmp_path: Path) -> None:
        """Finalize without anomalies should not create anomalies.json."""
        from curgen.observers.ground_truth import GroundTruthObserver

        mock_world = MagicMock()
        mock_pricing = MagicMock()

        observer = GroundTruthObserver(
            output_dir=tmp_path,
            world_state=mock_world,
            pricing_loader=mock_pricing,
        )

        observer.finalize()

        anomalies_path = tmp_path / "ground_truth" / "anomalies.json"
        assert not anomalies_path.exists()

    def test_set_anomaly_definitions(self, tmp_path: Path) -> None:
        """set_anomaly_definitions should store the definitions."""
        from curgen.observers.ground_truth import GroundTruthObserver

        mock_world = MagicMock()
        mock_pricing = MagicMock()

        observer = GroundTruthObserver(
            output_dir=tmp_path,
            world_state=mock_world,
            pricing_loader=mock_pricing,
        )

        assert observer._anomaly_definitions == []

        anomalies = [
            AnomalyDefinition(
                name="stored",
                day=0,
                description="Stored anomaly",
                severity="low",
                events=[PatternAction(action="launch_instances", count=1)],
            ),
        ]
        observer.set_anomaly_definitions(anomalies)
        assert len(observer._anomaly_definitions) == 1
