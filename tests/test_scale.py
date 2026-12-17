"""Scale tests for CURGen performance validation.

This module contains performance tests that validate CURGen can handle
large-scale simulations within acceptable time and memory bounds.

Tests are marked with @pytest.mark.slow and should be excluded from
regular CI runs. Run with: uv run pytest tests/test_scale.py -v -m slow
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from curgen.parallel import JOBS_ENV_VAR, MAX_DEFAULT_JOBS
from curgen.scenario import load_scenario

# Path to scale test scenarios
SCALE_SCENARIOS = Path(__file__).parent.parent / "scenarios" / "scale"

#: Peak memory ceiling for the 10K scenario, rendered with :data:`MAX_DEFAULT_JOBS`
#: worker threads. A serial render peaks near 1.4 GiB; each worker holds about one
#: rendered chunk on top of that (see :mod:`curgen.parallel`), which puts the
#: default near 2.2 GiB.
MEMORY_CEILING_BYTES = int(2.5 * 2**30)

#: Wall-clock budget for the 10K scenario.
TIME_BUDGET_SECONDS = 300

# Runs one scale simulation with the CUR 2.0 and ground truth observers and
# prints its wall time and peak RSS. A fresh process is what makes the memory
# figure mean anything: it holds only this run, and RSS also counts Arrow and
# Polars buffers, which tracemalloc cannot see.
_CHILD_RUN = """
import json
import resource
import sys
import time
from pathlib import Path

from curgen.director import FluxDirector
from curgen.observers import GroundTruthObserver
from curgen.observers.cur2 import CUR2Observer
from curgen.scenario import load_scenario


def peak_rss_bytes() -> int:
    if sys.platform == "darwin":
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    # Linux carries ru_maxrss across fork+exec, so a child of a long pytest
    # run would report the parent's high-water mark. VmHWM resets at exec.
    with open("/proc/self/status", encoding="ascii") as status:
        for line in status:
            if line.startswith("VmHWM:"):
                return int(line.split()[1]) * 1024
    raise RuntimeError("VmHWM missing from /proc/self/status")


scenario = load_scenario(sys.argv[1])
output_dir = Path(sys.argv[2])
start = time.perf_counter()
director = FluxDirector(scenario=scenario, output_dir=output_dir)
director.add_observer(
    CUR2Observer(
        output_dir=output_dir,
        world_state=director.world,
        pricing_loader=director.pricing_loader,
        interval_ledger=director.interval_ledger,
        scenario=scenario,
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
elapsed = time.perf_counter() - start
print("RESULT " + json.dumps({
    "elapsed": elapsed,
    "peak_bytes": peak_rss_bytes(),
    "current_hour": director.current_hour,
    "total_hours": director.total_hours,
    "events": director.total_events_executed,
    "resources": len(director.world.get_all_resources()),
}))
"""


@pytest.fixture(scope="module")
def ten_k_run(tmp_path_factory: pytest.TempPathFactory) -> tuple[dict[str, float], Path]:
    """Run the 10K scenario once in a child process; return its metrics and output dir.

    Both performance tests read this one run. They used to simulate 10K
    resources twice, once under tracemalloc, which roughly triples run time.
    """
    scenario_path = SCALE_SCENARIOS / "10k_resources.yaml"
    if not scenario_path.exists():
        pytest.skip(f"Scale scenario not found: {scenario_path}")
    if sys.platform not in ("linux", "darwin"):
        pytest.skip("peak RSS is read from /proc or getrusage")

    output_dir = tmp_path_factory.mktemp("scale_10k")
    completed = subprocess.run(
        [sys.executable, "-c", _CHILD_RUN, str(scenario_path), str(output_dir)],
        # The most workers a default run picks, whatever this machine's CPU
        # count, so the memory figure is the same everywhere.
        env={**os.environ, JOBS_ENV_VAR: str(MAX_DEFAULT_JOBS)},
        capture_output=True,
        text=True,
        timeout=TIME_BUDGET_SECONDS * 2,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr[-4000:]
    line = next(x for x in completed.stdout.splitlines() if x.startswith("RESULT "))
    metrics: dict[str, float] = json.loads(line.removeprefix("RESULT "))
    print("\n10K Scale Test Results:")
    print(f"  Elapsed time: {metrics['elapsed']:.1f} seconds")
    print(f"  Peak RSS: {metrics['peak_bytes'] / 2**20:.0f} MB")
    print(f"  Hours simulated: {metrics['total_hours']}")
    print(f"  Events executed: {metrics['events']}")
    print(f"  Resources created: {metrics['resources']}")
    return metrics, output_dir


@pytest.mark.slow
class TestScalePerformance:
    """Performance tests at scale.

    These tests validate that CURGen can handle large-scale simulations
    within acceptable time and memory bounds.

    Tests are marked with @pytest.mark.slow and should be run separately
    from regular unit tests:

        uv run pytest tests/test_scale.py -v -m slow
    """

    def test_10k_resources_completes_in_time(
        self, ten_k_run: tuple[dict[str, float], Path]
    ) -> None:
        """10K resources x 1 week should complete in under 5 minutes.

        Performance targets:
        - Completion time: < 300 seconds (5 minutes)
        - Resources: 10,000 (5K t3.micro, 3K m5.large, 2K r5.xlarge)
        - Duration: 168 hours (1 week)
        """
        metrics, output_dir = ten_k_run
        elapsed = metrics["elapsed"]
        assert elapsed < TIME_BUDGET_SECONDS, (
            f"Expected completion in < {TIME_BUDGET_SECONDS} seconds, got {elapsed:.1f} seconds"
        )

        # Verify simulation completed correctly
        assert metrics["current_hour"] == metrics["total_hours"] - 1
        assert (output_dir / "manifest.json").exists()

    def test_10k_memory_stays_bounded(self, ten_k_run: tuple[dict[str, float], Path]) -> None:
        """Peak RSS should stay under 2.5 GiB for the 10K resource simulation.

        Peak RSS of the process that ran the simulation, which covers native
        Arrow and Polars allocations as well as the Python heap that
        tracemalloc measured before.
        """
        metrics, _ = ten_k_run
        peak_mb = metrics["peak_bytes"] / 2**20
        assert metrics["peak_bytes"] < MEMORY_CEILING_BYTES, (
            f"Expected peak memory < {MEMORY_CEILING_BYTES / 2**20:.0f} MB, got {peak_mb:.0f} MB"
        )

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
