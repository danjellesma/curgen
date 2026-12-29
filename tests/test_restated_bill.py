"""Opt-in restated-bill CUR 2.0 output (``output.cur.restated_bill``).

A restated bill writes several dated executions of each billing period, in the layout of
AWS's "create new" exports::

    cur2/data/BILLING_PERIOD=YYYY-MM/<YYYYMMDDTHHMMSSZ>-<execution_id>/<file>
    cur2/metadata/BILLING_PERIOD=YYYY-MM/<YYYYMMDDTHHMMSSZ>-<execution_id>/<manifest>
    cur2/metadata/BILLING_PERIOD=YYYY-MM/<manifest>  # points at the final execution

An execution holds only the rows visible at its time: usage once its end plus the product's
lag has passed, and credits, refunds, tax and support from the close of the period. Only the
final execution is invoiced, and it is exactly the bill the run writes without the option.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from pydantic import ValidationError

from curgen.billing_periods import invoice_id_for
from curgen.cur2_files import cur2_parquet_files, read_cur2_table
from curgen.parquet_writer import ParquetWriteSettings
from curgen.restated_bill import (
    CUR2_BUCKET_URI,
    RestatedSnapshot,
    data_file_uri,
    execution_id,
    execution_uuid,
    export_arn,
    filter_snapshot_table,
    manifest_columns,
    snapshot_schedule,
    write_restated_versions,
)
from curgen.scenario import RestatedBillConfig
from curgen.schemas import cur2_schema
from tests.cli_helpers import read_manifest, run_cli, simulate, write_scenario

ACCOUNT = "123456789012"
JAN = datetime(2024, 1, 1, tzinfo=UTC)
FEB = datetime(2024, 2, 1, tzinfo=UTC)
MAR = datetime(2024, 3, 1, tzinfo=UTC)
SEED = 11
DATA_FILE = "curgen-cur2-00001.zstd.parquet"
MANIFEST_FILE = "curgen-cur2-Manifest.json"
MANIFEST_KEYS = {
    "executionId",
    "exportArn",
    "columns",
    "dataFiles",
    "additionalOutputFiles",
    "additionalInfo",
}

#: Four days across a month end, with every kind of period-tail row.
SCENARIO: dict[str, Any] = {
    "scenario_name": "Restated bill",
    "company": "Test Corp",
    "seed": SEED,
    "simulation": {
        "start_date": "2024-01-30T06:00:00",
        "duration_hours": 96,
        "accounts": [{"id": ACCOUNT, "name": "test", "regions": ["us-east-1"]}],
    },
    "baseline": {
        "resources": [
            {"service": "ec2", "count": 1, "instance_type": "t3.micro", "state": "running"}
        ]
    },
    "scripted_events": [
        {"hour": 0, "action": "create_s3_buckets", "count": 1},
        {
            "hour": 1,
            "action": "update_s3_bucket_storage",
            "count": 1,
            "selector": "all",
            "storage_gb": 500,
        },
    ],
    "credits": [
        {
            "name": "credit",
            "amount": "5.00",
            "start": "2024-01-30",
            "expires": "2024-02-02",
            "product_codes": ["AmazonEC2"],
        }
    ],
    "refunds": [
        {
            "name": "refund",
            "amount": "0.40",
            "date": "2024-01-31",
            "account_id": ACCOUNT,
            "product_code": "AmazonEC2",
        }
    ],
    "tax": [{"tax_type": "USSalesTax", "rate": "0.08"}],
    "support": {"plan": "developer"},
}
RESTATED: dict[str, Any] = {
    "enabled": True,
    "snapshot_interval_hours": 48,
    "late_arrival_lag_hours": 6,
    "service_lag_hours": {"AmazonS3": 1, "AmazonEC2": 9},
    "post_close_days": 3,
}

#: Every execution of SCENARIO, by period: the close is the month end or the end of the run.
EXECUTIONS: dict[str, list[datetime]] = {
    "2024-01": [FEB, datetime(2024, 2, 4, tzinfo=UTC)],
    "2024-02": [
        datetime(2024, 2, 3, tzinfo=UTC),
        datetime(2024, 2, 3, 6, tzinfo=UTC),
        datetime(2024, 2, 6, 6, tzinfo=UTC),
    ],
}
CLOSE = {"2024-01": FEB, "2024-02": datetime(2024, 2, 3, 6, tzinfo=UTC)}


def _run(directory: Path, cur: dict[str, Any], *flags: str) -> Path:
    scenario = write_scenario(directory / "scenario.yaml", SCENARIO, output={"cur": cur})
    return simulate(scenario, directory / "out", *flags)


@pytest.fixture(scope="module", params=[False, True], ids=["hourly", "daily"])
def runs(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> tuple[Path, Path]:
    """The same scenario with and without restatements, at hourly and at daily grain."""
    cur = {"aggregation_enabled": request.param, "hourly_window_days": 1}
    restated = _run(tmp_path_factory.mktemp("restated"), {**cur, "restated_bill": RESTATED})
    return restated, _run(tmp_path_factory.mktemp("default"), cur)


def _read(path: Path) -> pa.Table:
    return pq.read_table(path, partitioning=None)


def _is_tail(row: dict[str, Any]) -> bool:
    return row["line_item_line_item_type"] in {"Credit", "Refund", "Tax"} or row[
        "line_item_product_code"
    ].startswith("AWSSupport")


class TestConfig:
    @pytest.mark.parametrize(
        ("field", "low", "high"),
        [
            ("snapshot_interval_hours", 1, 744),
            ("late_arrival_lag_hours", 0, 8760),
            ("post_close_days", 0, 14),
        ],
    )
    def test_bounds(self, field: str, low: int, high: int) -> None:
        for value in (low, high):
            assert getattr(RestatedBillConfig(**{field: value}), field) == value
        for value in (low - 1, high + 1):
            with pytest.raises(ValidationError, match=field):
                RestatedBillConfig(**{field: value})

    def test_service_lag_bounds(self) -> None:
        lags = {"AmazonS3": 0, "AmazonEC2": 8760}
        assert RestatedBillConfig(service_lag_hours=lags).service_lag_hours == lags
        for value in (-1, 8761):
            with pytest.raises(ValidationError, match="service_lag_hours"):
                RestatedBillConfig(service_lag_hours={"AmazonS3": value})

    def test_unknown_key_rejected(self) -> None:
        with pytest.raises(ValidationError, match="unknown_knob"):
            RestatedBillConfig.model_validate({"unknown_knob": 3})

    @pytest.mark.parametrize("flag", ["--restated-bill", "--no-restated-bill"])
    def test_flag_overrides_enabled_and_keeps_the_other_settings(
        self, tmp_path: Path, flag: str
    ) -> None:
        wanted = flag == "--restated-bill"
        run_dir = _run(tmp_path, {"restated_bill": {**RESTATED, "enabled": not wanted}}, flag)
        recorded = read_manifest(run_dir)["output"]["cur"].get("restated_bill")
        assert recorded == (RESTATED if wanted else None)
        executions = list((run_dir / "cur2" / "data").glob("*/*/*.parquet"))
        assert len(executions) == (5 if wanted else 0)


class TestSchedule:
    """Executions run every interval, at the close, and once more when invoiced."""

    @pytest.mark.parametrize(
        ("period", "sim", "post_close_days", "expected"),
        [
            pytest.param(
                (JAN, FEB),
                (JAN, FEB),
                3,
                [JAN + timedelta(days=n) for n in range(1, 32)] + [FEB + timedelta(days=3)],
                id="full-month",
            ),
            pytest.param(
                (JAN, FEB),
                (datetime(2024, 1, 29, 6, tzinfo=UTC), MAR),
                3,
                [datetime(2024, 1, day, 6, tzinfo=UTC) for day in (30, 31)]
                + [FEB, FEB + timedelta(days=3)],
                id="starts-with-the-run",
            ),
            pytest.param(
                (FEB, MAR),
                (JAN, datetime(2024, 2, 3, 6, tzinfo=UTC)),
                1,
                [datetime(2024, 2, day, tzinfo=UTC) for day in (2, 3)]
                + [datetime(2024, 2, day, 6, tzinfo=UTC) for day in (3, 4)],
                id="closes-with-the-run",
            ),
            pytest.param(
                (datetime(2024, 1, 1), datetime(2024, 2, 1)),
                (datetime(2024, 1, 30), datetime(2024, 2, 1)),
                0,
                [datetime(2024, 1, 31, tzinfo=UTC), FEB],
                id="invoiced-at-close-and-naive-means-utc",
            ),
        ],
    )
    def test_execution_times(
        self,
        period: tuple[datetime, datetime],
        sim: tuple[datetime, datetime],
        post_close_days: int,
        expected: list[datetime],
    ) -> None:
        schedule = snapshot_schedule(
            period,
            sim_start=sim[0],
            sim_end=sim[1],
            seed=42,
            interval_hours=24,
            post_close_days=post_close_days,
        )
        last = len(expected) - 1
        assert [(s.index, s.time, s.final, s.invoiced) for s in schedule] == [
            (index, time, index == last, index == last) for index, time in enumerate(expected)
        ]
        assert [s.execution_id for s in schedule] == [
            execution_id(42, period[0], index) for index in range(len(expected))
        ]

    def test_non_positive_interval_is_rejected(self) -> None:
        """It would never reach the end of the period."""
        with pytest.raises(ValueError, match="interval_hours must be positive"):
            snapshot_schedule(
                (JAN, FEB), sim_start=JAN, sim_end=FEB, seed=1, interval_hours=0, post_close_days=0
            )

    def test_execution_id_is_a_stable_hash_of_seed_month_and_index(self) -> None:
        """Folder names must not change between processes or releases."""
        assert execution_id(42, JAN, 0) == hashlib.sha256(b"42:2024-01:0").hexdigest()[:8]


ROW_SCHEMA = pa.schema(
    [
        pa.field("line_item_usage_end_date", pa.timestamp("us", tz="UTC")),
        pa.field("line_item_product_code", pa.string()),
        pa.field("bill_invoice_id", pa.string()),
        pa.field("identity_line_item_id", pa.string()),
    ]
)


def _rows(*rows: tuple[str, datetime, str | None]) -> pa.Table:
    """Invoiced rows from (id, usage end, product code)."""
    return pa.Table.from_pylist(
        [
            {
                "line_item_usage_end_date": end,
                "line_item_product_code": product,
                "bill_invoice_id": "inv-1",
                "identity_line_item_id": row_id,
            }
            for row_id, end, product in rows
        ],
        schema=ROW_SCHEMA,
    )


def _visible(table: pa.Table, at: datetime, *, tail_start_row: int | None = None) -> list[str]:
    filtered = filter_snapshot_table(
        table,
        snapshot_time=at,
        close_time=FEB,
        tail_start_row=tail_start_row,
        late_arrival_lag_hours=6,
        service_lag_hours={"AmazonS3": 1},
    )
    ids: list[str] = filtered.column("identity_line_item_id").to_pylist()
    return ids


class TestVisibility:
    def test_usage_appears_once_its_product_lag_has_passed(self) -> None:
        """A row without a product code takes the default lag."""
        end = datetime(2024, 1, 10, 12, tzinfo=UTC)
        table = _rows(("ec2", end, "AmazonEC2"), ("s3", end, "AmazonS3"), ("none", end, None))
        tick = timedelta(microseconds=1)
        assert _visible(table, end + timedelta(hours=1) - tick) == []
        assert _visible(table, end + timedelta(hours=1)) == ["s3"]
        assert _visible(table, end + timedelta(hours=6) - tick) == ["s3"]
        assert _visible(table, end + timedelta(hours=6)) == ["ec2", "s3", "none"]

    def test_tail_rows_appear_at_the_close_whatever_their_date(self) -> None:
        table = _rows(
            ("usage", FEB - timedelta(days=2), "AmazonEC2"),
            ("late-usage", FEB - timedelta(hours=4), "AmazonEC2"),
            ("early-tail", FEB - timedelta(days=2), "AmazonEC2"),
            ("late-tail", FEB, "AmazonEC2"),
        )
        tails = ["early-tail", "late-tail"]
        assert _visible(table, FEB - timedelta(hours=1), tail_start_row=2) == ["usage"]
        assert _visible(table, FEB, tail_start_row=2) == ["usage", *tails]
        assert _visible(table, FEB + timedelta(hours=2), tail_start_row=2) == [
            "usage",
            "late-usage",
            *tails,
        ]


class TestWriter:
    """Executions are filtered from the final file in batches, so batch edges must not show."""

    def _write(
        self, cur2: Path, table: pa.Table, schedule: Sequence[RestatedSnapshot], tail: int
    ) -> list[Path]:
        final = cur2 / "data" / "BILLING_PERIOD=2024-01" / "final" / DATA_FILE
        final.parent.mkdir(parents=True)
        pq.write_table(table, final)
        write_restated_versions(
            cur2,
            (JAN, FEB),
            FEB,
            SEED,
            final,
            table.num_rows,
            ROW_SCHEMA,
            tail,
            schedule,
            late_arrival_lag_hours=6,
            service_lag_hours={},
            settings=ParquetWriteSettings(row_group_size=30_000),
            payer_account_id=ACCOUNT,
        )
        return sorted(p for p in (cur2 / "data").glob("*/*/*.parquet") if p != final)

    def test_large_periods_keep_every_visible_row_in_order(self, tmp_path: Path) -> None:
        """140,000 rows span three read batches; the tail starts inside the last one."""
        count, tail = 140_000, 135_000
        hidden = {5, 65_535, 65_536, 131_072}
        table = _rows(
            *(
                (str(n), FEB if n in hidden else JAN + timedelta(hours=1), "AmazonEC2")
                for n in range(count)
            )
        )
        batches = [b.num_rows for b in table.to_batches(max_chunksize=65_536)]
        assert len(batches) == 3
        schedule = snapshot_schedule(
            (JAN, FEB), sim_start=JAN, sim_end=FEB, seed=SEED, interval_hours=360, post_close_days=3
        )

        before, middle, close = self._write(tmp_path, table, schedule, tail)

        usage = [str(n) for n in range(tail) if n not in hidden]
        assert _read(before).column("identity_line_item_id").to_pylist() == usage
        assert _read(middle).column("identity_line_item_id").to_pylist() == usage
        everything = usage + [str(n) for n in range(tail, count)]
        assert _read(close).column("identity_line_item_id").to_pylist() == everything
        metadata = pq.ParquetFile(close).metadata
        groups = [metadata.row_group(n).num_rows for n in range(metadata.num_row_groups)]
        assert groups == [30_000] * 4 + [len(everything) - 120_000]
        manifest = tmp_path / "metadata" / close.parent.relative_to(tmp_path / "data")
        assert json.loads((manifest / MANIFEST_FILE).read_text())["additionalInfo"][
            "rowCount"
        ] == len(everything)

    def test_execution_before_any_row_is_visible_is_an_empty_file(self, tmp_path: Path) -> None:
        """AWS delivers an empty report; a missing file would break readers of the manifest."""
        schedule = snapshot_schedule(
            (JAN, FEB), sim_start=JAN, sim_end=FEB, seed=SEED, interval_hours=700, post_close_days=0
        )
        table = _rows(("late", FEB, "AmazonEC2"))
        (early,) = self._write(tmp_path, table, schedule, tail=1)
        assert _read(early).num_rows == 0
        assert _read(early).schema.names == ROW_SCHEMA.names

    def test_schedule_without_a_final_execution_is_rejected(self, tmp_path: Path) -> None:
        schedule = snapshot_schedule(
            (JAN, FEB), sim_start=JAN, sim_end=FEB, seed=SEED, interval_hours=700, post_close_days=3
        )
        with pytest.raises(ValueError, match="must be the final one"):
            self._write(tmp_path, _rows(("a", JAN, "AmazonEC2")), schedule[:-1], tail=1)


class TestRestatedRun:
    def test_every_execution_holds_exactly_the_rows_visible_at_its_time(
        self, runs: tuple[Path, Path]
    ) -> None:
        """Checked against the finished bill, with the visibility rule applied to each row."""
        restated, default = runs
        partial = 0
        for month, times in EXECUTIONS.items():
            partition = f"BILLING_PERIOD={month}"
            bill = _read(default / "cur2" / "data" / partition / DATA_FILE).to_pylist()
            assert any(_is_tail(row) for row in bill)
            assert {"AmazonEC2", "AmazonS3"} <= {row["line_item_product_code"] for row in bill}
            start = datetime.fromisoformat(f"{month}-01T00:00:00+00:00")
            folders = [
                f"{time:%Y%m%dT%H%M%SZ}-{execution_id(SEED, start, index)}"
                for index, time in enumerate(times)
            ]
            data = restated / "cur2" / "data" / partition
            assert sorted(path.name for path in data.iterdir()) == folders

            for time, folder in zip(times[:-1], folders[:-1], strict=True):
                expected = []
                for row in bill:
                    lag = RESTATED["service_lag_hours"].get(row["line_item_product_code"], 6)
                    arrival = row["line_item_usage_end_date"].replace(tzinfo=UTC) + timedelta(
                        hours=lag
                    )
                    if time >= (CLOSE[month] if _is_tail(row) else arrival):
                        expected.append({**row, "bill_invoice_id": None})
                assert _read(data / folder / DATA_FILE).to_pylist() == expected
                partial += 0 < len(expected) < len(bill)
            assert _read(data / folders[-1] / DATA_FILE).to_pylist() == bill
            expected_invoices = {invoice_id_for(SEED, start)}
            if any(row["line_item_line_item_type"] == "Refund" for row in bill):
                expected_invoices.add(invoice_id_for(SEED, start, bill_type="Refund"))
            assert {row["bill_invoice_id"] for row in bill} == expected_invoices
        assert partial, "no execution held only part of the bill"

    def test_manifests_describe_their_execution_and_the_latest_is_the_final_one(
        self, runs: tuple[Path, Path]
    ) -> None:
        cur2 = runs[0] / "cur2"
        columns = manifest_columns(cur2_schema())
        for month, times in EXECUTIONS.items():
            start = datetime.fromisoformat(f"{month}-01T00:00:00+00:00")
            metadata = cur2 / "metadata" / f"BILLING_PERIOD={month}"
            folders = sorted(path for path in metadata.iterdir() if path.is_dir())
            for index, (time, folder) in enumerate(zip(times, folders, strict=True)):
                data_file = cur2 / "data" / metadata.name / folder.name / DATA_FILE
                final = time == times[-1]
                manifest = json.loads((folder / MANIFEST_FILE).read_text())
                assert manifest == {
                    "executionId": execution_uuid(SEED, start, snapshot_index=index),
                    "exportArn": export_arn(SEED, ACCOUNT),
                    "columns": columns,
                    "dataFiles": [data_file_uri(data_file.relative_to(cur2).as_posix())],
                    "additionalOutputFiles": [],
                    "additionalInfo": {"rowCount": _read(data_file).num_rows},
                    "snapshotTime": f"{time:%Y-%m-%dT%H:%M:%SZ}",
                    "final": final,
                    "invoiced": final,
                }
                assert manifest["dataFiles"] == [
                    f"{CUR2_BUCKET_URI}/{data_file.relative_to(cur2).as_posix()}"
                ]
            latest = (metadata / MANIFEST_FILE).read_bytes()
            assert latest == (folders[-1] / MANIFEST_FILE).read_bytes()

    def test_readers_see_only_the_final_bill(self, runs: tuple[Path, Path]) -> None:
        """Summing every execution would bill the same usage several times over."""
        restated, default = runs
        assert read_cur2_table(restated).equals(read_cur2_table(default))
        # Rounded: DuckDB sums floats across threads, so the last digits vary between runs.
        sql = "SELECT COUNT(*), ROUND(SUM(line_item_unblended_cost), 6) FROM cur2"
        answers = [run_cli("query", run_dir, sql) for run_dir in runs]
        assert answers[0].code == 0, answers[0].err
        assert answers[0] == answers[1]

    def test_off_by_default_with_the_plain_layout(self, runs: tuple[Path, Path]) -> None:
        default = runs[1]
        cur2 = default / "cur2"
        assert sorted(p.relative_to(cur2).as_posix() for p in cur2.rglob("*") if p.is_file()) == [
            f"{kind}/BILLING_PERIOD={month}/{name}"
            for kind, name in (("data", DATA_FILE), ("metadata", MANIFEST_FILE))
            for month in EXECUTIONS
        ]
        for path in cur2.glob(f"metadata/*/{MANIFEST_FILE}"):
            assert set(json.loads(path.read_text())) == MANIFEST_KEYS
        assert "restated_bill" not in read_manifest(default)["output"]["cur"]


def test_worker_count_does_not_change_the_output(tmp_path: Path) -> None:
    outputs = []
    for jobs in ("1", "4"):
        directory = tmp_path / jobs
        directory.mkdir()
        cur2 = _run(directory, {"restated_bill": RESTATED}, "--jobs", jobs) / "cur2"
        outputs.append(
            {str(p.relative_to(cur2)): p.read_bytes() for p in cur2.rglob("*") if p.is_file()}
        )
    assert outputs[0] == outputs[1]
    assert sum(name.endswith(".parquet") for name in outputs[0]) == 5


def test_daily_granularity_composes_with_restatement(tmp_path: Path) -> None:
    """Daily rows are filtered by their daily end and the final execution equals plain daily."""
    restated_dir = tmp_path / "restated"
    plain_dir = tmp_path / "plain"
    restated_dir.mkdir()
    plain_dir.mkdir()
    restated = _run(restated_dir, {"granularity": "daily", "restated_bill": RESTATED})
    plain = _run(plain_dir, {"granularity": "daily"})
    assert read_cur2_table(restated).equals(read_cur2_table(plain))
    executions = sorted((restated / "cur2" / "data").glob("*/*/*.parquet"))
    assert len(executions) == 5
    for path in executions:
        rows = _read(path).to_pylist()
        assert rows
        for row in rows:
            if row["line_item_line_item_type"] in {
                "Usage",
                "DiscountedUsage",
                "SavingsPlanCoveredUsage",
                "SavingsPlanNegation",
                "SavingsPlanRecurringFee",
            } and not row["line_item_product_code"].startswith("AWSSupport"):
                start = row["line_item_usage_start_date"]
                end = row["line_item_usage_end_date"]
                assert start.date() == (end - timedelta(microseconds=1)).date()


class TestFileSelection:
    """``cur2_parquet_files`` follows the manifests, and never adds up executions."""

    def _layout(
        self, run_dir: Path, files: Sequence[str], manifests: dict[str, object]
    ) -> list[str]:
        cur2 = run_dir / "cur2"
        for name in files:
            (cur2 / name).parent.mkdir(parents=True, exist_ok=True)
            (cur2 / name).touch()
        for folder, data_files in manifests.items():
            path = cur2 / "metadata" / folder / MANIFEST_FILE
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"dataFiles": data_files}))
        return [path.relative_to(cur2).as_posix() for path in cur2_parquet_files(run_dir)]

    @pytest.mark.parametrize(
        ("files", "manifests", "chosen"),
        [
            pytest.param(
                [
                    "data/BILLING_PERIOD=2024-01/new/a.parquet",
                    "data/BILLING_PERIOD=2024-01/new/b.parquet",
                    "data/BILLING_PERIOD=2024-01/old/a.parquet",
                    "data/BILLING_PERIOD=2024-01/stray.parquet",
                    "data/BILLING_PERIOD=2024-02/new/a.parquet",
                ],
                {
                    "BILLING_PERIOD=2024-01": [
                        "data/BILLING_PERIOD=2024-01/new/b.parquet",
                        "data/BILLING_PERIOD=2024-01/new/a.parquet",
                    ],
                    "BILLING_PERIOD=2024-01/old": ["data/BILLING_PERIOD=2024-01/old/a.parquet"],
                    "BILLING_PERIOD=2024-02": ["data/BILLING_PERIOD=2024-02/new/a.parquet"],
                },
                [
                    "data/BILLING_PERIOD=2024-01/new/b.parquet",
                    "data/BILLING_PERIOD=2024-01/new/a.parquet",
                    "data/BILLING_PERIOD=2024-02/new/a.parquet",
                ],
                id="latest-executions-in-manifest-order",
            ),
            pytest.param(
                [
                    "data/BILLING_PERIOD=2024-01/chosen.parquet",
                    "data/BILLING_PERIOD=2024-01/other.parquet",
                    "data/BILLING_PERIOD=2024-02/unlisted.parquet",
                ],
                {"BILLING_PERIOD=2024-01": ["data/BILLING_PERIOD=2024-01/chosen.parquet"]},
                [
                    "data/BILLING_PERIOD=2024-01/chosen.parquet",
                    "data/BILLING_PERIOD=2024-02/unlisted.parquet",
                ],
                id="plain-period-without-a-manifest-is-globbed",
            ),
            pytest.param(
                ["custom/chosen.parquet", "other/other.parquet"],
                {"BILLING_PERIOD=2024-01": ["custom/chosen.parquet"]},
                ["custom/chosen.parquet"],
                id="unpartitioned-data",
            ),
        ],
    )
    def test_selection(
        self, tmp_path: Path, files: list[str], manifests: dict[str, object], chosen: list[str]
    ) -> None:
        assert self._layout(tmp_path, files, manifests) == chosen

    @pytest.mark.parametrize(
        ("manifests", "error"),
        [
            ({"BILLING_PERIOD=2024-01/old": []}, "latest manifest missing for BILLING_PERIOD=2024"),
            ({"BILLING_PERIOD=2024-01": "not-a-list"}, "non-list dataFiles"),
            ({"BILLING_PERIOD=2024-01": [123]}, "non-string data file entry"),
        ],
    )
    def test_unusable_manifests_are_errors(
        self, tmp_path: Path, manifests: dict[str, object], error: str
    ) -> None:
        """An interrupted run must not be read as every execution at once."""
        with pytest.raises(ValueError, match=error):
            self._layout(tmp_path, ["data/BILLING_PERIOD=2024-01/old/a.parquet"], manifests)
