"""Scale scenarios: what they declare, and the memory a 10K-resource run needs.

The 10K run is marked ``slow``: ``uv run pytest tests/test_scale.py -m slow``.
FOCUS at the same scale is covered by ``tests/test_focus_scale.py``.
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

#: Peak memory ceiling for the 10K scenario, hourly throughout, rendered with
#: :data:`MAX_DEFAULT_JOBS` worker threads. It sits between two groups of peaks
#: measured on Linux x86-64 with the locked dependencies:
#:
#: - A streaming render peaks at 2.0-2.2 GiB. About 1.3 GiB of that is a serial
#:   render; the rest is chunks in flight on the workers. The peak moves by up to
#:   0.15 GiB between identical runs, because it depends on which chunks are in
#:   flight together, and by about 0.2 GiB with the size of Polars' thread pool
#:   (one thread per CPU, or ``POLARS_MAX_THREADS``).
#: - A render that holds every hourly row at once peaks at 3.25 GiB or more.
#:
#: If this fails, look for something that stopped streaming before raising it.
MEMORY_CEILING_BYTES = int(2.75 * 2**30)

#: A hung run is killed after this long. It is a safety net, not a speed target:
#: wall time depends on the machine, so no test asserts it.
TIMEOUT_SECONDS = 600

# Runs one scale simulation with the CUR 2.0 and ground truth observers and
# prints its peak RSS. A fresh process is what makes the memory
# figure mean anything: it holds only this run, and RSS also counts Arrow and
# Polars buffers, which tracemalloc cannot see.
_CHILD_RUN = """
import json
import resource
import sys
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
# As --fidelity full does. The scenario keeps only its last days hourly, too few
# rows for holding them all to stand out from a streaming run's normal peak.
scenario.output.cur.aggregation_enabled = False
output_dir = Path(sys.argv[2])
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
print("RESULT " + json.dumps({
    "peak_bytes": peak_rss_bytes(),
    "current_hour": director.current_hour,
    "total_hours": director.total_hours,
    "resources": len(director.world.get_all_resources()),
}))
"""


@pytest.fixture(scope="module")
def ten_k_run(tmp_path_factory: pytest.TempPathFactory) -> dict[str, int]:
    """Run the 10K scenario once in a child process and return its metrics."""
    if sys.platform not in ("linux", "darwin"):
        pytest.skip("peak RSS is read from /proc or getrusage")

    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            _CHILD_RUN,
            str(SCALE_SCENARIOS / "10k_resources.yaml"),
            str(tmp_path_factory.mktemp("scale_10k")),
        ],
        # The most workers a default run picks, whatever this machine's CPU
        # count, so the memory figure is the same everywhere.
        env={**os.environ, JOBS_ENV_VAR: str(MAX_DEFAULT_JOBS)},
        capture_output=True,
        text=True,
        timeout=TIMEOUT_SECONDS,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr[-4000:]
    line = next(x for x in completed.stdout.splitlines() if x.startswith("RESULT "))
    metrics: dict[str, int] = json.loads(line.removeprefix("RESULT "))
    return metrics


@pytest.mark.slow
def test_10k_run_finishes_within_the_memory_ceiling(ten_k_run: dict[str, int]) -> None:
    """Rendering must stream: holding every hourly row at once would pass the ceiling."""
    assert ten_k_run["current_hour"] == ten_k_run["total_hours"] - 1
    assert ten_k_run["resources"] == 10_000
    assert ten_k_run["peak_bytes"] < MEMORY_CEILING_BYTES, (
        f"peak RSS {ten_k_run['peak_bytes'] / 2**20:.0f} MiB, "
        f"ceiling {MEMORY_CEILING_BYTES / 2**20:.0f} MiB"
    )


@pytest.mark.parametrize(
    ("filename", "resources", "accounts"),
    [
        ("1k_resources.yaml", 1_000, 1),
        ("10k_resources.yaml", 10_000, 1),
        ("50k_resources.yaml", 50_000, 2),
        ("100k_resources.yaml", 100_000, 3),
    ],
)
def test_scale_scenario_declares_what_its_name_says(
    filename: str, resources: int, accounts: int
) -> None:
    """The launched count matches the name, and every declared account receives some.

    Events without an ``account_id`` all land in the first account, so a
    scenario can declare accounts it never uses.
    """
    scenario = load_scenario(str(SCALE_SCENARIOS / filename))
    launches = [e for e in scenario.scripted_events if e.action == "launch_instances"]
    assert sum(event.count or 0 for event in launches) == resources

    declared = [account.id for account in scenario.simulation.accounts]
    assert len(declared) == accounts
    assert {event.account_id or declared[0] for event in launches} == set(declared)
