"""CUR 2.0 is partitioned by calendar-month billing period.

Layout, mirroring the AWS CUR 2.0 export::

    cur2/data/BILLING_PERIOD=YYYY-MM/curgen-cur2-00001.zstd.parquet
    cur2/metadata/BILLING_PERIOD=YYYY-MM/curgen-cur2-Manifest.json

A row belongs to the month its usage starts in; ``bill_billing_period_*`` are
that month's bounds and ``bill_invoice_id`` is per month. Line item IDs are
per-period ordinals ``YYYY-MM-000000001`` that restart each month, so the
month prefix keeps the union of months duplicate-free.
"""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import pyarrow.parquet as pq
import pytest

from curgen.billing_interval import IntervalLedger
from curgen.cur2_files import cur2_parquet_files, read_cur2_table
from curgen.director import FluxDirector
from curgen.models import EC2Resource, ResourceState
from curgen.observers import GroundTruthObserver
from curgen.observers.cur2 import CUR2Observer, calendar_billing_periods
from curgen.pricing import PricingLoader
from curgen.scenario import (
    AccountConfig,
    CUROutputConfig,
    OutputConfig,
    ScenarioConfig,
    SimulationConfig,
    load_scenario,
)
from curgen.schemas import cur2_schema
from curgen.world import WorldState

if TYPE_CHECKING:
    from curgen.parquet_writer import ParquetCompression

ACCOUNT_ID = "123456789012"
JAN = datetime(2024, 1, 1, tzinfo=UTC)
FEB = datetime(2024, 2, 1, tzinfo=UTC)
MAR = datetime(2024, 3, 1, tzinfo=UTC)


def _run(
    tmp_path: Path,
    start: datetime,
    hours: int,
    *,
    billable: bool = True,
    compression: ParquetCompression = "zstd",
) -> Path:
    naive_start = start.replace(tzinfo=None)
    scenario = ScenarioConfig(
        company="TestCo",
        seed=42,
        simulation=SimulationConfig(
            start_date=naive_start,
            duration_hours=hours,
            accounts=[AccountConfig(id=ACCOUNT_ID, name="test", regions=["us-east-1"])],
        ),
        output=OutputConfig(cur=CUROutputConfig(compression=compression)),
    )
    world = WorldState(seed=1)
    ledger = IntervalLedger()
    if billable:
        resource = EC2Resource(
            id="i-1",
            account_id=ACCOUNT_ID,
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=naive_start,
            tags={},
            instance_type="t3.micro",
            launch_time=naive_start,
        )
        world.add_resource(resource)
        ledger.record_change(resource, naive_start)
        ledger.close_all(naive_start + timedelta(hours=hours))
    CUR2Observer(tmp_path, world, PricingLoader(), ledger, scenario).finalize()
    return tmp_path


def _relpaths(run_dir: Path) -> list[str]:
    return sorted(
        p.relative_to(run_dir).as_posix() for p in (run_dir / "cur2").rglob("*") if p.is_file()
    )


class TestCalendarBillingPeriods:
    def test_single_month(self) -> None:
        assert calendar_billing_periods(JAN, JAN + timedelta(hours=72)) == [(JAN, FEB)]

    def test_ending_exactly_at_month_end_does_not_touch_next_month(self) -> None:
        assert calendar_billing_periods(JAN, FEB) == [(JAN, FEB)]

    def test_crossing_into_next_month(self) -> None:
        assert calendar_billing_periods(FEB - timedelta(hours=4), FEB + timedelta(hours=1)) == [
            (JAN, FEB),
            (FEB, MAR),
        ]

    def test_december_rolls_over_the_year(self) -> None:
        dec = datetime(2023, 12, 1, tzinfo=UTC)
        assert calendar_billing_periods(dec, JAN + timedelta(hours=1)) == [(dec, JAN), (JAN, FEB)]


