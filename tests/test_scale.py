"""Scale tests for CURGen performance validation.

This module contains performance tests that validate CURGen can handle
large-scale simulations within acceptable time and memory bounds.

Tests are marked with @pytest.mark.slow and should be excluded from
regular CI runs. Run with: uv run pytest tests/test_scale.py -v -m slow
"""

from __future__ import annotations

import tempfile
import time
import tracemalloc
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from curgen.director import FluxDirector
from curgen.observers import (
    GroundTruthObserver,
)
from curgen.observers.cur2 import CUR2Observer
from curgen.scenario import load_scenario

if TYPE_CHECKING:
    from curgen.scenario import ScenarioConfig


# Path to scale test scenarios
SCALE_SCENARIOS = Path(__file__).parent.parent / "scenarios" / "scale"


def run_scale_simulation(
    scenario: ScenarioConfig,
    output_dir: Path,
) -> FluxDirector:
    """Run a simulation with all observers for scale testing.

    Args:
        scenario: The scenario configuration to execute.
        output_dir: Directory for output files.

    Returns:
        The FluxDirector after simulation completion.
    """
    director = FluxDirector(
        scenario=scenario,
        output_dir=output_dir,
    )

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


@pytest.fixture
def output_dir():  # type: ignore[misc]
    """Create a temporary directory for test output.

    Yields:
        Path to the temporary output directory.
    """
    with tempfile.TemporaryDirectory() as tmpdir:
        yield Path(tmpdir)


@pytest.mark.slow
class TestScalePerformance:
    """Performance tests at scale.

    These tests validate that CURGen can handle large-scale simulations
    within acceptable time and memory bounds.

    Tests are marked with @pytest.mark.slow and should be run separately
    from regular unit tests:

        uv run pytest tests/test_scale.py -v -m slow
    """

    def test_10k_resources_completes_in_time(self, output_dir: Path) -> None:
        """10K resources x 1 week should complete in under 5 minutes.

        This test validates that CURGen can handle 10,000 resources
        over a 1-week simulation period within acceptable time bounds.

        Performance targets:
        - Completion time: < 300 seconds (5 minutes)
        - Resources: 10,000 (5K t3.micro, 3K m5.large, 2K r5.xlarge)
        - Duration: 168 hours (1 week)
        """
        scenario_path = SCALE_SCENARIOS / "10k_resources.yaml"
        if not scenario_path.exists():
            pytest.skip(f"Scale scenario not found: {scenario_path}")

        scenario = load_scenario(str(scenario_path))

        start_time = time.time()

        director = run_scale_simulation(scenario, output_dir)

        elapsed = time.time() - start_time

        # Performance assertion: should complete in under 5 minutes
        assert elapsed < 300, f"Expected completion in < 300 seconds, got {elapsed:.1f} seconds"

        # Verify simulation completed correctly
        assert director.current_hour == director.total_hours - 1
        assert (output_dir / "manifest.json").exists()

        # Log performance metrics for analysis
        print("\n10K Scale Test Results:")
        print(f"  Elapsed time: {elapsed:.1f} seconds")
        print(f"  Hours simulated: {director.total_hours}")
        print(f"  Events executed: {director.total_events_executed}")
        print(f"  Resources created: {len(director.world.get_all_resources())}")

    def test_10k_memory_stays_bounded(self, output_dir: Path) -> None:
        """Memory usage should stay under 2GB for 10K resource simulation.

        This test uses tracemalloc to monitor memory allocation during
        a 10K resource simulation and verifies peak memory stays bounded.

        Memory targets:
        - Peak memory: < 2GB (2048 MB)
        """
        scenario_path = SCALE_SCENARIOS / "10k_resources.yaml"
        if not scenario_path.exists():
            pytest.skip(f"Scale scenario not found: {scenario_path}")

        scenario = load_scenario(str(scenario_path))

        # Start memory tracking
        tracemalloc.start()

        try:
            director = run_scale_simulation(scenario, output_dir)

            # Get memory statistics
            current, peak = tracemalloc.get_traced_memory()

            # Convert to MB for readability
            current_mb = current / 1024 / 1024
            peak_mb = peak / 1024 / 1024

            # Memory assertion: peak should stay under 2GB
            assert peak_mb < 2048, f"Expected peak memory < 2048 MB, got {peak_mb:.0f} MB"

            # Log memory metrics for analysis
            print("\n10K Memory Test Results:")
            print(f"  Current memory: {current_mb:.0f} MB")
            print(f"  Peak memory: {peak_mb:.0f} MB")
            print(f"  Resources in world: {len(director.world.get_all_resources())}")

        finally:
            tracemalloc.stop()

    def test_scenario_file_validation(self) -> None:
        """Validate that all scale scenario files can be loaded and parsed.

        This test ensures the scenario YAML files are syntactically correct
        and pass Pydantic validation without running the full simulation.
        """
        scenario_files = [
            "10k_resources.yaml",
            "50k_resources.yaml",
            "100k_resources.yaml",
        ]

        for scenario_file in scenario_files:
            scenario_path = SCALE_SCENARIOS / scenario_file
            if not scenario_path.exists():
                pytest.skip(f"Scale scenario not found: {scenario_path}")

            # Load and validate the scenario
            scenario = load_scenario(str(scenario_path))

            # Verify key configuration
            assert scenario.seed == 42, f"Unexpected seed in {scenario_file}"
            assert scenario.output.cur.aggregation_enabled is True, (
                f"Expected aggregation enabled in {scenario_file}"
            )

            # Verify scripted events exist
            assert len(scenario.scripted_events) > 0, f"No scripted events in {scenario_file}"

            print(f"\nValidated {scenario_file}:")
            print(f"  Duration: {scenario.simulation.duration_hours} hours")
            print(f"  Events: {len(scenario.scripted_events)}")
            print(f"  Accounts: {len(scenario.simulation.accounts)}")


