"""Opt-in restated-bill CUR 2.0 output (``output.cur.restated_bill``).

A restated bill writes dated restatement executions of each billing period in
the AWS "create new" layout::

    cur2/data/BILLING_PERIOD=YYYY-MM/<YYYYMMDDTHHMMSSZ>-<execution_id>/<file>
    cur2/metadata/BILLING_PERIOD=YYYY-MM/<YYYYMMDDTHHMMSSZ>-<execution_id>/curgen-cur2-Manifest.json
    cur2/metadata/BILLING_PERIOD=YYYY-MM/curgen-cur2-Manifest.json  # latest pointer

Each snapshot contains only rows visible at its snapshot time: usage rows after
their end + per-product lag, and period-tail rows (credits, refunds, tax and
support) only from the close snapshot onward. Non-final snapshots carry a null
``bill_invoice_id``; the final snapshot is byte-for-byte the default run's
table. The feature is off by default, in which case the old layout and manifest
bytes are unchanged.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from pydantic import ValidationError

from curgen.billing_periods import calendar_billing_periods, invoice_id_for
from curgen.cli import build_parser, run_simulation
from curgen.cur2_files import cur2_parquet_files, read_cur2_table
from curgen.director import FluxDirector
from curgen.observers.cur2 import CUR2Observer
from curgen.restated_bill import (
    RestatedSnapshot,
    execution_id,
    filter_snapshot_table,
    latest_manifest_path,
    snapshot_data_path,
    snapshot_manifest_path,
    snapshot_schedule,
)
from curgen.scenario import (
    CUROutputConfig,
    RestatedBillConfig,
    load_scenario,
)
from curgen.schemas import cur2_schema

PROJECT_ROOT = Path(__file__).parent.parent
ACCOUNT_ID = "123456789012"
JAN = datetime(2024, 1, 1, tzinfo=UTC)
FEB = datetime(2024, 2, 1, tzinfo=UTC)
MAR = datetime(2024, 3, 1, tzinfo=UTC)
MAIN_SEED = 11
MAIN_START = datetime(2024, 1, 30, 6, tzinfo=UTC)
MAIN_SIM_END = MAIN_START + timedelta(hours=96)
MAIN_INTERVAL_HOURS = 48
MAIN_POST_CLOSE_DAYS = 3
MAIN_SERVICE_LAGS = {"AmazonS3": 1, "AmazonEC2": 6}
DATA_FILENAME = "curgen-cur2-00001.zstd.parquet"
TAIL_LINE_ITEM_TYPES = frozenset({"Credit", "Refund", "Tax"})

_MAIN_SCENARIO_BODY = f"""
scenario_name: "Restated bill test"
version: "1.0"
company: "Test Corp"
seed: {MAIN_SEED}

simulation:
  start_date: "2024-01-30T06:00:00"
  duration_hours: 96
  accounts:
    - {{id: "{ACCOUNT_ID}", name: test, regions: [us-east-1]}}

baseline:
  resources:
    - {{service: ec2, account_id: "{ACCOUNT_ID}", count: 1, instance_type: t3.micro, state: running}}

credits:
  - {{name: "credit", amount: "5.00", start: 2024-01-30, expires: 2024-02-02, product_codes: ["AmazonEC2"]}}

refunds:
  - {{name: "refund", amount: "0.40", date: 2024-01-31, account_id: "{ACCOUNT_ID}", product_code: "AmazonEC2"}}

tax:
  - {{tax_type: "USSalesTax", rate: "0.08"}}

support:
  plan: developer
"""

_TINY_SCENARIO_BODY = f"""
scenario_name: "Tiny restated test"
version: "1.0"
company: "Test Corp"
seed: 3

simulation:
  start_date: "2024-01-15T00:00:00"
  duration_hours: 4
  accounts:
    - {{id: "{ACCOUNT_ID}", name: test, regions: [us-east-1]}}

baseline:
  resources:
    - {{service: ec2, account_id: "{ACCOUNT_ID}", count: 1, instance_type: t3.micro, state: running}}
