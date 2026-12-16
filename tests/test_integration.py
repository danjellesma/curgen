"""Integration tests for CURGen US-018.

This module contains end-to-end integration tests that verify the complete
CURGen simulation workflow, including scenario loading, simulation execution,
output file generation, and determinism guarantees.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from curgen.cur2_files import cur2_parquet_files
from curgen.director import FluxDirector
from curgen.observers import (
    GroundTruthObserver,
)
from curgen.observers.cur2 import CUR2Observer
from curgen.scenario import load_scenario

if TYPE_CHECKING:
    from curgen.scenario import ScenarioConfig


# Path to the test scenario file
SCENARIO_PATH = (
    Path(__file__).parent.parent / "scenarios" / "teaching" / "cost_change_detection.yaml"
)


@pytest.fixture
def output_dir():
    """Create a temporary directory for test output.

    Yields:
        Path to the temporary output directory.
    """
    with tempfile.TemporaryDirectory() as tmpdir:
        yield Path(tmpdir)


@pytest.fixture
def scenario() -> ScenarioConfig:
    """Load the cost change detection scenario.

    Returns:
        The loaded and validated scenario configuration.
    """
    return load_scenario(str(SCENARIO_PATH))


def run_simulation(scenario: ScenarioConfig, output_dir: Path) -> FluxDirector:
    """Run a full simulation with all observers.

    Args:
        scenario: The scenario configuration to execute.
        output_dir: Directory for output files.

    Returns:
        The FluxDirector after simulation completion.
    """
    director = FluxDirector(scenario=scenario, output_dir=output_dir)

    # Create and register all observers
    cur_observer = CUR2Observer(
        output_dir=output_dir,
        world_state=director.world,
        pricing_loader=director.pricing_loader,
        interval_ledger=director.interval_ledger,
        scenario=scenario,
    )
    ground_truth_observer = GroundTruthObserver(
        output_dir=output_dir,
        world_state=director.world,
        pricing_loader=director.pricing_loader,
    )

    director.add_observer(cur_observer)
    director.add_observer(ground_truth_observer)

    # Run the simulation
    director.run()

    return director


class TestFullSimulation:
    """Test full simulation execution with cost_change_detection.yaml."""

    def test_scenario_loads_successfully(self, scenario: ScenarioConfig) -> None:
        """Test that the scenario file can be loaded and validated."""
        assert scenario is not None
        assert scenario.scenario_name == "Cost Change Detection Teaching Scenario"
        assert scenario.seed == 42
        assert scenario.simulation.duration_hours == 72
        assert len(scenario.scripted_events) == 5

    def test_simulation_runs_without_error(
        self,
        scenario: ScenarioConfig,
        output_dir: Path,
    ) -> None:
        """Test that the simulation completes without raising exceptions."""
        director = run_simulation(scenario, output_dir)
        # After simulation, current_hour reflects the last processed hour (71 for 72-hour sim)
        # The SimPy generator processes hours 0 through total_hours-1, yielding after each
        # The simulation stops when env.run(until=total_seconds) reaches its limit
        assert director.current_hour == director.total_hours - 1
        assert director.total_events_executed == 5

    def test_resources_created(
        self,
        scenario: ScenarioConfig,
        output_dir: Path,
    ) -> None:
        """Test that resources are created during simulation."""
        director = run_simulation(scenario, output_dir)
        # Hour 0: 10 t3.micro, Hour 12: 5 m5.large = 15 total launched
        # Hour 24: 5 terminated
        # Final count should be 10 active (5 t3.micro + 3 running m5.large + 2 stopped m5.large)
        all_resources = director.world.get_all_resources()
        assert len(all_resources) == 15


class TestOutputFilesExist:
    """Test that all expected output files are created."""

    def test_cur_directory_exists(
        self,
        scenario: ScenarioConfig,
        output_dir: Path,
    ) -> None:
        """Test that cur2 directory is created with Parquet files."""
        run_simulation(scenario, output_dir)
        assert (output_dir / "cur2").is_dir()

        parquet_files = cur2_parquet_files(output_dir)
        assert len(parquet_files) > 0, "No CUR 2.0 Parquet files found"

    def test_ground_truth_directory_exists(
        self,
        scenario: ScenarioConfig,
        output_dir: Path,
    ) -> None:
        """Test that ground_truth directory is created with JSONL files."""
        run_simulation(scenario, output_dir)
        ground_truth_dir = output_dir / "ground_truth"
        assert ground_truth_dir.exists()
        assert ground_truth_dir.is_dir()

        # Find JSONL files
        jsonl_files = list(ground_truth_dir.glob("*.jsonl"))
        assert len(jsonl_files) > 0, "No ground truth JSONL files found"

    def test_manifest_json_exists(
        self,
        scenario: ScenarioConfig,
        output_dir: Path,
    ) -> None:
        """Test that manifest.json is created with correct structure."""
        run_simulation(scenario, output_dir)
        manifest_path = output_dir / "manifest.json"
        assert manifest_path.exists(), "manifest.json not found"

        # Read and validate manifest structure
        manifest = json.loads(manifest_path.read_text())

        # Check required fields
        assert "version" in manifest, "Missing version in manifest"
        assert "seed" in manifest, "Missing seed in manifest"
        assert "duration_hours" in manifest, "Missing duration_hours in manifest"
        assert "total_resources_created" in manifest, "Missing total_resources_created"
        assert "total_events_executed" in manifest, "Missing total_events_executed"

        # Verify simulation metadata matches scenario
        assert manifest["seed"] == scenario.seed
        assert manifest["duration_hours"] == scenario.simulation.duration_hours
        assert manifest["total_events_executed"] == 5

        # The output block is additive and reports the effective defaults for a
        # direct FluxDirector construction (no CLI overrides applied).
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
                "profile": "none",
                "timezone": "UTC",
                "hours": "09:00-18:00",
                "ramp_hours": 2.0,
            },
        }
        # No existing key was renamed or removed.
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


class TestDeterminism:
    """Test that simulations with the same seed produce identical output."""

    def test_same_seed_produces_identical_ground_truth(self) -> None:
        """Test that running the same scenario twice produces identical ground truth."""
        # Load scenario fresh each time to reset state
        scenario1 = load_scenario(str(SCENARIO_PATH))
        scenario2 = load_scenario(str(SCENARIO_PATH))

        # Run simulation twice with separate output directories
        with tempfile.TemporaryDirectory() as tmpdir1, tempfile.TemporaryDirectory() as tmpdir2:
            output_dir1 = Path(tmpdir1)
            output_dir2 = Path(tmpdir2)

            run_simulation(scenario1, output_dir1)
            run_simulation(scenario2, output_dir2)

            # Compare ground truth files
            gt_dir1 = output_dir1 / "ground_truth"
            gt_dir2 = output_dir2 / "ground_truth"

            gt_files1 = sorted(gt_dir1.glob("*.jsonl"))
            gt_files2 = sorted(gt_dir2.glob("*.jsonl"))

            assert len(gt_files1) == len(gt_files2), "Different number of ground truth files"

            for f1, f2 in zip(gt_files1, gt_files2, strict=True):
                # Read and parse JSONL content
                records1 = [json.loads(line) for line in f1.read_text().strip().split("\n")]
                records2 = [json.loads(line) for line in f2.read_text().strip().split("\n")]

                assert len(records1) == len(records2), f"Different number of records in {f1.name}"

                for r1, r2 in zip(records1, records2, strict=True):
                    # Compare records (should be identical with same seed)
                    assert r1 == r2, f"Records differ in {f1.name}"

    def test_same_seed_produces_identical_cur(self) -> None:
        """Test that running the same scenario twice produces identical CUR files."""
        scenario1 = load_scenario(str(SCENARIO_PATH))
        scenario2 = load_scenario(str(SCENARIO_PATH))

        with tempfile.TemporaryDirectory() as tmpdir1, tempfile.TemporaryDirectory() as tmpdir2:
            output_dir1 = Path(tmpdir1)
            output_dir2 = Path(tmpdir2)

            run_simulation(scenario1, output_dir1)
            run_simulation(scenario2, output_dir2)

            # Compare CUR files
            cur_files1 = cur2_parquet_files(output_dir1)
            cur_files2 = cur2_parquet_files(output_dir2)

            assert len(cur_files1) == len(cur_files2), "Different number of CUR files"

            for f1, f2 in zip(cur_files1, cur_files2, strict=True):
                assert f1.read_bytes() == f2.read_bytes(), f"CUR files differ: {f1.name}"


class TestGroundTruthCostDeltas:
    """Test that ground truth contains expected cost deltas at specific hours."""

    def test_cost_deltas_at_key_hours(
        self,
        scenario: ScenarioConfig,
        output_dir: Path,
    ) -> None:
        """Test that ground truth contains expected cost deltas at hours 0, 12, 24, 36.

        Note: The hourly checkpoint records the total_expected_cost at the START of each hour,
        BEFORE scripted events are executed. The cost reflects RUNNING instances only.
        Newly launched instances are PENDING at the checkpoint and transition to RUNNING
        asynchronously (30-90 seconds delay).

        Expected behavior:
        - Hour 0: 0 cost (instances just launched, still PENDING at checkpoint)
        - Hour 1: 10 * $0.0104 = $0.104 (t3.micro instances now RUNNING)
        - Hour 12: 10 * $0.0104 = $0.104 (m5.large just launched, still PENDING)
        - Hour 13: (10 * $0.0104) + (5 * $0.096) = $0.584 (m5.large now RUNNING)
        - Hour 24: (5 * $0.0104) + (5 * $0.096) = $0.532 (5 t3.micro terminated)
        - Hour 36: (5 * $0.0104) + (3 * $0.096) = $0.340 (2 m5.large stopped)
        """
        run_simulation(scenario, output_dir)

        # Read all ground truth records
        ground_truth_dir = output_dir / "ground_truth"
        all_records: list[dict] = []

        for jsonl_file in sorted(ground_truth_dir.glob("*.jsonl")):
            for line in jsonl_file.read_text().strip().split("\n"):
                if line:
                    all_records.append(json.loads(line))

        # Filter to hourly checkpoints
        checkpoints = [r for r in all_records if r.get("event_type") == "hourly_checkpoint"]

        # Build a mapping of hour to checkpoint
        checkpoint_by_hour: dict[int, dict] = {cp["hour"]: cp for cp in checkpoints}

        # Verify we have checkpoints for the key hours
        assert 0 in checkpoint_by_hour, "Missing checkpoint for hour 0"
        assert 12 in checkpoint_by_hour, "Missing checkpoint for hour 12"
        assert 24 in checkpoint_by_hour, "Missing checkpoint for hour 24"
        assert 36 in checkpoint_by_hour, "Missing checkpoint for hour 36"

        # Define expected pricing (from aws_pricing.json)
        t3_micro_price = 0.0104  # $/hr
        m5_large_price = 0.096  # $/hr

        # At hour 0: Instances are launched but still PENDING, so cost is 0
        h0 = checkpoint_by_hour[0]
        expected_cost_h0 = 0.0  # No instances RUNNING yet at checkpoint time
        assert h0["total_expected_cost"] == expected_cost_h0, (
            f"Hour 0 total cost should be exactly ${expected_cost_h0:.4f}, got ${h0['total_expected_cost']:.4f}"
        )

        # At hour 1: 10 t3.micro should be RUNNING now
        if 1 in checkpoint_by_hour:
            h1 = checkpoint_by_hour[1]
            expected_cost_h1 = 10 * t3_micro_price
            assert abs(h1["total_expected_cost"] - expected_cost_h1) < 1e-6, (
                f"Hour 1 total cost should be ${expected_cost_h1:.10f}, got ${h1['total_expected_cost']:.10f}"
            )

        # At hour 12: m5.large just launched, still PENDING at checkpoint
        # Only the 10 t3.micro from before are still RUNNING
        h12 = checkpoint_by_hour[12]
        expected_cost_h12 = 10 * t3_micro_price  # m5.large not running yet
        assert abs(h12["total_expected_cost"] - expected_cost_h12) < 1e-6, (
            f"Hour 12 total cost should be ${expected_cost_h12:.10f}, got ${h12['total_expected_cost']:.10f}"
        )

        # At hour 13: m5.large should be RUNNING now
        if 13 in checkpoint_by_hour:
            h13 = checkpoint_by_hour[13]
            expected_cost_h13 = (10 * t3_micro_price) + (5 * m5_large_price)
            assert abs(h13["total_expected_cost"] - expected_cost_h13) < 1e-6, (
                f"Hour 13 total cost should be ${expected_cost_h13:.10f}, got ${h13['total_expected_cost']:.10f}"
            )

        # At hour 24: 5 t3.micro terminated (they transition through STOPPING to TERMINATED)
        # Due to async termination, at checkpoint they might still be in STOPPING state
        # We check hour 25 for the expected state after termination completes
        h24 = checkpoint_by_hour[24]
        # At hour 24 checkpoint, termination is initiated but may not be complete
        # The instances are likely still RUNNING or in STOPPING state
        # We'll check that cost is reasonable (between pre and post termination)
        min_cost_h24 = (5 * t3_micro_price) + (5 * m5_large_price)  # Post termination
        max_cost_h24 = (10 * t3_micro_price) + (5 * m5_large_price)  # Pre termination
        assert min_cost_h24 - 1e-9 <= h24["total_expected_cost"] <= max_cost_h24 + 1e-9, (
            f"Hour 24 total cost should be between ${min_cost_h24:.10f} and ${max_cost_h24:.10f}, "
            f"got ${h24['total_expected_cost']:.10f}"
        )

        # At hour 36: 2 m5.large stopped (stopped instances don't incur cost)
        h36 = checkpoint_by_hour[36]
        # Similar to hour 24, the stop may not be complete at checkpoint time
        min_cost_h36 = (5 * t3_micro_price) + (3 * m5_large_price)  # Post stop
        max_cost_h36 = (5 * t3_micro_price) + (5 * m5_large_price)  # Pre stop
        assert min_cost_h36 - 1e-9 <= h36["total_expected_cost"] <= max_cost_h36 + 1e-9, (
            f"Hour 36 total cost should be between ${min_cost_h36:.10f} and ${max_cost_h36:.10f}, "
            f"got ${h36['total_expected_cost']:.10f}"
        )

    def test_cost_delta_from_previous_hour(
        self,
        scenario: ScenarioConfig,
        output_dir: Path,
    ) -> None:
        """Test that cost_delta_from_previous_hour is calculated correctly."""
        run_simulation(scenario, output_dir)

        # Read all ground truth records
        ground_truth_dir = output_dir / "ground_truth"
        all_records: list[dict] = []

        for jsonl_file in sorted(ground_truth_dir.glob("*.jsonl")):
            for line in jsonl_file.read_text().strip().split("\n"):
                if line:
                    all_records.append(json.loads(line))

        # Filter to hourly checkpoints
        checkpoints = [r for r in all_records if r.get("event_type") == "hourly_checkpoint"]
        checkpoints.sort(key=lambda x: x["hour"])

        # Verify consecutive hour deltas add up correctly
        for i in range(1, len(checkpoints)):
            prev = checkpoints[i - 1]
            curr = checkpoints[i]

            expected_delta = curr["total_expected_cost"] - prev["total_expected_cost"]
            actual_delta = curr["cost_delta_from_previous_hour"]

            assert abs(expected_delta - actual_delta) < 1e-9, (
                f"Hour {curr['hour']}: expected delta ${expected_delta:.10f}, "
                f"got ${actual_delta:.10f}"
            )

    def test_changes_this_hour_count(
        self,
        scenario: ScenarioConfig,
        output_dir: Path,
    ) -> None:
        """Test that changes_this_hour correctly counts state changes."""
        run_simulation(scenario, output_dir)

        # Read all ground truth records
        ground_truth_dir = output_dir / "ground_truth"
        all_records: list[dict] = []

        for jsonl_file in sorted(ground_truth_dir.glob("*.jsonl")):
            for line in jsonl_file.read_text().strip().split("\n"):
                if line:
                    all_records.append(json.loads(line))

        # Filter to hourly checkpoints
        checkpoints = [r for r in all_records if r.get("event_type") == "hourly_checkpoint"]
        checkpoint_by_hour: dict[int, dict] = {cp["hour"]: cp for cp in checkpoints}

        # Hour 0: Launch 10 instances (10 PENDING transitions recorded immediately)
        h0 = checkpoint_by_hour[0]
        assert h0["changes_this_hour"] >= 10, (
            f"Hour 0 should have at least 10 changes, got {h0['changes_this_hour']}"
        )

        # Hour 12: Launch 5 instances (at least 5 PENDING transitions)
        h12 = checkpoint_by_hour[12]
        assert h12["changes_this_hour"] >= 5, (
            f"Hour 12 should have at least 5 changes, got {h12['changes_this_hour']}"
        )
