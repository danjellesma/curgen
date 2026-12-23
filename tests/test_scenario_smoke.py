"""Every shipped teaching and archetype scenario runs end to end without a diagnostic.

``--strict`` fails a run whose selectors match nothing, whose actions are refused or
whose resources have no price, which is how a shipped example rots when a service
or the pricing snapshot changes. Presets run in ``test_preset_catalog.py`` and
templates in ``test_templates.py``; the scale scenarios are too large to run here
and are only loaded, by ``test_all_scenarios_load.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from curgen.cli import run_simulation
from curgen.cur2_files import read_cur2_table
from curgen.scenario import load_scenario

SCENARIOS_DIR = Path(__file__).resolve().parent.parent / "scenarios"
_LARGE = [
    SCENARIOS_DIR / "archetypes" / "mid_size_saas.yaml",
    SCENARIOS_DIR / "archetypes" / "saas_startup.yaml",
    SCENARIOS_DIR / "production_realistic_full.yaml",
]
_TEACHING = sorted((SCENARIOS_DIR / "teaching").glob("*.yaml"))


@pytest.mark.parametrize(
    "path",
    [
        *(pytest.param(path, id=path.stem) for path in _TEACHING),
        *(pytest.param(path, id=path.stem, marks=pytest.mark.slow) for path in _LARGE),
    ],
)
def test_example_runs_clean(path: Path, tmp_path: Path) -> None:
    code = run_simulation(str(path), str(tmp_path), strict=True, progress=False, quiet=True)
    assert code == 0

    (run_dir,) = tmp_path.iterdir()
    scenario = load_scenario(str(path))
    manifest = json.loads((run_dir / "manifest.json").read_text())
    assert manifest["duration_hours"] == scenario.simulation.duration_hours
    assert manifest["seed"] == scenario.seed

    costs = read_cur2_table(run_dir, columns=["line_item_unblended_cost"])
    assert sum(costs["line_item_unblended_cost"].to_pylist()) > 0
    assert any(f.stat().st_size for f in (run_dir / "ground_truth").glob("ground_truth_*.jsonl"))
