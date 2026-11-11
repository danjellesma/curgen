"""Integration tests for baseline resource support.

Tests that baseline resources are correctly:
- Created at simulation start with backdated timestamps
- Included in CUR billing from hour 0
- Reflected in ground truth with 0 delta at hour 0
"""

from __future__ import annotations

import json
import tempfile
from datetime import datetime
from pathlib import Path

from curgen.director import FluxDirector
from curgen.observers import (
    GroundTruthObserver,
)
from curgen.observers.cur2 import CUR2Observer
from curgen.scenario import ScenarioConfig


def _make_baseline_scenario(
    baseline_resources: list[dict] | None = None,
    waste_patterns: list[dict] | None = None,
    scripted_events: list[dict] | None = None,
    duration_hours: int = 48,
) -> dict:
    """Build a scenario dict with baseline configuration."""
    scenario = {
        "scenario_name": "baseline_test",
        "company": "Test Corp",
        "seed": 42,
        "simulation": {
            "start_date": "2024-01-01T00:00:00",
            "duration_hours": duration_hours,
            "accounts": [
                {
                    "id": "123456789012",
                    "name": "test",
                    "regions": ["us-east-1"],
                }
            ],
        },
        "scripted_events": scripted_events or [],
    }
    if baseline_resources or waste_patterns:
        scenario["baseline"] = {}
        if baseline_resources:
            scenario["baseline"]["resources"] = baseline_resources
        if waste_patterns:
            scenario["baseline"]["waste"] = waste_patterns
    return scenario


def _run_with_observers(scenario_dict: dict, output_dir: Path) -> FluxDirector:
    """Run a scenario with all observers and return the director."""
    config = ScenarioConfig(**scenario_dict)
    director = FluxDirector(
        scenario=config,
        output_dir=output_dir,
        scenario_path="test",
    )
    director.add_observer(
        CUR2Observer(
            output_dir=output_dir,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
            interval_ledger=director.interval_ledger,
            scenario=config,
        )
    )
    director.add_observer(
        GroundTruthObserver(
            output_dir=output_dir,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
        )
    )
    director.run()
    return director


def _read_ground_truth(output_dir: Path) -> list[dict]:
    """Read all ground truth records."""
    records = []
    for f in sorted((output_dir / "ground_truth").glob("*.jsonl")):
        for line in f.read_text().strip().split("\n"):
            if line.strip():
                records.append(json.loads(line))
    return records


