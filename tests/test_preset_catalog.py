"""Contract tests for scenarios/presets/catalog.yaml and the presets it lists.

The catalog's spend figures are promises to users, so each one is re-measured from a real run.
Parsing uses pyyaml directly so this file does not depend on the CLI's preset loader.
"""

import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pyarrow.compute as pc
import pytest
import yaml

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
EXPECTED_NAMES = {
    "solo",
    "startup",
    "small",
    "medium",
    "large",
    "enterprise",
    "serverless",
    "kubernetes",
    "data-platform",
    "cost-spike",
    "ai-app",
}
FAST_PRESETS = ["solo", "startup", "small", "ai-app"]
SLOW_PRESETS = sorted(EXPECTED_NAMES - set(FAST_PRESETS))
SPEND_TOLERANCE = 0.15


def _catalog() -> list[dict[str, Any]]:
    with CATALOG_PATH.open() as f:
        entries: list[dict[str, Any]] = yaml.safe_load(f)["presets"]
    return entries


def _entry(name: str) -> dict[str, Any]:
    return next(e for e in _catalog() if e["name"] == name)


def _measured_spend(name: str, tmp_path: Path) -> float:
    """Run a preset under --strict and return its total unblended cost."""
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "curgen.cli",
            "run",
            "--scenario",
            str(PRESETS_DIR / _entry(name)["file"]),
            "--output",
            str(tmp_path),
            "--strict",
            "--no-ground-truth",
            "-q",
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr[-2000:]
    run_dir = next(p for p in tmp_path.iterdir() if p.is_dir())
    table = read_cur2_table(run_dir, columns=["line_item_unblended_cost"])
    return float(pc.sum(table["line_item_unblended_cost"]).as_py())


def _assert_spend_matches_catalog(name: str, tmp_path: Path) -> None:
    catalogued = _entry(name)["monthly_spend_usd"]
    measured = _measured_spend(name, tmp_path)
    assert abs(measured - catalogued) <= SPEND_TOLERANCE * catalogued, (
        f"{name}: measured ${measured:,.0f} is more than 15% from the catalog's ${catalogued:,}"
    )


class TestCatalogContract:
    def test_names_are_unique_and_complete(self) -> None:
        names = [e["name"] for e in _catalog()]
        assert len(names) == len(set(names))
        assert set(names) == EXPECTED_NAMES

    @pytest.mark.parametrize("entry", _catalog(), ids=lambda e: e["name"])
    def test_entry_matches_contract(self, entry: dict[str, Any]) -> None:
        assert set(entry) == REQUIRED_KEYS
        assert entry["category"] in {"size", "workload"}
        assert isinstance(entry["team"], str) and entry["team"]
        assert isinstance(entry["summary"], str) and entry["summary"]
        assert entry["duration_days"] == 30
        assert isinstance(entry["resources"], int) and entry["resources"] > 0
        spend = entry["monthly_spend_usd"]
        assert isinstance(spend, int) and spend > 0
        assert float(f"{spend:.2g}") == spend, "spend must be rounded to 2 significant figures"

    @pytest.mark.parametrize("entry", _catalog(), ids=lambda e: e["name"])
    def test_file_exists_and_loads(self, entry: dict[str, Any]) -> None:
        path = PRESETS_DIR / entry["file"]
        assert path.is_file()
        scenario = load_scenario(str(path))
        assert scenario.simulation.duration_hours == entry["duration_days"] * 24

    def test_every_preset_file_is_listed(self) -> None:
        on_disk = {p.name for p in PRESETS_DIR.glob("*.yaml")} - {"catalog.yaml"}
        assert on_disk == {e["file"] for e in _catalog()}

    @pytest.mark.parametrize("entry", _catalog(), ids=lambda e: e["name"])
    def test_file_opens_with_a_comment_saying_who_it_models(self, entry: dict[str, Any]) -> None:
        head = (PRESETS_DIR / entry["file"]).read_text().splitlines()[:3]
        assert re.match(r"# Preset: ", head[0])
        assert re.match(r"# Who: ", head[1])


class TestSpendMatchesCatalog:
    @pytest.mark.parametrize("name", FAST_PRESETS)
    def test_fast_preset(self, name: str, tmp_path: Path) -> None:
        _assert_spend_matches_catalog(name, tmp_path)

    @pytest.mark.slow
    @pytest.mark.parametrize("name", SLOW_PRESETS)
    def test_slow_preset(self, name: str, tmp_path: Path) -> None:
        _assert_spend_matches_catalog(name, tmp_path)
