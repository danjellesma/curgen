"""Every committed scenario must keep loading as validation gets stricter.

Safety net: new validators and
``raise``-instead-of-skip changes must not silently break a shipped scenario.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from curgen.cli import run_simulation
from curgen.scenario import load_scenario

SCENARIOS_DIR = Path(__file__).resolve().parent.parent / "scenarios"
SCENARIO_FILES = sorted(p for p in SCENARIOS_DIR.rglob("*.yaml") if p.name != "catalog.yaml")


def test_scenarios_were_found() -> None:
    assert len(SCENARIO_FILES) >= 20, (
        f"expected the committed scenario library, found {SCENARIO_FILES}"
    )


@pytest.mark.parametrize(
    "path", SCENARIO_FILES, ids=[str(p.relative_to(SCENARIOS_DIR)) for p in SCENARIO_FILES]
)
def test_scenario_loads_and_dry_runs(path: Path, tmp_path: Path) -> None:
    scenario = load_scenario(path)
    for event in scenario.scripted_events:
        assert event.hour < scenario.simulation.duration_hours, (
            f"{path.name}: event {event.action} at hour {event.hour} never fires "
            f"(duration_hours={scenario.simulation.duration_hours})"
        )
    assert run_simulation(str(path), str(tmp_path), dry_run=True) == 0