@pytest.mark.slow
class TestScaleScenarioDetails:
    """Detailed tests for scale scenario configuration."""

    def test_10k_scenario_has_correct_resource_counts(self) -> None:
        """Verify 10K scenario launches the expected number of resources."""
        scenario_path = SCALE_SCENARIOS / "10k_resources.yaml"
        if not scenario_path.exists():
            pytest.skip(f"Scale scenario not found: {scenario_path}")

        scenario = load_scenario(str(scenario_path))

        # Count resources from launch events
        total_resources = 0
        for event in scenario.scripted_events:
            if event.action == "launch_instances" and event.count:
                total_resources += event.count

        assert total_resources == 10000, (
            f"Expected 10000 resources to be launched, got {total_resources}"
        )

    def test_50k_scenario_has_correct_resource_counts(self) -> None:
        """Verify 50K scenario launches the expected number of resources."""
        scenario_path = SCALE_SCENARIOS / "50k_resources.yaml"
        if not scenario_path.exists():
            pytest.skip(f"Scale scenario not found: {scenario_path}")

        scenario = load_scenario(str(scenario_path))

        # Count resources from launch events
        total_resources = 0
        for event in scenario.scripted_events:
            if event.action == "launch_instances" and event.count:
                total_resources += event.count

        assert total_resources == 50000, (
            f"Expected 50000 resources to be launched, got {total_resources}"
        )

    def test_100k_scenario_has_correct_resource_counts(self) -> None:
        """Verify 100K scenario launches the expected number of resources."""
        scenario_path = SCALE_SCENARIOS / "100k_resources.yaml"
        if not scenario_path.exists():
            pytest.skip(f"Scale scenario not found: {scenario_path}")

        scenario = load_scenario(str(scenario_path))

        # Count resources from launch events
        total_resources = 0
        for event in scenario.scripted_events:
            if event.action == "launch_instances" and event.count:
                total_resources += event.count

        assert total_resources == 100000, (
            f"Expected 100000 resources to be launched, got {total_resources}"
        )

    def test_50k_scenario_uses_every_declared_account(self) -> None:
        """Verify the 50K scenario creates resources in all of its accounts."""
        self._assert_all_accounts_receive_resources("50k_resources.yaml", expected_accounts=2)

    def test_100k_scenario_uses_every_declared_account(self) -> None:
        """Verify the 100K scenario creates resources in all of its accounts."""
        self._assert_all_accounts_receive_resources("100k_resources.yaml", expected_accounts=3)

    def _assert_all_accounts_receive_resources(self, filename: str, expected_accounts: int) -> None:
        """Assert every declared account is actually targeted by an event.

        Declaring accounts is not the same as using them. Until placement
        honored ``account_id``, these scenarios declared several accounts while
        every resource was created in ``accounts[0]`` -- and a test that checked
        only ``len(scenario.simulation.accounts)`` passed throughout. Assert on
        where resources are actually placed instead.

        End-to-end verification that placement reaches the CUR lives in
        tests/test_multi_account.py, which runs fast enough for every CI run.
        """
        scenario_path = SCALE_SCENARIOS / filename
        if not scenario_path.exists():
            pytest.skip(f"Scale scenario not found: {scenario_path}")

        scenario = load_scenario(str(scenario_path))
        declared = {account.id for account in scenario.simulation.accounts}
        assert len(declared) >= expected_accounts, (
            f"{filename} should declare at least {expected_accounts} accounts"
        )

        targeted = {
            event.account_id for event in scenario.scripted_events if event.account_id is not None
        }
        unused = declared - targeted
        assert not unused, (
            f"{filename} declares accounts that no event targets: {sorted(unused)}. "
            f"Resources would all land in {scenario.simulation.accounts[0].id}."
        )