"""


def _output_yaml(
    *,
    restated_enabled: bool | None,
    aggregation_enabled: bool = False,
    hourly_window_days: int = 7,
    snapshot_interval_hours: int = MAIN_INTERVAL_HOURS,
    late_arrival_lag_hours: int = 6,
    service_lag_hours: dict[str, int] | None = None,
    post_close_days: int = MAIN_POST_CLOSE_DAYS,
) -> str:
    lines = [
        "output:",
        "  cur:",
        f"    aggregation_enabled: {'true' if aggregation_enabled else 'false'}",
        f"    hourly_window_days: {hourly_window_days}",
    ]
    if restated_enabled is not None:
        lines.extend(
            [
                "    restated_bill:",
                f"      enabled: {'true' if restated_enabled else 'false'}",
                f"      snapshot_interval_hours: {snapshot_interval_hours}",
                f"      late_arrival_lag_hours: {late_arrival_lag_hours}",
            ]
        )
        if service_lag_hours:
            lines.append("      service_lag_hours:")
            for code, lag in service_lag_hours.items():
                lines.append(f"        {code}: {lag}")
        else:
            lines.append("      service_lag_hours: {}")
        lines.append(f"      post_close_days: {post_close_days}")
    return "\n".join(lines) + "\n"


def _write_scenario(
    path: Path,
    *,
    body: str = _MAIN_SCENARIO_BODY,
    restated_enabled: bool | None,
    aggregation_enabled: bool = False,
    hourly_window_days: int = 7,
    snapshot_interval_hours: int = MAIN_INTERVAL_HOURS,
    late_arrival_lag_hours: int = 6,
    service_lag_hours: dict[str, int] | None = None,
    post_close_days: int = MAIN_POST_CLOSE_DAYS,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        body
        + _output_yaml(
            restated_enabled=restated_enabled,
            aggregation_enabled=aggregation_enabled,
            hourly_window_days=hourly_window_days,
            snapshot_interval_hours=snapshot_interval_hours,
            late_arrival_lag_hours=late_arrival_lag_hours,
            service_lag_hours=service_lag_hours,
            post_close_days=post_close_days,
        ),
        encoding="utf-8",
    )
    return path


def _run_director(scenario_path: Path, output_dir: Path, *, jobs: int | None = None) -> Path:
    scenario = load_scenario(str(scenario_path))
    output_dir.mkdir(parents=True, exist_ok=True)
    director = FluxDirector(scenario=scenario, output_dir=output_dir)
    director.add_observer(
        CUR2Observer(
            output_dir=output_dir,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
            interval_ledger=director.interval_ledger,
            scenario=scenario,
            commitment_ledger=director.commitment_ledger,
            jobs=jobs,
        )
    )
    director.run()
    return output_dir


def _relpaths(root: Path) -> list[str]:
    return sorted(path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file())


def _manifest(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _snapshot_manifests(run_dir: Path) -> list[Path]:
    metadata = run_dir / "cur2" / "metadata"
    return sorted(metadata.glob("BILLING_PERIOD=*/*/curgen-cur2-Manifest.json"))


def _latest_manifests(run_dir: Path) -> list[Path]:
    metadata = run_dir / "cur2" / "metadata"
    return sorted(metadata.glob("BILLING_PERIOD=*/curgen-cur2-Manifest.json"))


def _snapshot_time(manifest: dict[str, Any]) -> datetime:
    return datetime.fromisoformat(str(manifest["snapshotTime"]).replace("Z", "+00:00"))


def _manifest_data_path(run_dir: Path, manifest: dict[str, Any]) -> Path:
    (relative,) = manifest["dataFiles"]
    return run_dir / "cur2" / relative


def _has_tail_rows(table: pa.Table) -> bool:
    types = table.column("line_item_line_item_type").to_pylist()
    products = table.column("line_item_product_code").to_pylist()
    return any(
        line_type in TAIL_LINE_ITEM_TYPES or str(product or "").startswith("AWSSupport")
        for line_type, product in zip(types, products, strict=True)
    )


def _run_query(run_dir: Path, sql: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "curgen.cli", "query", str(run_dir), sql],
        capture_output=True,
        text=True,
        cwd=PROJECT_ROOT,
    )


@pytest.fixture(scope="module")
def restated_run(tmp_path_factory: pytest.TempPathFactory) -> Path:
    base = tmp_path_factory.mktemp("restated_on")
    scenario_path = _write_scenario(
        base / "scenario.yaml",
        restated_enabled=True,
        service_lag_hours=MAIN_SERVICE_LAGS,
    )
    return _run_director(scenario_path, base / "run")


@pytest.fixture(scope="module")
def default_run(tmp_path_factory: pytest.TempPathFactory) -> Path:
    base = tmp_path_factory.mktemp("restated_off")
    scenario_path = _write_scenario(base / "scenario.yaml", restated_enabled=None)
    return _run_director(scenario_path, base / "run")


@pytest.fixture(scope="module")
def aggregated_restated_run(tmp_path_factory: pytest.TempPathFactory) -> Path:
    base = tmp_path_factory.mktemp("restated_agg_on")
    scenario_path = _write_scenario(
        base / "scenario.yaml",
        restated_enabled=True,
        aggregation_enabled=True,
        hourly_window_days=1,
        snapshot_interval_hours=744,
        service_lag_hours=MAIN_SERVICE_LAGS,
    )
    return _run_director(scenario_path, base / "run")


@pytest.fixture(scope="module")
def aggregated_default_run(tmp_path_factory: pytest.TempPathFactory) -> Path:
    base = tmp_path_factory.mktemp("restated_agg_off")
    scenario_path = _write_scenario(
        base / "scenario.yaml",
        restated_enabled=None,
        aggregation_enabled=True,
        hourly_window_days=1,
    )
    return _run_director(scenario_path, base / "run")


@pytest.fixture(scope="module")
def jobs_runs(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    base = tmp_path_factory.mktemp("restated_jobs")
    scenario_path = _write_scenario(
        base / "scenario.yaml",
        restated_enabled=True,
        snapshot_interval_hours=744,
        service_lag_hours=MAIN_SERVICE_LAGS,
    )
    one = _run_director(scenario_path, base / "jobs_1", jobs=1)
    four = _run_director(scenario_path, base / "jobs_4", jobs=4)
    return one, four


class TestRestatedBillConfig:
    def test_defaults(self) -> None:
        config = RestatedBillConfig()
        assert config.enabled is False
        assert config.snapshot_interval_hours == 24
        assert config.late_arrival_lag_hours == 6
        assert config.service_lag_hours == {}
        assert config.post_close_days == 3

    def test_cu_output_config_has_default_restated_bill(self) -> None:
        config = CUROutputConfig()
        assert isinstance(config.restated_bill, RestatedBillConfig)
        assert config.restated_bill.enabled is False

    def test_yaml_loads_all_fields(self, tmp_path: Path) -> None:
        scenario_path = tmp_path / "all_fields.yaml"
        scenario_path.write_text(
            _TINY_SCENARIO_BODY
            + """output:
  cur:
    restated_bill:
      enabled: true
      snapshot_interval_hours: 12
      late_arrival_lag_hours: 4
      service_lag_hours:
        AmazonS3: 2
        AmazonEC2: 0
      post_close_days: 5
