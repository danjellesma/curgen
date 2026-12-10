"""Slow scale test for the streamed, monthly-partitioned FOCUS renderer.

Runs ``scenarios/scale/10k_resources.yaml`` with ``--focus --fidelity full
--no-ground-truth`` and checks the Phase 2 output contract: one FOCUS data file
per calendar month under ``focus/data/BILLING_PERIOD=...``, a manifest beside
each partition, and row-for-row/cost parity with CUR 2.0.

Peak memory is deliberately not asserted here -- process-level RSS is noisy in
a pytest worker and hardware-dependent. ``docs/benchmarks.md`` records the
manual CUR-only vs CUR+FOCUS measurement instead.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from curgen.cur2_files import read_cur2_table
from curgen.focus_files import (
    focus_filename,
    focus_parquet_files,
    manifest_filename,
    read_focus_table,
)

PROJECT_ROOT = Path(__file__).parent.parent
SCALE_SCENARIO = PROJECT_ROOT / "scenarios" / "scale" / "10k_resources.yaml"
DEFAULT_FOCUS_FILE = focus_filename("1.5")


@pytest.fixture(scope="module")
def scale_run(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Run the 10K scale scenario with full hourly FOCUS output.

    Args:
        tmp_path_factory: Pytest factory for the module-scoped output root.

    Returns:
        The timestamped run directory created under the temporary output root.
    """
    output_root = tmp_path_factory.mktemp("focus_scale")
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "curgen.cli",
            "run",
            "--scenario",
            str(SCALE_SCENARIO),
            "--output",
            str(output_root),
            "--no-ground-truth",
            "--fidelity",
            "full",
            "--focus",
        ],
        capture_output=True,
        text=True,
        cwd=PROJECT_ROOT,
    )
    assert result.returncode == 0, result.stderr
    (run_dir,) = [entry for entry in output_root.iterdir() if entry.is_dir()]
    return run_dir


@pytest.mark.slow
class TestFocusAtScale:
    """FOCUS streams into per-month partitions and reconciles with CUR."""

    def test_writes_only_monthly_partitions(self, scale_run: Path) -> None:
        files = focus_parquet_files(scale_run)
        assert files, "10K FOCUS run wrote no Parquet files"
        assert not (scale_run / "focus" / focus_filename("1.4")).exists()

        for path in files:
            relative = path.relative_to(scale_run)
            assert relative.parts[:2] == ("focus", "data"), relative
            assert relative.name == DEFAULT_FOCUS_FILE, relative
            assert relative.parts[2].startswith("BILLING_PERIOD="), relative
            month = path.parent.name.removeprefix("BILLING_PERIOD=")
            assert len(month) == 7 and month[4] == "-", month

    def test_every_partition_has_a_manifest(self, scale_run: Path) -> None:
        files = focus_parquet_files(scale_run)
        for path in files:
            partition = path.parent.name
            manifest_path = scale_run / "focus" / "metadata" / partition / manifest_filename("1.5")
            assert manifest_path.is_file(), manifest_path
            manifest = json.loads(manifest_path.read_text())
            assert manifest["exportName"] == "curgen-focus"
            assert manifest["dataFiles"] == [
                f"data/{partition}/{DEFAULT_FOCUS_FILE}",
            ]

    def test_rows_and_cost_reconcile_with_cur(self, scale_run: Path) -> None:
        focus = read_focus_table(scale_run)
        cur = read_cur2_table(scale_run)

        assert focus.num_rows == cur.num_rows
        focus_cost = float(sum(focus.column("BilledCost").to_pylist()))
        cur_cost = sum(cur.column("line_item_unblended_cost").to_pylist())
        assert focus_cost == pytest.approx(cur_cost, rel=1e-9)