class TestPartitionedLayout:
    def test_run_crossing_a_month_is_split(self, tmp_path: Path) -> None:
        run = _run(tmp_path, FEB - timedelta(hours=4), 8)

        assert _relpaths(run) == [
            "cur2/data/BILLING_PERIOD=2024-01/curgen-cur2-00001.zstd.parquet",
            "cur2/data/BILLING_PERIOD=2024-02/curgen-cur2-00001.zstd.parquet",
            "cur2/metadata/BILLING_PERIOD=2024-01/curgen-cur2-Manifest.json",
            "cur2/metadata/BILLING_PERIOD=2024-02/curgen-cur2-Manifest.json",
        ]
        jan_file, feb_file = cur2_parquet_files(run)
        jan, feb = pq.read_table(jan_file), pq.read_table(feb_file)

        assert jan.num_rows == 4
        assert feb.num_rows == 4
        assert all(t < FEB for t in jan.column("line_item_usage_start_date").to_pylist())
        assert all(t >= FEB for t in feb.column("line_item_usage_start_date").to_pylist())
        assert set(jan.column("bill_billing_period_start_date").to_pylist()) == {JAN}
        assert set(jan.column("bill_billing_period_end_date").to_pylist()) == {FEB}
        assert set(feb.column("bill_billing_period_start_date").to_pylist()) == {FEB}
        assert set(feb.column("bill_billing_period_end_date").to_pylist()) == {MAR}
        assert set(jan.column("bill_invoice_id").to_pylist()) == {"curgen-42-202401"}
        assert set(feb.column("bill_invoice_id").to_pylist()) == {"curgen-42-202402"}

    def test_line_item_ids_restart_per_month_and_stay_unique(self, tmp_path: Path) -> None:
        table = read_cur2_table(_run(tmp_path, FEB - timedelta(hours=4), 8))
        ids = table.column("identity_line_item_id").to_pylist()
        assert ids == [f"2024-01-{i:09d}" for i in range(1, 5)] + [
            f"2024-02-{i:09d}" for i in range(1, 5)
        ]
        assert len(set(ids)) == len(ids)

    def test_run_ending_at_month_end_writes_one_partition(self, tmp_path: Path) -> None:
        run = _run(tmp_path, FEB - timedelta(hours=4), 4)
        assert [p.parent.name for p in cur2_parquet_files(run)] == ["BILLING_PERIOD=2024-01"]
        assert read_cur2_table(run).num_rows == 4

    def test_empty_run_writes_a_schema_only_file(self, tmp_path: Path) -> None:
        run = _run(tmp_path, JAN, 4, billable=False)
        (data_file,) = cur2_parquet_files(run)
        assert data_file.parent.name == "BILLING_PERIOD=2024-01"
        table = pq.read_table(data_file, partitioning=None)
        assert table.num_rows == 0
        assert table.schema.names == cur2_schema().names


class TestManifest:
    def test_manifest_describes_its_partition(self, tmp_path: Path) -> None:
        run = _run(tmp_path, FEB - timedelta(hours=4), 8)
        cur2_dir = run / "cur2"

        for month, start, end in (
            ("2024-01", "2024-01-01T00:00:00Z", "2024-02-01T00:00:00Z"),
            ("2024-02", "2024-02-01T00:00:00Z", "2024-03-01T00:00:00Z"),
        ):
            manifest = json.loads(
                (
                    cur2_dir / "metadata" / f"BILLING_PERIOD={month}" / "curgen-cur2-Manifest.json"
                ).read_text()
            )
            assert manifest["exportName"] == "curgen-cur2"
            assert manifest["billingPeriod"] == {"start": start, "end": end}
            (data_file,) = manifest["dataFiles"]
            assert (cur2_dir / data_file).is_file()
            assert manifest["rowCount"] == pq.ParquetFile(cur2_dir / data_file).metadata.num_rows
            assert [c["name"] for c in manifest["columns"]] == cur2_schema().names


