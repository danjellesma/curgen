"""Determinism regression tests for multiple CURGen scenarios.

Verifies that multiple teaching scenarios produce identical output
when run twice with the same seed, ensuring no unintended behavioral changes.

Unlike test_golden.py (which compares against a stored golden dataset),
these tests are self-contained: they run each scenario twice and assert
byte-for-byte identical output, catching non-determinism without requiring
large golden files to be checked into the repository.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

import pytest

from curgen.cur2_files import cur2_parquet_files
from curgen.director import FluxDirector
from curgen.observers import (
    GroundTruthObserver,
)
from curgen.observers.cur2 import CUR2Observer
from curgen.scenario import load_scenario

SCENARIOS_DIR = Path(__file__).parent.parent / "scenarios" / "teaching"
ARCHETYPES_DIR = Path(__file__).parent.parent / "scenarios" / "archetypes"

# Scenarios to test for determinism -- covers scripted, attribution, multi-service,
# stochastic event types, Reserved Instances, Savings Plans and consolidated
# billing (commitment sharing across accounts).
DETERMINISM_SCENARIOS = [
    "simple_lifecycle.yaml",
    "attribution_shift.yaml",
    "cost_change_detection.yaml",
    "full_lifecycle_test.yaml",
    "short_lived_resources.yaml",
    "stochastic_simple.yaml",
    "baseline_example.yaml",
    "multi_region.yaml",
    # Commitment rendering: RI + SP allocation is a second pass over the hourly
    # ledger, and both observers must see the director's commitment ledger.
    "reserved_instances.yaml",
    "savings_plans.yaml",
    "consolidated_commitments.yaml",
    "spot_instances.yaml",
]

# Archetype scenarios (longer, multi-feature) -- tested separately as they are
# more expensive to run.
ARCHETYPE_SCENARIOS = [
    "saas_startup.yaml",
]


def _run_scenario(scenario_path: str, output_dir: Path) -> None:
    """Run a scenario to *output_dir* with CUR and ground truth observers attached."""
    scenario = load_scenario(scenario_path)
    director = FluxDirector(
        scenario=scenario,
        output_dir=output_dir,
        scenario_path=scenario_path,
    )
    director.add_observer(
        CUR2Observer(
            output_dir=output_dir,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
            interval_ledger=director.interval_ledger,
            scenario=scenario,
            commitment_ledger=director.commitment_ledger,
        )
    )
    director.add_observer(
        GroundTruthObserver(
            output_dir=output_dir,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
            commitment_ledger=director.commitment_ledger,
        )
    )
    director.run()


# ---------------------------------------------------------------------------
# Helpers for reading each output type
# ---------------------------------------------------------------------------


def _read_all_ground_truth(output_dir: Path) -> list[dict]:
    """Read all ground truth records from *output_dir/ground_truth/*."""
    gt_dir = output_dir / "ground_truth"
    records: list[dict] = []
    for f in sorted(gt_dir.glob("*.jsonl")):
        for line in f.read_text().strip().split("\n"):
            if line.strip():
                records.append(json.loads(line))
    return records


def _read_cur_content(output_dir: Path) -> str:
    """Read all CUR 2.0 Parquet content as a comparable string."""
    contents: list[str] = []
    for f in cur2_parquet_files(output_dir):
        contents.append(f.read_bytes().hex())
    return "\n".join(contents)


def _resolve_scenario_path(scenario_name: str) -> str:
    """Resolve a scenario name to its full path, checking both directories."""
    teaching_path = SCENARIOS_DIR / scenario_name
    archetype_path = ARCHETYPES_DIR / scenario_name
    if teaching_path.exists():
        return str(teaching_path)
    if archetype_path.exists():
        return str(archetype_path)
    return str(teaching_path)  # fallback; _skip_if_missing will handle it


@pytest.mark.parametrize(
    "scenario_name",
    DETERMINISM_SCENARIOS,
    ids=lambda s: s.removesuffix(".yaml"),
)
class TestScenarioDeterminism:
    """Verify that each scenario produces identical output across two runs."""

    @staticmethod
    def _skip_if_missing(scenario_path: str) -> None:
        if not Path(scenario_path).exists():
            pytest.skip(f"Scenario not found: {scenario_path}")

    # ------------------------------------------------------------------
    # Ground truth
    # ------------------------------------------------------------------

    def test_ground_truth_deterministic(self, scenario_name: str) -> None:
        """Ground truth records must be identical across two runs."""
        scenario_path = str(SCENARIOS_DIR / scenario_name)
        self._skip_if_missing(scenario_path)

        with tempfile.TemporaryDirectory() as dir1, tempfile.TemporaryDirectory() as dir2:
            _run_scenario(scenario_path, Path(dir1))
            _run_scenario(scenario_path, Path(dir2))

            records1 = _read_all_ground_truth(Path(dir1))
            records2 = _read_all_ground_truth(Path(dir2))

            assert len(records1) == len(records2), (
                f"Ground truth record count differs: {len(records1)} vs {len(records2)}"
            )
            for i, (r1, r2) in enumerate(zip(records1, records2, strict=True)):
                assert r1 == r2, f"Ground truth record {i} differs in {scenario_name}"

    # ------------------------------------------------------------------
    # CUR
    # ------------------------------------------------------------------

    def test_cur_deterministic(self, scenario_name: str) -> None:
        """CUR output must be identical across two runs."""
        scenario_path = str(SCENARIOS_DIR / scenario_name)
        self._skip_if_missing(scenario_path)

        with tempfile.TemporaryDirectory() as dir1, tempfile.TemporaryDirectory() as dir2:
            _run_scenario(scenario_path, Path(dir1))
            _run_scenario(scenario_path, Path(dir2))

            cur1 = _read_cur_content(Path(dir1))
            cur2 = _read_cur_content(Path(dir2))

            assert cur1 == cur2, f"CUR content differs in {scenario_name}"


# ---------------------------------------------------------------------------
# Archetype scenario determinism tests
# ---------------------------------------------------------------------------


@pytest.mark.slow
@pytest.mark.parametrize(
    "scenario_name",
    ARCHETYPE_SCENARIOS,
    ids=lambda s: s.removesuffix(".yaml"),
)
class TestArchetypeDeterminism:
    """Verify archetype scenarios produce identical output across two runs.

    Archetype scenarios are larger and exercise multiple features (baseline,
    waste, patterns, stochastic events, anomalies). They are marked as slow
    because the 14-day simulations take longer to run.
    """

    @staticmethod
    def _skip_if_missing(scenario_path: str) -> None:
        if not Path(scenario_path).exists():
            pytest.skip(f"Scenario not found: {scenario_path}")

    def test_ground_truth_deterministic(self, scenario_name: str) -> None:
        """Ground truth records must be identical across two runs."""
        scenario_path = str(ARCHETYPES_DIR / scenario_name)
        self._skip_if_missing(scenario_path)

        with tempfile.TemporaryDirectory() as dir1, tempfile.TemporaryDirectory() as dir2:
            _run_scenario(scenario_path, Path(dir1))
            _run_scenario(scenario_path, Path(dir2))

            records1 = _read_all_ground_truth(Path(dir1))
            records2 = _read_all_ground_truth(Path(dir2))

            assert len(records1) == len(records2), (
                f"Ground truth record count differs: {len(records1)} vs {len(records2)}"
            )
            for i, (r1, r2) in enumerate(zip(records1, records2, strict=True)):
                assert r1 == r2, f"Ground truth record {i} differs in {scenario_name}"

    def test_cur_deterministic(self, scenario_name: str) -> None:
        """CUR output must be identical across two runs."""
        scenario_path = str(ARCHETYPES_DIR / scenario_name)
        self._skip_if_missing(scenario_path)

        with tempfile.TemporaryDirectory() as dir1, tempfile.TemporaryDirectory() as dir2:
            _run_scenario(scenario_path, Path(dir1))
            _run_scenario(scenario_path, Path(dir2))

            cur1 = _read_cur_content(Path(dir1))
            cur2 = _read_cur_content(Path(dir2))

            assert cur1 == cur2, f"CUR content differs in {scenario_name}"
