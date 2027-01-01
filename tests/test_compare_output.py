"""Tests for ``scripts/compare_output.py``, the byte-for-byte check used for refactors."""

from __future__ import annotations

import shutil
from pathlib import Path

import pyarrow as pa  # type: ignore[import-untyped]
import pyarrow.parquet as pq  # type: ignore[import-untyped]
import pytest

import compare_output
from curgen.cli import run_simulation
from curgen.scenario import VALID_ACTIONS, load_scenario

LIFECYCLES = compare_output.REPO_ROOT / "tests/fixtures/output_comparison/service_lifecycles.yaml"


def _write_run(output: Path, *, cost: float = 1.0, line: str = "same") -> Path:
    """Write a run directory with one Parquet and one JSONL file; return ``output``."""
    run_dir = output / "run_20240101T000000Z"
    run_dir.mkdir(parents=True)
    pq.write_table(pa.table({"id": ["a", "b"], "cost": [1.0, cost]}), run_dir / "bill.parquet")
    (run_dir / "truth.jsonl").write_text(f"first\n{line}\n", encoding="utf-8")
    return output


def test_default_scenarios_use_every_action() -> None:
    """A refactor of any action is visible in at least one compared run."""
    used = {
        event.action
        for path in compare_output.find_scenarios()
        for event in load_scenario(str(path)).scripted_events
    }
    assert not VALID_ACTIONS - used, (
        f"add these actions to {LIFECYCLES.name}, so output comparisons cover them"
    )


def test_service_lifecycles_scenario_runs_clean(tmp_path: Path) -> None:
    """Every event in the coverage scenario takes effect; a refused one would test nothing."""
    code = run_simulation(str(LIFECYCLES), str(tmp_path), strict=True, progress=False, quiet=True)
    assert code == 0


class TestCompareOutputs:
    """Reported differences name the file, the column and the first differing value."""

    def test_identical_runs(self, tmp_path: Path) -> None:
        base, head = _write_run(tmp_path / "base"), _write_run(tmp_path / "head")
        assert compare_output.compare_outputs(base, head) == []

    def test_changed_value(self, tmp_path: Path) -> None:
        base, head = _write_run(tmp_path / "base"), _write_run(tmp_path / "head", cost=2.5)
        assert compare_output.compare_outputs(base, head) == [
            "bill.parquet: 1 columns differ (cost); cost, row 1: 1.0 -> 2.5"
        ]

    def test_changed_text(self, tmp_path: Path) -> None:
        base, head = _write_run(tmp_path / "base"), _write_run(tmp_path / "head", line="new")
        assert compare_output.compare_outputs(base, head) == ["truth.jsonl: line 2: same -> new"]

    def test_missing_and_new_files(self, tmp_path: Path) -> None:
        base, head = _write_run(tmp_path / "base"), _write_run(tmp_path / "head")
        next(base.rglob("truth.jsonl")).rename(next(base.iterdir()) / "old.jsonl")
        assert compare_output.compare_outputs(base, head) == [
            "old.jsonl: no longer written",
            "truth.jsonl: new file",
        ]

    def test_two_empty_runs_are_not_a_match(self, tmp_path: Path) -> None:
        for side in ("base", "head"):
            (tmp_path / side).mkdir()
        assert compare_output.compare_outputs(tmp_path / "base", tmp_path / "head")


def test_each_side_runs_its_own_code(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A code change in one tree is reported, so the check cannot compare a tree with itself."""
    base = tmp_path / "base"
    ignore = shutil.ignore_patterns("__pycache__")
    for name in compare_output.BASE_PATHS:
        shutil.copytree(compare_output.REPO_ROOT / name, base / name, ignore=ignore)
    (scenario,) = compare_output.find_scenarios(["simple_lifecycle"])
    cases = [compare_output.Case(scenario, "hourly")]

    assert compare_output.compare_trees(base, cases, tmp_path / "same", workers=2) == 0

    names = base / "src/curgen/focus_names.py"
    source = names.read_text(encoding="utf-8")
    changed = source.replace('f" in {region}"', 'f" at {region}"')
    assert changed != source
    names.write_text(changed, encoding="utf-8")

    assert compare_output.compare_trees(base, cases, tmp_path / "changed", workers=2) == 1
    report = capsys.readouterr().out
    assert "teaching/simple_lifecycle [hourly]" in report
    assert "1 columns differ (ChargeDescription)" in report


def test_unknown_revision_is_a_usage_error(capsys: pytest.CaptureFixture[str]) -> None:
    assert compare_output.main(["--base", "no-such-ref", "simple_lifecycle"]) == 2
    assert "no-such-ref" in capsys.readouterr().err