class TestChosenCompression:
    """``output.cur.compression`` reaches the writer and the data-file name."""

    def test_snappy_is_written_and_named(self, tmp_path: Path) -> None:
        run = _run(tmp_path / "snappy", JAN, 4, compression="snappy")
        (data_file,) = cur2_parquet_files(run)
        assert data_file.relative_to(run).as_posix() == (
            "cur2/data/BILLING_PERIOD=2024-01/curgen-cur2-00001.snappy.parquet"
        )

        manifest = json.loads(
            (
                run / "cur2" / "metadata" / "BILLING_PERIOD=2024-01" / "curgen-cur2-Manifest.json"
            ).read_text()
        )
        assert manifest["dataFiles"] == [
            "data/BILLING_PERIOD=2024-01/curgen-cur2-00001.snappy.parquet"
        ]

        metadata = pq.ParquetFile(data_file).metadata
        codecs = {metadata.row_group(0).column(i).compression for i in range(metadata.num_columns)}
        assert codecs == {"SNAPPY"}

    def test_snappy_matches_the_zstd_run(self, tmp_path: Path) -> None:
        zstd = _run(tmp_path / "zstd", JAN, 4)
        snappy = _run(tmp_path / "snappy", JAN, 4, compression="snappy")
        (zstd_file,) = cur2_parquet_files(zstd)
        (snappy_file,) = cur2_parquet_files(snappy)

        zstd_table = pq.read_table(zstd_file, partitioning=None)
        snappy_table = pq.read_table(snappy_file, partitioning=None)
        assert snappy_table.num_rows == zstd_table.num_rows == 4
        for column in ("line_item_blended_cost", "line_item_unblended_cost"):
            assert snappy_table.column(column).to_pylist() == pytest.approx(
                zstd_table.column(column).to_pylist()
            )


GOLDEN_SCENARIO = (
    Path(__file__).parent.parent / "scenarios" / "teaching" / "cost_change_detection.yaml"
)


class TestMonthCrossingRunReconciles:
    """The golden scenario moved to start 2024-01-30 so its 72 hours cross into February.

    Every hour's CUR cost, read from whichever month's file holds it, must
    equal ground truth's checkpoint for that hour: splitting by month must not
    drop, duplicate or shift an hour.
    """

    def test_every_hour_matches_ground_truth_across_the_split(self, tmp_path: Path) -> None:
        scenario = load_scenario(str(GOLDEN_SCENARIO))
        scenario.simulation.start_date = datetime(2024, 1, 30)
        director = FluxDirector(scenario=scenario, output_dir=tmp_path)
        director.add_observer(
            CUR2Observer(
                tmp_path,
                director.world,
                director.pricing_loader,
                director.interval_ledger,
                scenario,
            )
        )
        director.add_observer(
            GroundTruthObserver(tmp_path, director.world, director.pricing_loader)
        )
        director.run()

        files = cur2_parquet_files(tmp_path)
        assert [f.parent.name for f in files] == [
            "BILLING_PERIOD=2024-01",
            "BILLING_PERIOD=2024-02",
        ]
        assert all(pq.ParquetFile(f).metadata.num_rows > 0 for f in files)

        cur_by_hour: dict[datetime, float] = defaultdict(float)
        table = read_cur2_table(
            tmp_path, columns=["line_item_usage_start_date", "line_item_unblended_cost"]
        )
        for start, cost in zip(
            table.column("line_item_usage_start_date").to_pylist(),
            table.column("line_item_unblended_cost").to_pylist(),
            strict=True,
        ):
            cur_by_hour[start.replace(tzinfo=None)] += cost

        checkpoints = {
            datetime.fromisoformat(record["timestamp"].rstrip("Z")): record["total_expected_cost"]
            for path in sorted((tmp_path / "ground_truth").glob("*.jsonl"))
            for record in map(json.loads, path.read_text().splitlines())
            if record.get("event_type") == "hourly_checkpoint"
        }
        assert len(checkpoints) == 72
        mismatched = {
            hour: (cur_by_hour.get(hour, 0.0), gt)
            for hour, gt in checkpoints.items()
            if abs(cur_by_hour.get(hour, 0.0) - gt) > 1e-6
        }
        assert not mismatched, sorted(mismatched.items())[:5]
