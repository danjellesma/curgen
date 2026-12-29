"""Running a shipped scenario twice writes byte-identical CUR 2.0 and ground truth.

``test_golden.py`` pins one scenario against stored output. These need no stored
files, so they can cover a scenario for each feature that has its own ordering or
random stream: stochastic events, baselines, regions, Spot, RI and Savings Plan
allocation, and consolidated billing.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from curgen.cur2_files import cur2_parquet_files
from curgen.director import FluxDirector
from curgen.observers import GroundTruthObserver
from curgen.observers.cur2 import CUR2Observer
from curgen.scenario import load_scenario

SCENARIOS_DIR = Path(__file__).parent.parent / "scenarios"


def _run(scenario_path: Path, output_dir: Path) -> dict[str, bytes]:
    """Run a scenario and return every CUR 2.0 and ground-truth file's bytes."""
    scenario = load_scenario(str(scenario_path))
    director = FluxDirector(
        scenario=scenario, output_dir=output_dir, scenario_path=str(scenario_path)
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
    files = [*cur2_parquet_files(output_dir), *(output_dir / "ground_truth").rglob("*")]
    return {str(f.relative_to(output_dir)): f.read_bytes() for f in files if f.is_file()}


@pytest.mark.parametrize(
    "scenario",
    [
        "teaching/simple_lifecycle",
        "teaching/attribution_shift",
        "teaching/cost_change_detection",
        "teaching/full_lifecycle_test",
        "teaching/short_lived_resources",
        "teaching/stochastic_simple",
        "teaching/baseline_example",
        "teaching/multi_region",
        "teaching/reserved_instances",
        "teaching/savings_plans",
        "teaching/consolidated_commitments",
        "teaching/spot_instances",
        "teaching/extended_support",
        "teaching/cost_categories",
        pytest.param("archetypes/saas_startup", marks=pytest.mark.slow),
    ],
)
def test_two_runs_are_byte_identical(scenario: str, tmp_path: Path) -> None:
    path = SCENARIOS_DIR / f"{scenario}.yaml"
    first = _run(path, tmp_path / "first")
    second = _run(path, tmp_path / "second")

    assert any(name.endswith(".parquet") for name in first)
    assert any(name.startswith("ground_truth/") and content for name, content in first.items())
    assert first.keys() == second.keys()
    assert [name for name in first if first[name] != second[name]] == []