""",
            encoding="utf-8",
        )
        scenario = load_scenario(str(scenario_path))
        config = scenario.output.cur.restated_bill
        assert config.enabled is True
        assert config.snapshot_interval_hours == 12
        assert config.late_arrival_lag_hours == 4
        assert config.service_lag_hours == {"AmazonS3": 2, "AmazonEC2": 0}
        assert config.post_close_days == 5

    @pytest.mark.parametrize("hours", [1, 744])
    def test_snapshot_interval_bounds_accepted(self, hours: int) -> None:
        assert RestatedBillConfig(snapshot_interval_hours=hours).snapshot_interval_hours == hours

    @pytest.mark.parametrize("hours", [0, 745])
    def test_snapshot_interval_out_of_range_rejected(self, hours: int) -> None:
        with pytest.raises(ValidationError):
            RestatedBillConfig(snapshot_interval_hours=hours)

    def test_late_arrival_lag_zero_accepted(self) -> None:
        assert RestatedBillConfig(late_arrival_lag_hours=0).late_arrival_lag_hours == 0

    def test_late_arrival_lag_upper_bound_accepted(self) -> None:
        assert RestatedBillConfig(late_arrival_lag_hours=8760).late_arrival_lag_hours == 8760

    @pytest.mark.parametrize("hours", [-1, 8761])
    def test_late_arrival_lag_out_of_range_rejected(self, hours: int) -> None:
        with pytest.raises(ValidationError):
            RestatedBillConfig(late_arrival_lag_hours=hours)

    @pytest.mark.parametrize("days", [0, 14])
    def test_post_close_days_bounds_accepted(self, days: int) -> None:
        assert RestatedBillConfig(post_close_days=days).post_close_days == days

    @pytest.mark.parametrize("days", [-1, 15])
    def test_post_close_days_out_of_range_rejected(self, days: int) -> None:
        with pytest.raises(ValidationError):
            RestatedBillConfig(post_close_days=days)

    def test_negative_service_lag_rejected(self) -> None:
        with pytest.raises(ValidationError, match="service_lag_hours"):
            RestatedBillConfig(service_lag_hours={"AmazonS3": -1})

    def test_service_lag_upper_bound_accepted(self) -> None:
        config = RestatedBillConfig(service_lag_hours={"AmazonS3": 8760})
        assert config.service_lag_hours == {"AmazonS3": 8760}

    def test_service_lag_upper_bound_rejected(self) -> None:
        with pytest.raises(ValidationError, match="service_lag_hours") as exc_info:
            RestatedBillConfig(service_lag_hours={"AmazonS3": 8761})
        assert "8760" in str(exc_info.value)

    def test_unknown_key_rejected(self) -> None:
        with pytest.raises(ValidationError):
            RestatedBillConfig.model_validate({"enabled": True, "unknown_knob": 3})


class TestCLIRestatedBillOption:
    def test_parser_exposes_only_the_enable_flag(self) -> None:
        parser = build_parser()
        args = parser.parse_args(["run", "--scenario", "x.yaml"])
        assert args.restated_bill is None
        assert parser.parse_args(["run", "--scenario", "x.yaml", "--restated-bill"]).restated_bill
        assert (
            parser.parse_args(["run", "--scenario", "x.yaml", "--no-restated-bill"]).restated_bill
            is False
        )
        assert not hasattr(args, "snapshot_interval_hours")
        assert not hasattr(args, "late_arrival_lag_hours")
        assert not hasattr(args, "post_close_days")
        with pytest.raises(SystemExit):
            parser.parse_args(["run", "--scenario", "x.yaml", "--snapshot-interval-hours", "12"])

    def _cli_run(self, tmp_path: Path, scenario_path: Path, *, restated_bill: bool | None) -> Path:
        output = tmp_path / f"out_{restated_bill}"
        rc = run_simulation(
            str(scenario_path),
            str(output),
            restated_bill=restated_bill,
            ground_truth=False,
            quiet=True,
            jobs=1,
        )
        assert rc == 0
        (run_dir,) = [entry for entry in output.iterdir() if entry.is_dir()]
        return run_dir

    def test_flag_overrides_enabled_and_keeps_yaml_knobs(self, tmp_path: Path) -> None:
        scenario_path = _write_scenario(
            tmp_path / "disabled.yaml",
            body=_TINY_SCENARIO_BODY,
            restated_enabled=False,
            snapshot_interval_hours=744,
            late_arrival_lag_hours=2,
            service_lag_hours={"AmazonS3": 1},
            post_close_days=1,
        )
        run_dir = self._cli_run(tmp_path, scenario_path, restated_bill=True)

        manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
        assert manifest["output"]["cur"]["restated_bill"] == {
            "enabled": True,
            "snapshot_interval_hours": 744,
            "late_arrival_lag_hours": 2,
            "service_lag_hours": {"AmazonS3": 1},
            "post_close_days": 1,
        }
        data_files = list((run_dir / "cur2" / "data").glob("BILLING_PERIOD=*/*/*.parquet"))
        assert len(data_files) == 2

    def test_no_flag_overrides_enabled_from_scenario(self, tmp_path: Path) -> None:
        scenario_path = _write_scenario(
            tmp_path / "enabled.yaml",
            body=_TINY_SCENARIO_BODY,
            restated_enabled=True,
            snapshot_interval_hours=744,
            late_arrival_lag_hours=2,
            service_lag_hours={"AmazonS3": 1},
            post_close_days=1,
        )
        run_dir = self._cli_run(tmp_path, scenario_path, restated_bill=False)

        manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
        assert "restated_bill" not in manifest["output"]["cur"]
        assert _relpaths(run_dir / "cur2") == [
            "data/BILLING_PERIOD=2024-01/curgen-cur2-00001.zstd.parquet",
            "metadata/BILLING_PERIOD=2024-01/curgen-cur2-Manifest.json",
        ]


class TestManifestOutputKey:
    def test_enabled_run_records_effective_restated_config(self, restated_run: Path) -> None:
        manifest = json.loads((restated_run / "manifest.json").read_text(encoding="utf-8"))
        block = manifest["output"]["cur"]["restated_bill"]
        assert block["enabled"] is True
        assert block["snapshot_interval_hours"] == MAIN_INTERVAL_HOURS
        assert block["late_arrival_lag_hours"] == 6
        assert block["service_lag_hours"] == {"AmazonEC2": 6, "AmazonS3": 1}
        assert list(block["service_lag_hours"]) == ["AmazonEC2", "AmazonS3"]
        assert block["post_close_days"] == MAIN_POST_CLOSE_DAYS

    def test_disabled_run_has_no_restated_key(self, default_run: Path) -> None:
        manifest = json.loads((default_run / "manifest.json").read_text(encoding="utf-8"))
        assert "restated_bill" not in manifest["output"]["cur"]
        assert set(manifest["output"]["cur"]) == {
            "aggregation_enabled",
            "hourly_window_days",
            "compression",
        }


class TestSnapshotSchedule:
    def test_full_month_daily_snapshots_close_and_final(self) -> None:
        schedule = snapshot_schedule(
            (JAN, FEB),
            sim_start=JAN,
            sim_end=FEB,
            seed=42,
            interval_hours=24,
            post_close_days=3,
        )

        assert len(schedule) == 32
        assert [snapshot.index for snapshot in schedule] == list(range(32))
        times = [snapshot.time for snapshot in schedule]
        assert times == sorted(times)
        assert len(set(times)) == 32
        assert times[:30] == [JAN + timedelta(days=day) for day in range(1, 31)]
        assert times[30] == FEB
        assert times[31] == FEB + timedelta(days=3)
        assert all(not snapshot.final and not snapshot.invoiced for snapshot in schedule[:-1])
        assert schedule[-1].final is True
        assert schedule[-1].invoiced is True
        assert schedule[-1].time == times[30] + timedelta(days=3)
        assert all(snapshot.time >= JAN for snapshot in schedule)
        assert schedule[0].time > max(JAN, JAN)

    def test_partial_first_month_clamps_to_sim_start(self) -> None:
        sim_start = datetime(2024, 1, 20, 6, tzinfo=UTC)
        sim_end = FEB
        schedule = snapshot_schedule(
            (JAN, FEB),
            sim_start=sim_start,
            sim_end=sim_end,
            seed=42,
            interval_hours=24,
            post_close_days=3,
        )

        assert all(snapshot.time >= sim_start for snapshot in schedule)
        assert schedule[0].time == datetime(2024, 1, 21, 6, tzinfo=UTC)
        assert schedule[0].time > max(JAN, sim_start)
        assert schedule[-2].time == sim_end
        assert schedule[-1].time == sim_end + timedelta(days=3)

    def test_main_scenario_first_month_has_no_intra_snapshots(self) -> None:
        periods = calendar_billing_periods(MAIN_START, MAIN_SIM_END)
        jan_schedule = snapshot_schedule(
            periods[0],
            sim_start=MAIN_START,
            sim_end=MAIN_SIM_END,
            seed=MAIN_SEED,
            interval_hours=MAIN_INTERVAL_HOURS,
            post_close_days=MAIN_POST_CLOSE_DAYS,
        )
        assert [snapshot.time for snapshot in jan_schedule] == [
            FEB,
            FEB + timedelta(days=MAIN_POST_CLOSE_DAYS),
        ]

        feb_schedule = snapshot_schedule(
            periods[1],
            sim_start=MAIN_START,
            sim_end=MAIN_SIM_END,
            seed=MAIN_SEED,
            interval_hours=MAIN_INTERVAL_HOURS,
            post_close_days=MAIN_POST_CLOSE_DAYS,
        )
        assert [snapshot.time for snapshot in feb_schedule] == [
            datetime(2024, 2, 3, tzinfo=UTC),
            datetime(2024, 2, 3, 6, tzinfo=UTC),
            datetime(2024, 2, 6, 6, tzinfo=UTC),
        ]

    def test_partial_last_month_uses_sim_end(self) -> None:
        sim_start = datetime(2024, 1, 20, tzinfo=UTC)
        sim_end = datetime(2024, 2, 9, tzinfo=UTC)
        periods = calendar_billing_periods(sim_start, sim_end)
        assert periods == [(JAN, FEB), (FEB, MAR)]

        schedule = snapshot_schedule(
            periods[1],
            sim_start=sim_start,
            sim_end=sim_end,
            seed=42,
            interval_hours=24,
            post_close_days=3,
        )

        assert [snapshot.time for snapshot in schedule] == [
            FEB + timedelta(days=day) for day in range(1, 8)
        ] + [sim_end, sim_end + timedelta(days=3)]
        assert len(schedule) == 9
        assert schedule[7].final is False
        assert schedule[7].invoiced is False
        assert schedule[8].final is True
        assert schedule[8].invoiced is True

    def test_no_snapshot_before_sim_start_or_at_clamped_boundary(self) -> None:
        sim_start = datetime(2024, 1, 20, 6, tzinfo=UTC)
        sim_end = datetime(2024, 2, 9, tzinfo=UTC)
        for period in ((JAN, FEB), (FEB, MAR)):
            schedule = snapshot_schedule(
                period,
                sim_start=sim_start,
                sim_end=sim_end,
                seed=42,
                interval_hours=24,
                post_close_days=3,
            )
            clamped_start = max(period[0], sim_start)
            assert all(snapshot.time >= sim_start for snapshot in schedule)
            assert schedule[0].time > clamped_start

    def test_zero_post_close_days_dedupes_close_and_final(self) -> None:
        schedule = snapshot_schedule(
            (JAN, FEB),
            sim_start=JAN,
            sim_end=FEB,
            seed=42,
            interval_hours=24,
            post_close_days=0,
        )

        times = [snapshot.time for snapshot in schedule]
        assert len(schedule) == 31
        assert times.count(FEB) == 1
        assert times[-1] == FEB
        assert sum(1 for snapshot in schedule if snapshot.final) == 1
        assert schedule[-1].final is True
        assert schedule[-1].invoiced is True
        assert all(not snapshot.final and not snapshot.invoiced for snapshot in schedule[:-1])

    def test_naive_inputs_are_normalized_to_utc(self) -> None:
        schedule = snapshot_schedule(
            (datetime(2024, 1, 1), datetime(2024, 2, 1)),
            sim_start=datetime(2024, 1, 1),
            sim_end=datetime(2024, 2, 1),
            seed=1,
            interval_hours=24,
            post_close_days=0,
        )
        assert all(snapshot.time.tzinfo == UTC for snapshot in schedule)

    def test_execution_id_is_deterministic_sha256(self) -> None:
        value = execution_id(42, JAN, 0)
        assert value == execution_id(42, JAN, 0)
        assert len(value) == 8
        assert all(char in "0123456789abcdef" for char in value)
        assert value == hashlib.sha256(b"42:2024-01:0").hexdigest()[:8]
        assert (
            len(
                {
                    execution_id(42, JAN, 0),
                    execution_id(43, JAN, 0),
                    execution_id(42, FEB, 0),
                    execution_id(42, JAN, 1),
                }
            )
            == 4
        )


class TestFilterSnapshotTable:
    def _table(self, rows: list[dict[str, Any]]) -> pa.Table:
        schema = pa.schema(
            [
                pa.field("line_item_usage_end_date", pa.timestamp("us", tz="UTC")),
                pa.field("line_item_product_code", pa.string()),
                pa.field("bill_invoice_id", pa.string()),
                pa.field("identity_line_item_id", pa.string()),
            ]
        )
        columns = {name: [row.get(name) for row in rows] for name in schema.names}
        return pa.Table.from_pydict(columns, schema=schema)

    def test_boundary_inclusive_one_second_before_excluded(self) -> None:
        end = datetime(2024, 1, 1, 12, tzinfo=UTC)
        table = self._table(
            [
                {
                    "line_item_usage_end_date": end,
                    "line_item_product_code": "AmazonEC2",
                    "bill_invoice_id": "inv-1",
                    "identity_line_item_id": "row-1",
                }
            ]
        )
        close_time = end + timedelta(days=1)

        at_boundary = filter_snapshot_table(
            table,
            snapshot_time=end + timedelta(hours=6),
            close_time=close_time,
            tail_start_row=None,
            late_arrival_lag_hours=6,
            service_lag_hours={},
        )
        assert at_boundary.column("identity_line_item_id").to_pylist() == ["row-1"]

        before_boundary = filter_snapshot_table(
            table,
            snapshot_time=end + timedelta(hours=6) - timedelta(seconds=1),
            close_time=close_time,
            tail_start_row=None,
            late_arrival_lag_hours=6,
            service_lag_hours={},
        )
        assert before_boundary.num_rows == 0

    def test_service_lag_overrides_default_lag(self) -> None:
        end = datetime(2024, 1, 1, 12, tzinfo=UTC)
        table = self._table(
            [
                {
                    "line_item_usage_end_date": end,
                    "line_item_product_code": "AmazonEC2",
                    "bill_invoice_id": "inv-1",
                    "identity_line_item_id": "ec2",
                },
                {
                    "line_item_usage_end_date": end,
                    "line_item_product_code": "AmazonS3",
                    "bill_invoice_id": "inv-1",
                    "identity_line_item_id": "s3",
                },
            ]
        )
        close_time = end + timedelta(days=1)

        at_s3_lag = filter_snapshot_table(
            table,
            snapshot_time=end + timedelta(hours=1),
            close_time=close_time,
            tail_start_row=None,
            late_arrival_lag_hours=6,
            service_lag_hours={"AmazonS3": 1},
        )
        assert at_s3_lag.column("identity_line_item_id").to_pylist() == ["s3"]

        just_before_s3_lag = filter_snapshot_table(
            table,
            snapshot_time=end + timedelta(hours=1) - timedelta(microseconds=1),
            close_time=close_time,
            tail_start_row=None,
            late_arrival_lag_hours=6,
            service_lag_hours={"AmazonS3": 1},
        )
        assert just_before_s3_lag.num_rows == 0

        at_default_lag = filter_snapshot_table(
            table,
            snapshot_time=end + timedelta(hours=6),
            close_time=close_time,
            tail_start_row=None,
            late_arrival_lag_hours=6,
            service_lag_hours={"AmazonS3": 1},
        )
        assert at_default_lag.column("identity_line_item_id").to_pylist() == ["ec2", "s3"]

    def test_null_product_code_uses_default_lag_with_service_overrides(self) -> None:
        end = datetime(2024, 1, 1, 12, tzinfo=UTC)
        table = self._table(
            [
                {
                    "line_item_usage_end_date": end,
                    "line_item_product_code": None,
                    "bill_invoice_id": "inv-1",
                    "identity_line_item_id": "null-product",
                },
                {
                    "line_item_usage_end_date": end,
                    "line_item_product_code": "AmazonS3",
                    "bill_invoice_id": "inv-1",
                    "identity_line_item_id": "s3",
                },
            ]
        )
        close_time = end + timedelta(days=1)

        before_default_lag = filter_snapshot_table(
            table,
            snapshot_time=end + timedelta(hours=5),
            close_time=close_time,
            tail_start_row=None,
            late_arrival_lag_hours=6,
            service_lag_hours={"AmazonS3": 1},
        )
        assert before_default_lag.column("identity_line_item_id").to_pylist() == ["s3"]

        at_default_lag = filter_snapshot_table(
            table,
            snapshot_time=end + timedelta(hours=6),
            close_time=close_time,
            tail_start_row=None,
            late_arrival_lag_hours=6,
            service_lag_hours={"AmazonS3": 1},
        )
        assert at_default_lag.column("identity_line_item_id").to_pylist() == [
            "null-product",
            "s3",
        ]

    def test_non_final_output_has_null_invoice_ids_and_preserves_schema(self) -> None:
        end = datetime(2024, 1, 1, 12, tzinfo=UTC)
        table = self._table(
            [
                {
                    "line_item_usage_end_date": end,
                    "line_item_product_code": "AmazonEC2",
                    "bill_invoice_id": "inv-1",
                    "identity_line_item_id": "row-1",
                }
            ]
        )
        filtered = filter_snapshot_table(
            table,
            snapshot_time=end + timedelta(hours=6),
            close_time=end + timedelta(days=1),
            tail_start_row=None,
            late_arrival_lag_hours=6,
            service_lag_hours={},
        )
        assert filtered.schema.names == table.schema.names
        assert filtered.schema.field("bill_invoice_id").type == pa.string()
        assert filtered.column("bill_invoice_id").to_pylist() == [None]
        assert filtered.column("bill_invoice_id").null_count == filtered.num_rows
        assert filtered.column("identity_line_item_id").to_pylist() == ["row-1"]

    def test_tail_rows_only_from_close_onward(self) -> None:
        close_time = FEB
        table = self._table(
            [
                {
                    "line_item_usage_end_date": datetime(2024, 1, 30, 12, tzinfo=UTC),
                    "line_item_product_code": "AmazonEC2",
                    "bill_invoice_id": "inv-1",
                    "identity_line_item_id": "usage-visible",
                },
                {
                    "line_item_usage_end_date": datetime(2024, 1, 31, 20, tzinfo=UTC),
                    "line_item_product_code": "AmazonEC2",
                    "bill_invoice_id": "inv-1",
                    "identity_line_item_id": "usage-late",
                },
                {
                    "line_item_usage_end_date": datetime(2024, 1, 30, 12, tzinfo=UTC),
                    "line_item_product_code": "AmazonEC2",
                    "bill_invoice_id": "inv-1",
                    "identity_line_item_id": "tail-early",
                },
                {
                    "line_item_usage_end_date": datetime(2024, 1, 31, 23, 59, tzinfo=UTC),
                    "line_item_product_code": "AmazonEC2",
                    "bill_invoice_id": "inv-1",
                    "identity_line_item_id": "tail-late",
                },
            ]
        )

        before_close = filter_snapshot_table(
            table,
            snapshot_time=close_time - timedelta(hours=1),
            close_time=close_time,
            tail_start_row=2,
            late_arrival_lag_hours=6,
            service_lag_hours={},
        )
        assert before_close.column("identity_line_item_id").to_pylist() == ["usage-visible"]

        at_close = filter_snapshot_table(
            table,
            snapshot_time=close_time,
            close_time=close_time,
            tail_start_row=2,
            late_arrival_lag_hours=6,
            service_lag_hours={},
        )
        assert at_close.column("identity_line_item_id").to_pylist() == [
            "usage-visible",
            "tail-early",
            "tail-late",
        ]

        after_close = filter_snapshot_table(
            table,
            snapshot_time=close_time + timedelta(hours=3),
            close_time=close_time,
            tail_start_row=2,
            late_arrival_lag_hours=6,
            service_lag_hours={},
        )
        assert after_close.column("identity_line_item_id").to_pylist() == [
            "usage-visible",
            "usage-late",
            "tail-early",
            "tail-late",
        ]


class TestRestatedLayoutAndManifests:
    def test_layout_folders_and_manifests_match_schedule(self, restated_run: Path) -> None:
        cur2 = restated_run / "cur2"
        periods = calendar_billing_periods(MAIN_START, MAIN_SIM_END)
        assert periods == [(JAN, FEB), (FEB, MAR)]

        expected_final_files: list[Path] = []
        for period in periods:
            schedule = snapshot_schedule(
                period,
                sim_start=MAIN_START,
                sim_end=MAIN_SIM_END,
                seed=MAIN_SEED,
                interval_hours=MAIN_INTERVAL_HOURS,
                post_close_days=MAIN_POST_CLOSE_DAYS,
            )
            final_files: list[Path] = []
            for snapshot in schedule:
                data_path = snapshot_data_path(cur2, period[0], snapshot, DATA_FILENAME)
                manifest_path = snapshot_manifest_path(cur2, period[0], snapshot)
                assert data_path.is_file(), data_path
                assert manifest_path.is_file(), manifest_path
                manifest = _manifest(manifest_path)
                assert set(manifest) == {
                    "exportName",
                    "billingPeriod",
                    "dataFiles",
                    "rowCount",
                    "columns",
                    "executionId",
                    "snapshotTime",
                    "final",
                    "invoiced",
                }
                assert manifest["exportName"] == "curgen-cur2"
                assert manifest["billingPeriod"] == {
                    "start": period[0].strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "end": period[1].strftime("%Y-%m-%dT%H:%M:%SZ"),
                }
                assert manifest["dataFiles"] == [data_path.relative_to(cur2).as_posix()]
                assert manifest["rowCount"] == pq.ParquetFile(data_path).metadata.num_rows
                assert manifest["columns"] == [
                    {"name": field.name, "type": str(field.type)} for field in cur2_schema()
                ]
                assert manifest["executionId"] == snapshot.execution_id
                assert data_path.parent.name.endswith(f"-{manifest['executionId']}")
                assert manifest["snapshotTime"] == snapshot.time.strftime("%Y-%m-%dT%H:%M:%SZ")
                assert manifest["final"] is snapshot.final
                assert manifest["invoiced"] is snapshot.invoiced
                if snapshot.final:
                    assert manifest["final"] is True
                    assert manifest["invoiced"] is True
                    final_files.append(data_path)
                else:
                    assert manifest["final"] is False
                    assert manifest["invoiced"] is False
            assert len(final_files) == 1
            expected_final_files.extend(final_files)

            # No bare monthly data file at the old path under an enabled run.
            old_path = cur2 / "data" / f"BILLING_PERIOD={period[0]:%Y-%m}" / DATA_FILENAME
            assert not old_path.exists()
            assert len(
                list((cur2 / "data" / f"BILLING_PERIOD={period[0]:%Y-%m}").glob("*/*.parquet"))
            ) == len(schedule)

        assert cur2_parquet_files(restated_run) == expected_final_files

    def test_latest_pointer_mirrors_final_manifest(self, restated_run: Path) -> None:
        cur2 = restated_run / "cur2"
        periods = calendar_billing_periods(MAIN_START, MAIN_SIM_END)
        for period in periods:
            schedule = snapshot_schedule(
                period,
                sim_start=MAIN_START,
                sim_end=MAIN_SIM_END,
                seed=MAIN_SEED,
                interval_hours=MAIN_INTERVAL_HOURS,
                post_close_days=MAIN_POST_CLOSE_DAYS,
            )
            final_snapshot = schedule[-1]
            final_manifest_path = snapshot_manifest_path(cur2, period[0], final_snapshot)
            latest_path = latest_manifest_path(cur2, period[0])
            assert latest_path.is_file()
            assert latest_path.read_text(encoding="utf-8") == final_manifest_path.read_text(
                encoding="utf-8"
            )
            latest = _manifest(latest_path)
            assert latest["final"] is True
            assert latest["invoiced"] is True
            assert latest["dataFiles"] == [
                snapshot_data_path(cur2, period[0], final_snapshot, DATA_FILENAME)
                .relative_to(cur2)
                .as_posix()
            ]


class TestRestatedVisibilityIntegration:
    def test_tail_rows_only_in_close_and_final_snapshots(self, restated_run: Path) -> None:
        cur2 = restated_run / "cur2"
        periods = calendar_billing_periods(MAIN_START, MAIN_SIM_END)
        pre_close_seen = 0
        for period in periods:
            close_time = min(period[1], MAIN_SIM_END)
            period_manifests = []
            for manifest_path in _snapshot_manifests(restated_run):
                manifest = _manifest(manifest_path)
                if manifest["billingPeriod"]["start"] == period[0].strftime("%Y-%m-%dT%H:%M:%SZ"):
                    period_manifests.append((manifest_path, manifest))

            pre_close = []
            close_manifests = []
            final_manifests = []
            for _manifest_path, manifest in period_manifests:
                snapshot_time = _snapshot_time(manifest)
                assert snapshot_time >= MAIN_START
                if snapshot_time < close_time:
                    pre_close.append(manifest)
                elif snapshot_time == close_time:
                    close_manifests.append(manifest)
                else:
                    final_manifests.append(manifest)

            pre_close_seen += len(pre_close)
            assert len(close_manifests) == 1
            assert len(final_manifests) == 1
            for manifest in pre_close:
                table = pq.read_table(
                    _manifest_data_path(restated_run, manifest), partitioning=None
                )
                assert not _has_tail_rows(table)
                assert manifest["final"] is False

            close_table = pq.read_table(
                _manifest_data_path(restated_run, close_manifests[0]), partitioning=None
            )
            final_table = pq.read_table(
                _manifest_data_path(restated_run, final_manifests[0]), partitioning=None
            )
            assert _has_tail_rows(close_table)
            assert _has_tail_rows(final_table)
        assert pre_close_seen > 0, "expected at least one pre-close snapshot in the run"

        # The enabled run has no bare data file at the old monthly path.
        assert not (cur2 / "data" / "BILLING_PERIOD=2024-01" / DATA_FILENAME).exists()

    def test_non_final_snapshots_have_null_invoice_ids(self, restated_run: Path) -> None:
        for manifest_path in _snapshot_manifests(restated_run):
            manifest = _manifest(manifest_path)
            data_path = _manifest_data_path(restated_run, manifest)
            table = pq.read_table(data_path, partitioning=None)
            invoice_column = table.column("bill_invoice_id")
            if manifest["final"]:
                assert invoice_column.null_count == 0
                period_start = datetime.strptime(
                    manifest["billingPeriod"]["start"], "%Y-%m-%dT%H:%M:%SZ"
                ).replace(tzinfo=UTC)
                expected_invoice = invoice_id_for(MAIN_SEED, period_start)
                assert set(invoice_column.to_pylist()) == {expected_invoice}
            else:
                assert invoice_column.null_count == table.num_rows
                assert set(invoice_column.to_pylist()) <= {None}

    def test_snapshot_row_counts_are_non_decreasing_and_meaningful(
        self, restated_run: Path, default_run: Path
    ) -> None:
        periods = calendar_billing_periods(MAIN_START, MAIN_SIM_END)
        default_by_period = {
            path.parent.name: pq.ParquetFile(path).metadata.num_rows
            for path in cur2_parquet_files(default_run)
        }
        for period in periods:
            partition = f"BILLING_PERIOD={period[0]:%Y-%m}"
            entries = []
            for manifest_path in _snapshot_manifests(restated_run):
                manifest = _manifest(manifest_path)
                if manifest_path.parent.parent.name != partition:
                    continue
                data_path = _manifest_data_path(restated_run, manifest)
                actual_rows = pq.ParquetFile(data_path).metadata.num_rows
                assert manifest["rowCount"] == actual_rows
                entries.append((_snapshot_time(manifest), actual_rows, manifest["final"]))
            entries.sort(key=lambda entry: entry[0])
            counts = [entry[1] for entry in entries]
            assert counts == sorted(counts)
            assert entries[-1][2] is True
            assert entries[-1][1] == default_by_period[partition]
            assert any(count < entries[-1][1] for _, count, final in entries if not final)
            assert any(0 < count < entries[-1][1] for _, count, final in entries if not final), (
                "expected a non-empty, partial snapshot before final"
            )


class TestRestatedMatchesDefault:
    def test_final_execution_matches_default_table(
        self, restated_run: Path, default_run: Path
    ) -> None:
        restated_files = cur2_parquet_files(restated_run)
        default_files = cur2_parquet_files(default_run)
        assert len(restated_files) == len(default_files) == 2
        for restated_file, default_file in zip(restated_files, default_files, strict=True):
            assert restated_file.parent.parent.name == default_file.parent.name
            restated_table = pq.read_table(restated_file, partitioning=None)
            default_table = pq.read_table(default_file, partitioning=None)
            assert restated_table.equals(default_table)
            assert restated_table.column("identity_line_item_id").to_pylist() == (
                default_table.column("identity_line_item_id").to_pylist()
            )
        assert read_cur2_table(restated_run).equals(read_cur2_table(default_run))

    def test_reader_totals_and_query_match_default(
        self, restated_run: Path, default_run: Path
    ) -> None:
        def totals(run_dir: Path) -> tuple[int, float]:
            table = read_cur2_table(
                run_dir, columns=["line_item_unblended_cost", "line_item_product_code"]
            )
            costs = table.column("line_item_unblended_cost").to_pylist()
            return table.num_rows, sum(float(cost or 0.0) for cost in costs)

        restated_rows, restated_total = totals(restated_run)
        default_rows, default_total = totals(default_run)
        assert restated_rows == default_rows
        assert restated_total == pytest.approx(default_total)

        sql = (
            "SELECT line_item_product_code, ROUND(SUM(line_item_unblended_cost), 6) AS total "
            "FROM cur2 GROUP BY 1 ORDER BY 1"
        )
        restated_result = _run_query(restated_run, sql)
        default_result = _run_query(default_run, sql)
        assert restated_result.returncode == 0, restated_result.stderr
        assert default_result.returncode == 0, default_result.stderr
        assert restated_result.stdout == default_result.stdout
        total_result = _run_query(
            restated_run, "SELECT COUNT(*), ROUND(SUM(line_item_unblended_cost), 6) FROM cur2"
        )
        default_total_result = _run_query(
            default_run, "SELECT COUNT(*), ROUND(SUM(line_item_unblended_cost), 6) FROM cur2"
        )
        assert total_result.returncode == 0, total_result.stderr
        assert total_result.stdout == default_total_result.stdout


class TestAggregatedRestated:
    def test_final_matches_default_aggregated_table(
        self, aggregated_restated_run: Path, aggregated_default_run: Path
    ) -> None:
        assert read_cur2_table(aggregated_restated_run).equals(
            read_cur2_table(aggregated_default_run)
        )

    def test_aggregated_snapshots_are_non_decreasing_and_clear_invoice(
        self, aggregated_restated_run: Path
    ) -> None:
        periods = calendar_billing_periods(MAIN_START, MAIN_SIM_END)
        for period in periods:
            partition = f"BILLING_PERIOD={period[0]:%Y-%m}"
            entries = []
            for manifest_path in _snapshot_manifests(aggregated_restated_run):
                manifest = _manifest(manifest_path)
                if manifest_path.parent.parent.name != partition:
                    continue
                data_path = _manifest_data_path(aggregated_restated_run, manifest)
                table = pq.read_table(data_path, partitioning=None)
                assert manifest["rowCount"] == table.num_rows
                invoice = table.column("bill_invoice_id")
                if manifest["final"]:
                    assert invoice.null_count == 0
                else:
                    assert invoice.null_count == table.num_rows
                entries.append((_snapshot_time(manifest), table.num_rows, manifest["final"]))
            entries.sort(key=lambda entry: entry[0])
            counts = [entry[1] for entry in entries]
            assert counts == sorted(counts)
            assert entries[-1][2] is True

        final_table = read_cur2_table(aggregated_restated_run)
        starts = final_table.column("line_item_usage_start_date").to_pylist()
        ends = final_table.column("line_item_usage_end_date").to_pylist()
        daily_rows = [
            (start, end, identity)
            for start, end, identity in zip(
                starts,
                ends,
                final_table.column("identity_line_item_id").to_pylist(),
                strict=True,
            )
            if start is not None and end is not None and end - start > timedelta(hours=1)
        ]
        assert daily_rows, "expected pre-cutoff hourly rows rolled up to daily rows"

    def test_daily_row_visibility_uses_daily_end_date(self, aggregated_restated_run: Path) -> None:
        final_table = read_cur2_table(aggregated_restated_run)
        starts = final_table.column("line_item_usage_start_date").to_pylist()
        ends = final_table.column("line_item_usage_end_date").to_pylist()
        identities = final_table.column("identity_line_item_id").to_pylist()
        for start, end, identity in zip(starts, ends, identities, strict=True):
            if start is not None and end is not None and end - start > timedelta(hours=1):
                daily_start, daily_end, daily_id = start, end, identity
                break
        else:
            pytest.fail("expected at least one daily row in aggregated output")

        between = filter_snapshot_table(
            final_table,
            snapshot_time=daily_end + timedelta(hours=3),
            close_time=daily_end + timedelta(days=30),
            tail_start_row=None,
            late_arrival_lag_hours=6,
            service_lag_hours={},
        )
        assert daily_id not in between.column("identity_line_item_id").to_pylist()

        at_lag = filter_snapshot_table(
            final_table,
            snapshot_time=daily_end + timedelta(hours=6),
            close_time=daily_end + timedelta(days=30),
            tail_start_row=None,
            late_arrival_lag_hours=6,
            service_lag_hours={},
        )
        assert daily_id in at_lag.column("identity_line_item_id").to_pylist()
        # Confirm we picked a genuine multi-hour (daily) row, not an hourly one.
        assert daily_start < daily_end - timedelta(hours=1)


class TestJobsDeterminism:
    def test_jobs_one_and_four_write_byte_identical_cur2(
        self, jobs_runs: tuple[Path, Path]
    ) -> None:
        one, four = jobs_runs
        one_paths = _relpaths(one / "cur2")
        four_paths = _relpaths(four / "cur2")
        assert one_paths == four_paths
        assert any(
            path.startswith("metadata/") and path.endswith("curgen-cur2-Manifest.json")
            for path in one_paths
        )
        assert sum(path.endswith(".parquet") for path in one_paths) >= 4
        for relpath in one_paths:
            assert (one / "cur2" / relpath).read_bytes() == (four / "cur2" / relpath).read_bytes()


class TestDefaultOffUnchanged:
    def test_default_layout_has_no_execution_folders(self, default_run: Path) -> None:
        assert _relpaths(default_run / "cur2") == [
            "data/BILLING_PERIOD=2024-01/curgen-cur2-00001.zstd.parquet",
            "data/BILLING_PERIOD=2024-02/curgen-cur2-00001.zstd.parquet",
            "metadata/BILLING_PERIOD=2024-01/curgen-cur2-Manifest.json",
            "metadata/BILLING_PERIOD=2024-02/curgen-cur2-Manifest.json",
        ]
        for manifest_path in _latest_manifests(default_run):
            manifest = _manifest(manifest_path)
            assert set(manifest) == {
                "exportName",
                "billingPeriod",
                "dataFiles",
                "rowCount",
                "columns",
            }

    def test_manifest_output_block_unchanged_when_disabled(self, default_run: Path) -> None:
        manifest = json.loads((default_run / "manifest.json").read_text(encoding="utf-8"))
        assert "restated_bill" not in manifest["output"]["cur"]


class TestCur2FilesManifestSelection:
    def test_manifest_pointer_selects_data_files_and_ignores_stray_and_nested(
        self, tmp_path: Path
    ) -> None:
        cur2 = tmp_path / "cur2"
        final_a = cur2 / "data" / "BILLING_PERIOD=2024-01" / "exec-a" / "final.parquet"
        extra_a = cur2 / "data" / "BILLING_PERIOD=2024-01" / "exec-a" / "extra.parquet"
        final_b = cur2 / "data" / "BILLING_PERIOD=2024-02" / "exec-b" / "final.parquet"
        stray = cur2 / "data" / "BILLING_PERIOD=2024-01" / "stray.parquet"
        stale = cur2 / "data" / "BILLING_PERIOD=2024-01" / "old" / "stale.parquet"
        for path in (final_a, extra_a, final_b, stray, stale):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"")

        manifest_a = cur2 / "metadata" / "BILLING_PERIOD=2024-01" / "curgen-cur2-Manifest.json"
        manifest_b = cur2 / "metadata" / "BILLING_PERIOD=2024-02" / "curgen-cur2-Manifest.json"
        nested = cur2 / "metadata" / "BILLING_PERIOD=2024-01" / "old" / "curgen-cur2-Manifest.json"
        for path, data_files in (
            (manifest_a, ["data/BILLING_PERIOD=2024-01/exec-a/final.parquet"]),
            (manifest_b, ["data/BILLING_PERIOD=2024-02/exec-b/final.parquet"]),
            (nested, ["data/BILLING_PERIOD=2024-01/old/stale.parquet"]),
        ):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"dataFiles": data_files}), encoding="utf-8")

        assert cur2_parquet_files(tmp_path) == [final_a, final_b]

        # dataFiles order inside one period's manifest is preserved.
        manifest_a.write_text(
            json.dumps(
                {
                    "dataFiles": [
                        "data/BILLING_PERIOD=2024-01/exec-a/extra.parquet",
                        "data/BILLING_PERIOD=2024-01/exec-a/final.parquet",
                    ]
                }
            ),
            encoding="utf-8",
        )
        assert cur2_parquet_files(tmp_path) == [extra_a, final_a, final_b]

    def test_restated_period_returns_only_latest_pointer_files_not_snapshots(
        self, tmp_path: Path
    ) -> None:
        cur2 = tmp_path / "cur2"
        period = cur2 / "data" / "BILLING_PERIOD=2024-01"
        early = period / "20240102T000000Z-early" / "snapshot.parquet"
        final = period / "20240105T000000Z-final" / "final.parquet"
        for path in (early, final):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"")
        latest = cur2 / "metadata" / "BILLING_PERIOD=2024-01" / "curgen-cur2-Manifest.json"
        latest.parent.mkdir(parents=True, exist_ok=True)
        latest.write_text(
            json.dumps(
                {"dataFiles": ["data/BILLING_PERIOD=2024-01/20240105T000000Z-final/final.parquet"]}
            ),
            encoding="utf-8",
        )

        assert cur2_parquet_files(tmp_path) == [final]

    def test_restated_integration_reader_returns_only_final_executions(
        self, restated_run: Path
    ) -> None:
        all_data_files = sorted(
            (restated_run / "cur2" / "data").glob("BILLING_PERIOD=*/*/*.parquet")
        )
        selected = cur2_parquet_files(restated_run)
        assert len(all_data_files) > len(selected)
        expected = [
            restated_run / "cur2" / _manifest(path)["dataFiles"][0]
            for path in _latest_manifests(restated_run)
        ]
        assert selected == expected

    def test_restated_period_missing_latest_manifest_raises(self, tmp_path: Path) -> None:
        cur2 = tmp_path / "cur2"
        snapshot = (
            cur2 / "data" / "BILLING_PERIOD=2024-01" / "20240102T000000Z-early" / "snapshot.parquet"
        )
        snapshot.parent.mkdir(parents=True, exist_ok=True)
        snapshot.write_bytes(b"")
        snapshot_manifest = (
            cur2
            / "metadata"
            / "BILLING_PERIOD=2024-01"
            / "20240102T000000Z-early"
            / "curgen-cur2-Manifest.json"
        )
        snapshot_manifest.parent.mkdir(parents=True, exist_ok=True)
        snapshot_manifest.write_text(
            json.dumps(
                {
                    "dataFiles": [
                        "data/BILLING_PERIOD=2024-01/20240102T000000Z-early/snapshot.parquet"
                    ]
                }
            ),
            encoding="utf-8",
        )

        with pytest.raises(ValueError) as exc_info:
            cur2_parquet_files(tmp_path)
        message = str(exc_info.value)
        assert "incomplete restated-bill output; latest manifest missing" in message
        assert "BILLING_PERIOD=2024-01" in message

    def test_default_period_uses_manifest_or_scoped_glob_fallback(self, tmp_path: Path) -> None:
        cur2 = tmp_path / "cur2"
        manifest_chosen = cur2 / "data" / "BILLING_PERIOD=2024-01" / "manifest-chosen.parquet"
        not_in_manifest = cur2 / "data" / "BILLING_PERIOD=2024-01" / "other.parquet"
        no_manifest_file = cur2 / "data" / "BILLING_PERIOD=2024-02" / "fallback.parquet"
        for path in (manifest_chosen, not_in_manifest, no_manifest_file):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"")
        manifest = cur2 / "metadata" / "BILLING_PERIOD=2024-01" / "curgen-cur2-Manifest.json"
        manifest.parent.mkdir(parents=True, exist_ok=True)
        manifest.write_text(
            json.dumps({"dataFiles": ["data/BILLING_PERIOD=2024-01/manifest-chosen.parquet"]}),
            encoding="utf-8",
        )

        assert cur2_parquet_files(tmp_path) == [manifest_chosen, no_manifest_file]

    def test_old_non_partition_layout_uses_top_level_manifest_when_present(
        self, tmp_path: Path
    ) -> None:
        cur2 = tmp_path / "cur2"
        chosen = cur2 / "custom" / "chosen.parquet"
        other = cur2 / "other" / "other.parquet"
        for path in (chosen, other):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"")
        manifest = cur2 / "metadata" / "BILLING_PERIOD=2024-01" / "curgen-cur2-Manifest.json"
        manifest.parent.mkdir(parents=True, exist_ok=True)
        manifest.write_text(
            json.dumps({"dataFiles": ["custom/chosen.parquet"]}),
            encoding="utf-8",
        )

        assert cur2_parquet_files(tmp_path) == [chosen]

    def test_fallback_to_parquet_glob_preserves_existing_behavior(self, tmp_path: Path) -> None:
        first = tmp_path / "cur2" / "a" / "x.parquet"
        second = tmp_path / "cur2" / "b" / "x.parquet"
        for path in (first, second):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"")
        assert cur2_parquet_files(tmp_path) == [first, second]

    def test_malformed_manifest_data_files_rejected(self, tmp_path: Path) -> None:
        cur2 = tmp_path / "cur2"
        period_file = cur2 / "data" / "BILLING_PERIOD=2024-01" / "x.parquet"
        period_file.parent.mkdir(parents=True, exist_ok=True)
        period_file.write_bytes(b"")
        manifest = cur2 / "metadata" / "BILLING_PERIOD=2024-01" / "curgen-cur2-Manifest.json"
        manifest.parent.mkdir(parents=True, exist_ok=True)

        manifest.write_text(json.dumps({"dataFiles": "not-a-list"}), encoding="utf-8")
        with pytest.raises(ValueError, match="non-list dataFiles"):
            cur2_parquet_files(tmp_path)

        manifest.write_text(json.dumps({"dataFiles": [123]}), encoding="utf-8")
        with pytest.raises(ValueError, match="non-string data file entry"):
            cur2_parquet_files(tmp_path)


def test_restated_snapshot_dataclass_is_frozen() -> None:
    snapshot = RestatedSnapshot(
        index=0,
        time=JAN,
        final=False,
        invoiced=False,
        execution_id="abcd1234",
    )
    with pytest.raises(AttributeError):
        snapshot.index = 1  # type: ignore[misc]