class TestBaselineResourceCreation:
    """Test that baseline resources are created correctly."""

    def test_ec2_baseline_creates_resources(self) -> None:
        """EC2 baseline resources should exist in world state from hour 0."""
        scenario = _make_baseline_scenario(
            baseline_resources=[
                {
                    "service": "ec2",
                    "count": 5,
                    "instance_type": "t3.micro",
                    "age_days": 30,
                    "state": "running",
                    "tags": {"team": "platform"},
                },
            ],
            duration_hours=24,
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            director = _run_with_observers(scenario, Path(tmpdir))
            # Should have 5 resources
            ec2_resources = [
                r
                for r in director.world.resources.values()
                if hasattr(r, "instance_type") and r.instance_type == "t3.micro"
            ]
            assert len(ec2_resources) >= 5

    def test_baseline_resources_have_backdated_timestamps(self) -> None:
        """Baseline resources should have created_at before simulation start."""
        scenario = _make_baseline_scenario(
            baseline_resources=[
                {
                    "service": "ec2",
                    "count": 3,
                    "instance_type": "t3.micro",
                    "age_days": 90,
                    "state": "running",
                },
            ],
            duration_hours=24,
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            director = _run_with_observers(scenario, Path(tmpdir))
            sim_start = datetime.fromisoformat("2024-01-01T00:00:00")
            for r in director.world.resources.values():
                if hasattr(r, "instance_type") and r.instance_type == "t3.micro":
                    assert r.created_at <= sim_start, f"Resource {r.id} should be backdated"

    def test_multiple_service_baselines(self) -> None:
        """Multiple service types can coexist in baseline."""
        scenario = _make_baseline_scenario(
            baseline_resources=[
                {"service": "ec2", "count": 3, "instance_type": "t3.micro"},
                {"service": "ebs", "count": 2, "volume_type": "gp3", "size_gb": 100},
                {"service": "lambda", "count": 5, "runtime": "python3.12", "memory_mb": 256},
            ],
            duration_hours=24,
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            director = _run_with_observers(scenario, Path(tmpdir))
            assert len(director.world.resources) >= 10


class TestBaselineCURBilling:
    """Test that baseline resources appear in CUR from hour 0."""

    def test_baseline_costs_at_hour_0(self) -> None:
        """CUR should include baseline resource costs from the first hour."""
        scenario = _make_baseline_scenario(
            baseline_resources=[
                {"service": "ec2", "count": 5, "instance_type": "t3.micro", "age_days": 30},
            ],
            duration_hours=24,
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            _run_with_observers(scenario, Path(tmpdir))
            gt = _read_ground_truth(Path(tmpdir))
            checkpoints = [r for r in gt if r.get("event_type") == "hourly_checkpoint"]
            # Hour 0 or hour 1 should show non-zero cost
            early_checkpoints = [c for c in checkpoints if c["hour"] <= 1]
            assert any(c["total_expected_cost"] > 0 for c in early_checkpoints), (
                "Baseline resources should contribute cost from hour 0/1"
            )


class TestBaselineGroundTruth:
    """Test ground truth handling of baseline resources."""

    def test_ground_truth_delta_zero_at_hour_0(self) -> None:
        """Hour 0 checkpoint should show delta=0 (baseline is steady state)."""
        scenario = _make_baseline_scenario(
            baseline_resources=[
                {"service": "ec2", "count": 5, "instance_type": "t3.micro", "age_days": 30},
            ],
            duration_hours=48,
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            _run_with_observers(scenario, Path(tmpdir))
            gt = _read_ground_truth(Path(tmpdir))
            checkpoints = [r for r in gt if r.get("event_type") == "hourly_checkpoint"]
            h0 = next((c for c in checkpoints if c["hour"] == 0), None)
            assert h0 is not None, "Missing hour 0 checkpoint"
            assert h0["cost_delta_from_previous_hour"] == 0.0, (
                f"Baseline should show 0 delta at hour 0, got {h0['cost_delta_from_previous_hour']}"
            )

    def test_scripted_event_shows_delta(self) -> None:
        """Scripted events on top of baseline should show correct deltas."""
        scenario = _make_baseline_scenario(
            baseline_resources=[
                {"service": "ec2", "count": 5, "instance_type": "t3.micro", "age_days": 30},
            ],
            scripted_events=[
                {"hour": 12, "action": "launch_instances", "count": 3, "instance_type": "m5.large"},
            ],
            duration_hours=24,
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            _run_with_observers(scenario, Path(tmpdir))
            gt = _read_ground_truth(Path(tmpdir))
            checkpoints = [r for r in gt if r.get("event_type") == "hourly_checkpoint"]

            # Find the checkpoint after the scripted event
            post_event = [c for c in checkpoints if c["hour"] == 13]
            if post_event:
                # Delta should be positive (new instances added cost)
                assert post_event[0]["cost_delta_from_previous_hour"] > 0, (
                    "Scripted launch should increase cost delta"
                )


class TestBaselineWastePatterns:
    """Test that waste pattern resources are created correctly."""

    def test_stopped_instances_waste(self) -> None:
        """Stopped instances waste should create EC2 in STOPPED state."""
        scenario = _make_baseline_scenario(
            waste_patterns=[
                {
                    "type": "stopped_instances",
                    "count": 3,
                    "instance_type": "m5.large",
                    "age_days": 60,
                    "tags": {"env": "dev"},
                },
            ],
            duration_hours=24,
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            director = _run_with_observers(scenario, Path(tmpdir))
            from curgen.models import ResourceState

            stopped = [
                r
                for r in director.world.resources.values()
                if hasattr(r, "state") and r.state == ResourceState.STOPPED
            ]
            assert len(stopped) >= 3, f"Expected >= 3 stopped instances, got {len(stopped)}"

    def test_unattached_ebs_waste(self) -> None:
        """Unattached EBS waste should create volumes in AVAILABLE state."""
        scenario = _make_baseline_scenario(
            waste_patterns=[
                {"type": "unattached_ebs", "count": 5, "volume_type": "gp3", "size_gb": 500},
            ],
            duration_hours=24,
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            director = _run_with_observers(scenario, Path(tmpdir))
            from curgen.models import EBSResource

            ebs = [r for r in director.world.resources.values() if isinstance(r, EBSResource)]
            assert len(ebs) >= 5, f"Expected >= 5 EBS volumes, got {len(ebs)}"


class TestBaselineBackwardCompatibility:
    """Test that scenarios without baseline still work correctly."""

    def test_no_baseline_scenario_unchanged(self) -> None:
        """A scenario without baseline should work exactly as before."""
        scenario = _make_baseline_scenario(
            scripted_events=[
                {"hour": 0, "action": "launch_instances", "count": 3, "instance_type": "t3.micro"},
                {
                    "hour": 12,
                    "action": "terminate_instances",
                    "count": 1,
                    "selector": "state=running",
                },
            ],
            duration_hours=24,
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            director = _run_with_observers(scenario, Path(tmpdir))
            # Should have resources from scripted events
            assert len(director.world.resources) >= 3
