"""FOCUS is partitioned by calendar-month billing period, exactly like CUR 2.0.

Layout::

    focus/data/BILLING_PERIOD=YYYY-MM/curgen-focus-v1_4.parquet
    focus/metadata/BILLING_PERIOD=YYYY-MM/curgen-focus-Manifest.json
    focus/README.md

A row belongs to the month its charge starts in; ``BillingPeriod*`` are that
month's bounds and ``InvoiceId`` is per month. ``InvoiceDetailId`` is unique
within its invoice. The run is the golden scenario moved to start 2024-01-30,
so its 72 hours cross the January/February boundary.
"""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pyarrow.parquet as pq
import pytest

from curgen.cur2_files import read_cur2_table
from curgen.focus_files import focus_parquet_files, read_focus_table
from curgen.schemas import focus_v1_4_schema

PROJECT_ROOT = Path(__file__).parent.parent
GOLDEN_SCENARIO = PROJECT_ROOT / "scenarios" / "teaching" / "cost_change_detection.yaml"

JAN = datetime(2024, 1, 1, tzinfo=UTC)
FEB = datetime(2024, 2, 1, tzinfo=UTC)
MAR = datetime(2024, 3, 1, tzinfo=UTC)


@pytest.fixture(scope="module")
def month_crossing_run(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Run the golden scenario from 2024-01-30 with FOCUS enabled.

    Returns:
        The timestamped run directory.
    """
    base = tmp_path_factory.mktemp("focus_partitions")
    source = GOLDEN_SCENARIO.read_text()
    assert 'start_date: "2024-01-01T00:00:00"' in source
    scenario = base / "month_crossing.yaml"
    scenario.write_text(
        source.replace('start_date: "2024-01-01T00:00:00"', 'start_date: "2024-01-30T00:00:00"')
    )
    output_dir = base / "out"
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
            "--focus",
        ],
        capture_output=True,
        text=True,
        cwd=PROJECT_ROOT,
    )
    assert result.returncode == 0, result.stderr
    (run_dir,) = [entry for entry in output_dir.iterdir() if entry.is_dir()]
    return run_dir


def _relpaths(run_dir: Path) -> list[str]:
    """Every file the FOCUS observer wrote, relative to the run directory."""
    return sorted(
        path.relative_to(run_dir).as_posix()
        for path in (run_dir / "focus").rglob("*")
        if path.is_file()
    )


class TestPartitionedLayout:
    """One data file per month, plus the caveat README at the top of focus/."""

    def test_run_crossing_a_month_is_split(self, month_crossing_run: Path) -> None:
        assert _relpaths(month_crossing_run) == [
            "focus/README.md",
            "focus/data/BILLING_PERIOD=2024-01/curgen-focus-v1_4.parquet",
            "focus/data/BILLING_PERIOD=2024-02/curgen-focus-v1_4.parquet",
            "focus/metadata/BILLING_PERIOD=2024-01/curgen-focus-Manifest.json",
            "focus/metadata/BILLING_PERIOD=2024-02/curgen-focus-Manifest.json",
        ]

    def test_rows_are_placed_by_charge_start_month(self, month_crossing_run: Path) -> None:
        jan_file, feb_file = focus_parquet_files(month_crossing_run)
        jan = pq.read_table(jan_file, partitioning=None)
        feb = pq.read_table(feb_file, partitioning=None)

        assert jan.num_rows > 0
        assert feb.num_rows > 0
        assert all(start < FEB for start in jan.column("ChargePeriodStart").to_pylist())
        assert all(start >= FEB for start in feb.column("ChargePeriodStart").to_pylist())
        assert set(jan.column("BillingPeriodStart").to_pylist()) == {JAN}
        assert set(jan.column("BillingPeriodEnd").to_pylist()) == {FEB}
        assert set(feb.column("BillingPeriodStart").to_pylist()) == {FEB}
        assert set(feb.column("BillingPeriodEnd").to_pylist()) == {MAR}


class TestManifest:
    """Each partition carries a manifest describing itself."""

    def test_manifest_describes_its_partition(self, month_crossing_run: Path) -> None:
        focus_dir = month_crossing_run / "focus"
        manifests = sorted((focus_dir / "metadata").glob("*/curgen-focus-Manifest.json"))
        assert len(manifests) == 2

        for month, start, end in (
            ("2024-01", "2024-01-01T00:00:00Z", "2024-02-01T00:00:00Z"),
            ("2024-02", "2024-02-01T00:00:00Z", "2024-03-01T00:00:00Z"),
        ):
            manifest = json.loads(
                (
                    focus_dir
                    / "metadata"
                    / f"BILLING_PERIOD={month}"
                    / "curgen-focus-Manifest.json"
                ).read_text()
            )
            assert manifest["exportName"] == "curgen-focus"
            assert manifest["billingPeriod"] == {"start": start, "end": end}
            (data_file,) = manifest["dataFiles"]
            assert data_file == f"data/BILLING_PERIOD={month}/curgen-focus-v1_4.parquet"
            assert (focus_dir / data_file).is_file()
            assert manifest["rowCount"] == pq.ParquetFile(focus_dir / data_file).metadata.num_rows
            assert [column["name"] for column in manifest["columns"]] == focus_v1_4_schema().names
            assert all(column["type"] for column in manifest["columns"])


class TestInvoiceIdentity:
    """InvoiceId changes per month; InvoiceDetailId is unique within one invoice."""

    def test_invoice_id_is_per_month(self, month_crossing_run: Path) -> None:
        jan_file, feb_file = focus_parquet_files(month_crossing_run)
        jan = pq.read_table(jan_file, partitioning=None)
        feb = pq.read_table(feb_file, partitioning=None)
        assert set(jan.column("InvoiceId").to_pylist()) == {"curgen-42-202401"}
        assert set(feb.column("InvoiceId").to_pylist()) == {"curgen-42-202402"}

    def test_invoice_detail_ids_are_unique_within_each_invoice(
        self, month_crossing_run: Path
    ) -> None:
        table = read_focus_table(month_crossing_run)
        by_invoice: dict[str, list[str]] = {}
        for invoice_id, detail_id in zip(
            table.column("InvoiceId").to_pylist(),
            table.column("InvoiceDetailId").to_pylist(),
            strict=True,
        ):
            assert detail_id.startswith(f"{invoice_id}-"), (invoice_id, detail_id)
            by_invoice.setdefault(invoice_id, []).append(detail_id)

        assert set(by_invoice) == {"curgen-42-202401", "curgen-42-202402"}
        for invoice_id, detail_ids in by_invoice.items():
            assert len(detail_ids) == len(set(detail_ids)), invoice_id
        # Ordinals start at 1 in each partition, so the two invoices reuse
        # numbers -- uniqueness is only required within an invoice.
        assert by_invoice["curgen-42-202401"][0] == "curgen-42-202401-00000001"


class TestReconciliation:
    """Splitting into partitions must not drop, duplicate or change any cost."""

    def test_total_rows_and_cost_agree_with_cur(self, month_crossing_run: Path) -> None:
        focus = read_focus_table(month_crossing_run).to_pylist()
        cur = read_cur2_table(month_crossing_run).to_pylist()
        assert focus
        assert len(focus) == len(cur)
        assert float(sum(row["BilledCost"] for row in focus)) == pytest.approx(
            sum(row["line_item_unblended_cost"] for row in cur), rel=1e-9
        )

    def test_partition_row_counts_sum_to_the_whole(self, month_crossing_run: Path) -> None:
        total = sum(
            pq.ParquetFile(path).metadata.num_rows
            for path in focus_parquet_files(month_crossing_run)
        )
        assert total == read_focus_table(month_crossing_run).num_rows


class TestQueryView:
    """``curgen query`` registers every partition under one ``focus`` view."""

    def test_query_counts_rows_across_partitions(self, month_crossing_run: Path) -> None:
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "curgen.cli",
                "query",
                str(month_crossing_run),
                "SELECT COUNT(*) AS n FROM focus",
            ],
            capture_output=True,
            text=True,
            cwd=PROJECT_ROOT,
        )
        assert result.returncode == 0, result.stderr
        assert str(read_focus_table(month_crossing_run).num_rows) in result.stdout
