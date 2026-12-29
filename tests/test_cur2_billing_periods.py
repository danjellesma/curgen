"""CUR 2.0 is partitioned by calendar-month billing period.

Layout, mirroring the AWS CUR 2.0 export::

    cur2/data/BILLING_PERIOD=YYYY-MM/curgen-cur2-00001.zstd.parquet
    cur2/metadata/BILLING_PERIOD=YYYY-MM/curgen-cur2-Manifest.json

A row belongs to the month its usage starts in; ``bill_billing_period_*`` are
that month's bounds and ``bill_invoice_id`` is per month. Line item IDs are
stable 52-character base32 SHA-256 hashes of the charge identity, so the same
charge keeps its ID across periods while ``(identity_line_item_id,
identity_time_interval)`` stays unique per row within a period.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import pyarrow.parquet as pq
import pytest

from curgen.billing_interval import IntervalLedger
from curgen.billing_periods import invoice_id_for
from curgen.cur2_files import cur2_parquet_files, read_cur2_table
from curgen.director import FluxDirector
from curgen.models import EC2Resource, ResourceState
from curgen.observers import GroundTruthObserver
from curgen.observers.cur2 import CUR2Observer
from curgen.pricing import PricingLoader
from curgen.restated_bill import (
    CUR2_BUCKET_URI,
    execution_uuid,
    export_arn,
    manifest_columns,
)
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
JAN_NAIVE = JAN.replace(tzinfo=None)
FEB_NAIVE = FEB.replace(tzinfo=None)
MAR_NAIVE = MAR.replace(tzinfo=None)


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
        assert all(t < FEB_NAIVE for t in jan.column("line_item_usage_start_date").to_pylist())
        assert all(t >= FEB_NAIVE for t in feb.column("line_item_usage_start_date").to_pylist())
        assert set(jan.column("bill_billing_period_start_date").to_pylist()) == {JAN_NAIVE}
        assert set(jan.column("bill_billing_period_end_date").to_pylist()) == {FEB_NAIVE}
        assert set(feb.column("bill_billing_period_start_date").to_pylist()) == {FEB_NAIVE}
        assert set(feb.column("bill_billing_period_end_date").to_pylist()) == {MAR_NAIVE}
        assert set(jan.column("bill_invoice_id").to_pylist()) == {invoice_id_for(42, JAN)}
        assert set(feb.column("bill_invoice_id").to_pylist()) == {invoice_id_for(42, FEB)}
        assert invoice_id_for(42, JAN) != invoice_id_for(42, FEB)

    def test_line_item_ids_stay_stable_across_months_and_unique(self, tmp_path: Path) -> None:
        run = _run(tmp_path, FEB - timedelta(hours=4), 8)
        table = read_cur2_table(run)
        ids = table.column("identity_line_item_id").to_pylist()
        intervals = table.column("identity_time_interval").to_pylist()
        assert len(ids) == 8
        assert all(re.fullmatch(r"[a-z2-7]{52}", line_id) for line_id in ids)
        assert len(set(ids)) == 1
        assert len(set(zip(ids, intervals, strict=True))) == 8
        jan_file, feb_file = cur2_parquet_files(run)
        jan_ids = set(pq.read_table(jan_file).column("identity_line_item_id").to_pylist())
        feb_ids = set(pq.read_table(feb_file).column("identity_line_item_id").to_pylist())
        assert jan_ids == feb_ids == set(ids)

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
        assert table.schema.equals(cur2_schema(), check_metadata=False)


class TestManifest:
    def test_manifest_describes_its_partition(self, tmp_path: Path) -> None:
        run = _run(tmp_path, FEB - timedelta(hours=4), 8)
        cur2_dir = run / "cur2"

        schema = cur2_schema()
        for month, month_start in (("2024-01", JAN), ("2024-02", FEB)):
            manifest = json.loads(
                (
                    cur2_dir / "metadata" / f"BILLING_PERIOD={month}" / "curgen-cur2-Manifest.json"
                ).read_text()
            )
            relative = f"data/BILLING_PERIOD={month}/curgen-cur2-00001.zstd.parquet"
            row_count = pq.ParquetFile(cur2_dir / relative).metadata.num_rows
            assert manifest == {
                "executionId": execution_uuid(42, month_start),
                "exportArn": export_arn(42, ACCOUNT_ID),
                "columns": manifest_columns(schema),
                "dataFiles": [f"{CUR2_BUCKET_URI}/{relative}"],
                "additionalOutputFiles": [],
                "additionalInfo": {"rowCount": row_count},
            }
            assert set(manifest) == {
                "executionId",
                "exportArn",
                "columns",
                "dataFiles",
                "additionalOutputFiles",
                "additionalInfo",
            }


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
            f"{CUR2_BUCKET_URI}/data/BILLING_PERIOD=2024-01/curgen-cur2-00001.snappy.parquet"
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
