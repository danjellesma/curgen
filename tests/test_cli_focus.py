"""FOCUS output agrees with the CUR 2.0 output of the same run.

Both render from one interval ledger. Which flags turn FOCUS on, and that doing so leaves
CUR untouched, is covered in ``test_cli.py``; the query views in ``test_cli_query.py``.
"""

from __future__ import annotations

from datetime import UTC
from pathlib import Path

import pytest

from curgen.cur2_files import cur2_parquet_files, read_cur2_table
from curgen.focus_files import read_focus_table
from tests.cli_helpers import TEACHING_DIR, simulate, write_scenario

SCENARIO = TEACHING_DIR / "cost_change_detection.yaml"


@pytest.fixture(scope="module")
def run_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """One run that wrote both FOCUS versions."""
    flags = ("--focus-version", "1.4", "--focus-version", "1.5")
    return simulate(SCENARIO, tmp_path_factory.mktemp("focus"), *flags)


def test_rows_costs_periods_and_invoices_match_cur(run_dir: Path) -> None:
    focus = read_focus_table(run_dir).to_pylist()
    cur = read_cur2_table(run_dir).to_pylist()
    assert len(focus) == len(cur) > 0
    assert float(sum(r["BilledCost"] for r in focus)) == pytest.approx(
        sum(r["line_item_unblended_cost"] for r in cur), rel=1e-9
    )
    assert {(r["BillingPeriodStart"], r["BillingPeriodEnd"], r["InvoiceId"]) for r in focus} == {
        (
            r["bill_billing_period_start_date"].replace(tzinfo=UTC),
            r["bill_billing_period_end_date"].replace(tzinfo=UTC),
            r["bill_invoice_id"],
        )
        for r in cur
    }
    assert (run_dir / "focus" / "README.md").is_file()


def test_versions_differ_only_in_their_columns(run_dir: Path) -> None:
    v1_4 = read_focus_table(run_dir, version="1.4")
    v1_5 = read_focus_table(run_dir, version="1.5")
    shared = [name for name in v1_4.column_names if name in v1_5.column_names]
    assert "BilledCost" in shared
    assert v1_4.column_names != v1_5.column_names
    assert v1_4.select(shared).to_pylist() == v1_5.select(shared).to_pylist()


def test_daily_cur_agrees_with_hourly_focus_across_a_month(tmp_path: Path) -> None:
    """Monthly partitions, daily aggregation and FOCUS combined in one run."""
    scenario = write_scenario(
        tmp_path / "combo.yaml",
        SCENARIO,
        simulation={
            "start_date": "2024-01-30T00:00:00",
            "duration_hours": 72,
            "accounts": [{"id": "123456789012", "name": "a", "regions": ["us-east-1"]}],
        },
        output={"cur": {"hourly_window_days": 1}},
    )
    run_dir = simulate(scenario, tmp_path / "out", "--fidelity", "aggregated", "--focus")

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
        (r["bill_billing_period_start_date"].replace(tzinfo=UTC), r["bill_invoice_id"]) for r in cur
    }
