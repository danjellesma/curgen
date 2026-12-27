"""``curgen query`` runs SQL over a run's files without the user knowing their layout."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from curgen.cur2_files import read_cur2_table
from curgen.focus_files import read_focus_table
from curgen.schemas import SUPPORTED_FOCUS_VERSIONS
from tests.cli_helpers import TEACHING_DIR, run_cli, simulate

SCENARIO = TEACHING_DIR / "cost_change_detection.yaml"


@pytest.fixture(scope="module")
def cur_only(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A run without FOCUS, in a directory whose quote must be escaped in SQL."""
    return simulate(SCENARIO, tmp_path_factory.mktemp("query") / "dan's runs")


@pytest.fixture(scope="module")
def all_versions(tmp_path_factory: pytest.TempPathFactory) -> Path:
    flags = [part for version in SUPPORTED_FOCUS_VERSIONS for part in ("--focus-version", version)]
    return simulate(SCENARIO, tmp_path_factory.mktemp("query_focus"), *flags)


def _cells(table: str) -> list[list[str]]:
    """The data rows of DuckDB's printed table, without its name and type rows."""
    rows = [re.split(r"\s*│\s*", line.strip(" │")) for line in table.splitlines() if "│" in line]
    return rows[2:]


def test_sql_from_the_command_line_or_a_file(cur_only: Path, tmp_path: Path) -> None:
    costs = read_cur2_table(cur_only, ["line_item_unblended_cost"]).column(0).to_pylist()
    sql = "SELECT count(*) AS n, round(sum(line_item_unblended_cost), 6)::VARCHAR AS c FROM cur2"
    sql_file = tmp_path / "query.sql"
    sql_file.write_text(sql)
    for args in ((sql,), ("--file", sql_file)):
        result = run_cli("query", cur_only, *args)
        assert result.code == 0, result.err
        ((count, cost),) = _cells(result.out)
        assert int(count) == len(costs) > 0
        assert float(cost) == pytest.approx(sum(costs), abs=1e-6)


def test_view_has_no_partition_column(cur_only: Path) -> None:
    """DuckDB would otherwise add ``BILLING_PERIOD`` from the directory name."""
    result = run_cli("query", cur_only, "SELECT BILLING_PERIOD FROM cur2")
    assert result.code == 1
    assert "BILLING_PERIOD" in result.err


def test_focus_views(cur_only: Path, all_versions: Path) -> None:
    """Each version has a view, and ``focus`` is the highest version the run wrote.

    Every version has a different number of columns, so the count tells which file a view reads.
    """
    views = {f"focus_v{v.replace('.', '_')}": v for v in SUPPORTED_FOCUS_VERSIONS}
    for view, version in {"focus": "1.5", **views}.items():
        expected = read_focus_table(all_versions, version=version)
        result = run_cli("query", all_versions, f"SELECT count(*) AS n FROM {view}")
        assert _cells(result.out) == [[str(expected.num_rows)]]
        described = f"SELECT count(*) AS n FROM (DESCRIBE {view})"
        result = run_cli("query", all_versions, described)
        assert _cells(result.out) == [[str(expected.num_columns)]]

    missing = run_cli("query", cur_only, "SELECT 1 FROM focus")
    assert missing.code == 1
    assert "focus" in missing.err


@pytest.mark.parametrize(
    ("args", "message"),
    [
        ([], "Provide a SQL query or --file"),
        (["SELECT 1", "--file", "q.sql"], "not both"),
        (["--file", "/nonexistent/q.sql"], "Cannot read SQL file"),
        (["SELECT no_such_column FROM cur2"], "Query failed: .*no_such_column"),
    ],
)
def test_bad_query_exits_1(cur_only: Path, args: list[str], message: str) -> None:
    result = run_cli("query", cur_only, *args)
    assert result.code == 1
    assert re.search(message, result.err, re.DOTALL)


def test_directory_that_is_not_a_run(tmp_path: Path) -> None:
    result = run_cli("query", tmp_path, "SELECT 1")
    assert result.code == 1
    assert "No CUR 2.0 output found" in result.err


def test_timestamps_print_in_utc_whatever_the_host_zone(cur_only: Path) -> None:
    """DuckDB defaults to the host's zone, which would shift every daily bucket."""
    sql = "SELECT strftime(min(bill_billing_period_start_date), '%Y-%m-%d %H') AS s FROM cur2"
    result = subprocess.run(
        [sys.executable, "-m", "curgen.cli", "query", str(cur_only), sql],
        capture_output=True,
        text=True,
        env={**os.environ, "TZ": "America/New_York"},
    )
    assert result.returncode == 0, result.stderr
    assert "2024-01-01 00" in result.stdout
