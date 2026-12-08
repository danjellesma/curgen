"""``curgen run --focus`` emits FOCUS v1.4 alongside CUR 2.0.

``FocusObserver`` was complete and unit-tested but unreachable from the CLI,
which made FOCUS conformance untestable in practice. It is now opt-in via
``--focus`` or ``output.focus_enabled``. It renders from the same interval
ledger as CUR, so it must never change a CUR byte, and its costs must agree
with CUR's.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from pathlib import Path

import pyarrow.parquet as pq
import pytest

from curgen.cur2_files import cur2_parquet_files, read_cur2_table
from curgen.focus_files import focus_parquet_files, read_focus_table

PROJECT_ROOT = Path(__file__).parent.parent
SCENARIO = PROJECT_ROOT / "scenarios" / "teaching" / "cost_change_detection.yaml"


def _run(output_dir: Path, *extra: str, scenario: Path = SCENARIO) -> Path:
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "curgen.cli",
            "run",
            "--scenario",
            str(scenario),
            "--output",
            str(output_dir),
            "--no-ground-truth",
            *extra,
        ],
        capture_output=True,
        text=True,
        cwd=PROJECT_ROOT,
    )
    assert result.returncode == 0, result.stderr
    (run_dir,) = [d for d in output_dir.iterdir() if d.is_dir()]
    return run_dir


def _cur_digest(run_dir: Path) -> list[str]:
    return [hashlib.sha256(p.read_bytes()).hexdigest() for p in cur2_parquet_files(run_dir)]


@pytest.fixture(scope="module")
def runs(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    base = tmp_path_factory.mktemp("focus")
    return {
        "default": _run(base / "default"),
        "focus": _run(base / "focus", "--focus"),
    }


class TestFocusFlag:
    def test_off_by_default(self, runs: dict[str, Path]) -> None:
        assert not (runs["default"] / "focus").exists()

    def test_focus_writes_parquet_and_caveat(self, runs: dict[str, Path]) -> None:
        assert focus_parquet_files(runs["focus"])
        assert (runs["focus"] / "focus" / "README.md").is_file()

    def test_focus_does_not_change_cur(self, runs: dict[str, Path]) -> None:
        assert _cur_digest(runs["focus"]) == _cur_digest(runs["default"])

    def test_focus_costs_match_cur(self, runs: dict[str, Path]) -> None:
        focus = read_focus_table(runs["focus"]).to_pylist()
        cur = read_cur2_table(runs["focus"]).to_pylist()
        assert len(focus) == len(cur)
        assert float(sum(r["BilledCost"] for r in focus)) == pytest.approx(
            sum(r["line_item_unblended_cost"] for r in cur), rel=1e-9
        )

    def test_billing_period_and_invoice_agree_with_cur(self, runs: dict[str, Path]) -> None:
        focus = read_focus_table(runs["focus"]).to_pylist()
        cur = read_cur2_table(runs["focus"]).to_pylist()
        assert {
            (r["BillingPeriodStart"], r["BillingPeriodEnd"], r["InvoiceId"]) for r in focus
        } == {
            (
                r["bill_billing_period_start_date"],
                r["bill_billing_period_end_date"],
                r["bill_invoice_id"],
            )
            for r in cur
        }

    def test_query_registers_focus_view(self, runs: dict[str, Path]) -> None:
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "curgen.cli",
                "query",
                str(runs["focus"]),
                "SELECT COUNT(*) AS n FROM focus",
            ],
            capture_output=True,
            text=True,
            cwd=PROJECT_ROOT,
        )
        assert result.returncode == 0, result.stderr
        total_rows = sum(
            pq.ParquetFile(path).metadata.num_rows for path in focus_parquet_files(runs["focus"])
        )
        assert str(total_rows) in result.stdout


class TestFocusPrecedence:
    @pytest.fixture
    def focus_on_scenario(self, tmp_path: Path) -> Path:
        source = SCENARIO.read_text()
        assert "\noutput:" not in source, "fixture scenario gained an output block; adapt test"
        path = tmp_path / "focus_on.yaml"
        path.write_text(f"{source}\noutput:\n  focus_enabled: true\n")
        return path

    def test_scenario_setting_turns_it_on(self, focus_on_scenario: Path, tmp_path: Path) -> None:
        run_dir = _run(tmp_path / "out", scenario=focus_on_scenario)
        assert focus_parquet_files(run_dir)

    def test_no_focus_beats_the_scenario(self, focus_on_scenario: Path, tmp_path: Path) -> None:
        run_dir = _run(tmp_path / "out", "--no-focus", scenario=focus_on_scenario)
        assert not (run_dir / "focus").exists()


class TestEverythingAtOnce:
    """Monthly partitions, daily aggregation and FOCUS in one run that crosses a month."""

    def test_aggregated_month_crossing_run_agrees_with_focus(self, tmp_path: Path) -> None:
        source = SCENARIO.read_text()
        assert 'start_date: "2024-01-01T00:00:00"' in source
        path = tmp_path / "combo.yaml"
        path.write_text(
            source.replace('start_date: "2024-01-01T00:00:00"', 'start_date: "2024-01-30T00:00:00"')
            + "\noutput:\n  cur:\n    hourly_window_days: 1\n"
        )
        run_dir = _run(tmp_path / "out", "--fidelity", "aggregated", "--focus", scenario=path)

        assert [p.parent.name for p in cur2_parquet_files(run_dir)] == [
            "BILLING_PERIOD=2024-01",
            "BILLING_PERIOD=2024-02",
        ]
        cur = read_cur2_table(run_dir).to_pylist()
        focus = read_focus_table(run_dir).to_pylist()
        daily_days = {
            r["line_item_usage_start_date"].date().isoformat()
            for r in cur
            if r["line_item_usage_amount"] > 1
        }
        assert daily_days == {"2024-01-30", "2024-01-31"}
        assert len(focus) > len(cur), "FOCUS stays hourly while CUR rolls up"
        assert float(sum(r["BilledCost"] for r in focus)) == pytest.approx(
            sum(r["line_item_unblended_cost"] for r in cur), rel=1e-9
        )
        assert {(r["BillingPeriodStart"], r["InvoiceId"]) for r in focus} == {
            (r["bill_billing_period_start_date"], r["bill_invoice_id"]) for r in cur
        }


def test_query_prints_timestamps_in_utc(tmp_path: Path) -> None:
    run_dir = _run(tmp_path / "out")
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "curgen.cli",
            "query",
            str(run_dir),
            "SELECT strftime(MIN(bill_billing_period_start_date), '%Y-%m-%d %H') AS s FROM cur2",
        ],
        capture_output=True,
        text=True,
        cwd=PROJECT_ROOT,
        env={**os.environ, "TZ": "America/New_York"},
    )
    assert result.returncode == 0, result.stderr
    assert "2024-01-01 00" in result.stdout
