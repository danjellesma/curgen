"""The preset catalog's figures and entries match the presets it lists.

The spend and resource counts are promises to users, so each is re-measured from a real
run. The catalog is parsed with pyyaml so this file does not depend on the CLI's loader.
"""

import json
import re
from pathlib import Path
from typing import Any

import pyarrow.compute as pc
import pytest
import yaml

from curgen.cli import run_simulation
from curgen.cur2_files import read_cur2_table
from curgen.scenario import load_scenario

PRESETS_DIR = Path(__file__).resolve().parent.parent / "scenarios" / "presets"
CATALOG_PATH = PRESETS_DIR / "catalog.yaml"

REQUIRED_KEYS = {
    "name",
    "file",
    "category",
    "team",
    "summary",
    "duration_days",
    "monthly_spend_usd",
    "resources",
}
FAST_PRESETS = {"solo", "startup", "small", "ai-app", "data-platform", "cost-spike"}
#: The catalog rounds to two significant figures, which moves a figure by at most 5%.
SPEND_TOLERANCE = 0.05


def _catalog() -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = yaml.safe_load(CATALOG_PATH.read_text())["presets"]
    return entries


class TestCatalogContract:
    def test_every_preset_file_is_listed_once(self) -> None:
        on_disk = sorted(p.name for p in PRESETS_DIR.glob("*.yaml") if p != CATALOG_PATH)
        assert sorted(e["file"] for e in _catalog()) == on_disk
        assert len({e["name"] for e in _catalog()}) == len(on_disk)

    @pytest.mark.parametrize("entry", _catalog(), ids=lambda e: e["name"])
    def test_entry_matches_contract(self, entry: dict[str, Any]) -> None:
        assert set(entry) == REQUIRED_KEYS
        assert entry["category"] in {"size", "workload"}
        assert isinstance(entry["team"], str) and entry["team"]
        assert isinstance(entry["summary"], str) and entry["summary"]
        assert entry["duration_days"] == 30
        scenario = load_scenario(str(PRESETS_DIR / entry["file"]))
        assert scenario.simulation.duration_hours == entry["duration_days"] * 24
        spend = entry["monthly_spend_usd"]
        assert isinstance(spend, int) and spend > 0
        assert float(f"{spend:.2g}") == spend, "spend must be rounded to 2 significant figures"

    @pytest.mark.parametrize("entry", _catalog(), ids=lambda e: e["name"])
    def test_file_opens_with_a_comment_saying_who_it_models(self, entry: dict[str, Any]) -> None:
        head = (PRESETS_DIR / entry["file"]).read_text().splitlines()[:3]
        assert re.match(r"# Preset: ", head[0])
        assert re.match(r"# Who: ", head[1])


@pytest.mark.parametrize(
    "entry",
    [
        pytest.param(e, id=e["name"], marks=() if e["name"] in FAST_PRESETS else pytest.mark.slow)
        for e in _catalog()
    ],
)
def test_measured_run_matches_catalog(entry: dict[str, Any], tmp_path: Path) -> None:
    """A clean ``--strict`` run costs and creates what the catalog promises.

    Daily rows total the same as hourly ones and render in about half the time.
    """
    code = run_simulation(
        str(PRESETS_DIR / entry["file"]),
        str(tmp_path),
        fidelity="aggregated",
        strict=True,
        ground_truth=False,
        progress=False,
        quiet=True,
    )
    assert code == 0
    (run_dir,) = tmp_path.iterdir()

    manifest = json.loads((run_dir / "manifest.json").read_text())
    assert manifest["total_resources_created"] == entry["resources"]
    costs = read_cur2_table(run_dir, columns=["line_item_unblended_cost"])
    spend = float(pc.sum(costs["line_item_unblended_cost"]).as_py())
    assert spend == pytest.approx(entry["monthly_spend_usd"], rel=SPEND_TOLERANCE)
