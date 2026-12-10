"""Tests for the `curgen query` CLI subcommand.

Reuses the session-scoped `cur2_run` fixture from `tests/conftest.py` (a real
`FluxDirector` run of `cost_change_detection.yaml` at seed 42, producing a
genuine `cur2/` output) rather than re-running the simulation,
and invokes the CLI subprocess-style like `tests/test_cli.py` does.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pyarrow.parquet as pq
import pytest

from curgen.focus_files import focus_filename
from tests.conftest import CUR2Run

PROJECT_ROOT = Path(__file__).parent.parent
FOCUS_SCENARIO = PROJECT_ROOT / "scenarios" / "teaching" / "cost_change_detection.yaml"


def _run_query(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "curgen.cli", "query", *args],
        capture_output=True,
        text=True,
        cwd=PROJECT_ROOT,
    )


class TestQueryHelp:
    def test_query_help_shows_usage(self) -> None:
        result = _run_query("--help")
        assert result.returncode == 0
        assert "sql" in result.stdout.lower()
        assert "--file" in result.stdout


class TestQueryAdHoc:
    def test_group_by_matches_known_total(self, cur2_run: CUR2Run) -> None:
        """An ad-hoc GROUP BY over `cur2` returns correct per-product totals
        that sum to the same grand total DuckDB computes directly over the
        Parquet file (an independent check that the CLI's view wiring and
        output formatting don't corrupt the numbers)."""
        import duckdb

        expected_total = (
            duckdb.connect()
            .execute(
                "SELECT SUM(line_item_unblended_cost) FROM read_parquet(?, hive_partitioning=false)",
                [[str(path) for path in cur2_run.parquet_paths]],
            )
            .fetchone()[0]
        )
        assert expected_total is not None and expected_total > 0

        result = _run_query(
            str(cur2_run.output_dir),
            "SELECT line_item_product_code, SUM(line_item_unblended_cost) AS total "
            "FROM cur2 GROUP BY line_item_product_code",
        )
        assert result.returncode == 0, result.stderr
        assert "line_item_product_code" in result.stdout

        # Parse the printed table's numeric column and cross-check the sum.
        lines = [ln for ln in result.stdout.splitlines() if ln.strip()]
        data_lines = [
            ln
            for ln in lines
            if "│" in ln and "line_item_product_code" not in ln and "varchar" not in ln.lower()
        ]
        assert data_lines, f"Could not find data rows in output:\n{result.stdout}"

        totals = []
        for ln in data_lines:
            cells = [c.strip() for c in ln.split("│") if c.strip()]
            if len(cells) >= 2:
                try:
                    totals.append(float(cells[-1]))
                except ValueError:
                    continue
        assert totals, f"Could not parse any totals from output:\n{result.stdout}"
        assert sum(totals) == pytest.approx(expected_total, rel=1e-6)

    def test_count_query(self, cur2_run: CUR2Run) -> None:
        result = _run_query(str(cur2_run.output_dir), "SELECT COUNT(*) FROM cur2")
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip()

    def test_query_from_file(self, cur2_run: CUR2Run, tmp_path: Path) -> None:
        sql_file = tmp_path / "query.sql"
        sql_file.write_text("SELECT COUNT(*) AS n FROM cur2")
        result = _run_query(str(cur2_run.output_dir), "--file", str(sql_file))
        assert result.returncode == 0, result.stderr
        assert "n" in result.stdout.lower()


class TestQueryErrors:
    def test_missing_cur2_output_gives_clear_error(self, tmp_path: Path) -> None:
        result = _run_query(str(tmp_path), "SELECT 1")
        assert result.returncode != 0
        assert "cur2" in result.stderr.lower()

    def test_no_sql_or_file_gives_clear_error(self, cur2_run: CUR2Run) -> None:
        result = _run_query(str(cur2_run.output_dir))
        assert result.returncode != 0
        assert "sql" in result.stderr.lower() or "file" in result.stderr.lower()

    def test_invalid_sql_gives_clear_error(self, cur2_run: CUR2Run) -> None:
        result = _run_query(str(cur2_run.output_dir), "SELECT this_column_does_not_exist FROM cur2")
        assert result.returncode != 0
        assert "error" in result.stderr.lower()

    def test_both_sql_and_file_rejected(self, cur2_run: CUR2Run, tmp_path: Path) -> None:
        sql_file = tmp_path / "query.sql"
        sql_file.write_text("SELECT 1")
        result = _run_query(str(cur2_run.output_dir), "SELECT 1", "--file", str(sql_file))
        assert result.returncode != 0


@pytest.fixture(scope="module")
def focus_run(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Run the scenario once with both versions for the view tests."""
    output = tmp_path_factory.mktemp("query_focus")
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "curgen.cli",
            "run",
            "--scenario",
            str(FOCUS_SCENARIO),
            "--output",
            str(output),
            "--no-ground-truth",
            "--focus-version",
            "1.4",
            "--focus-version",
            "1.5",
        ],
        capture_output=True,
        text=True,
        cwd=PROJECT_ROOT,
    )
    assert result.returncode == 0, result.stderr
    (run_dir,) = [entry for entry in output.iterdir() if entry.is_dir()]
    return run_dir


class TestQueryFocusViews:
    """FOCUS views follow the files a run actually wrote."""

    def test_focus_points_at_the_highest_version(self, focus_run: Path) -> None:
        focus_dir = focus_run / "focus" / "data" / "BILLING_PERIOD=2024-01"
        v1_4_rows = pq.ParquetFile(focus_dir / focus_filename("1.4")).metadata.num_rows
        v1_5_rows = pq.ParquetFile(focus_dir / focus_filename("1.5")).metadata.num_rows
        result = _run_query(str(focus_run), "SELECT COUNT(*) AS n FROM focus")
        assert result.returncode == 0, result.stderr
        assert str(v1_5_rows) in result.stdout
        assert str(v1_4_rows) == str(v1_5_rows)

    def test_version_views_resolve_each_file(self, focus_run: Path) -> None:
        for version in ("1.4", "1.5"):
            view = f"focus_v{version.replace('.', '_')}"
            result = _run_query(str(focus_run), f"SELECT COUNT(*) AS n FROM {view}")
            assert result.returncode == 0, result.stderr
            assert result.stdout.strip()

    def test_no_focus_run_has_no_focus_view(self, cur2_run: CUR2Run) -> None:
        result = _run_query(str(cur2_run.output_dir), "SELECT COUNT(*) FROM focus")
        assert result.returncode != 0
        assert "focus" in result.stderr.lower()
