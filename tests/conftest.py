"""Shared pytest fixtures for CURGen's test suite.

Currently holds the DuckDB reconciliation fixtures: a real
``FluxDirector`` run of ``cost_change_detection.yaml`` (seed 42) with
``output.cur.version: 2``, producing genuine CUR 2.0 Parquet and ground-truth
JSONL on disk, exposed as a DuckDB connection so
``tests/test_duckdb_reconciliation.py`` can reconcile them with SQL instead of
hand-rolled Python aggregation.

Before this fixture, nothing exercised ``CUR2Observer`` through a real
director run —
``tests/test_cur2_observer.py`` constructs the observer directly against a
hand-built ``IntervalLedger``. Ground truth writes summed per-resource-hour
costs via ``state_change``/``hourly_checkpoint`` records, not per-resource-hour
rows directly, so :func:`reconstruct_ground_truth_resource_hours` rebuilds the
per-resource-hour answer key independently (from the raw event-delta stream,
not from the interval ledger CUR 2.0 itself consumes) and cross-checks it
against the official hourly aggregate before tests trust it.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import duckdb
import pyarrow as pa
import pytest

from curgen.cur2_files import cur2_parquet_files
from curgen.director import FluxDirector
from curgen.observers.cur2 import CUR2Observer
from curgen.observers.ground_truth import GroundTruthObserver
from curgen.scenario import ScenarioConfig, load_scenario

CUR2_SCENARIO_PATH = (
    Path(__file__).parent.parent / "scenarios" / "teaching" / "cost_change_detection.yaml"
)


def pytest_addoption(parser: pytest.Parser) -> None:
    """Register the golden-fixture regeneration flags.

    Rewrites ``tests/golden/expected/cur2/cur2_summary.json`` from a fresh
    director run. Invoked as part of the documented regeneration procedure in
    ``tests/test_golden.py``'s module docstring; see that module and
    ``tests/golden_summary.py`` for why the sidecar exists.
    """
    parser.addoption(
        "--regen-golden-sidecar",
        action="store_true",
        default=False,
        help="Rewrite the golden CUR 2.0 text sidecar from a fresh run.",
    )
    parser.addoption(
        "--regen-golden-focus",
        action="store_true",
        default=False,
        help=(
            "Rewrite the golden FOCUS fixture and its text sidecar from a fresh run "
            "(see tests/test_golden_focus.py)."
        ),
    )


@dataclass(frozen=True)
class CUR2Run:
    """A completed real CUR 2.0 director run."""

    output_dir: Path
    scenario: ScenarioConfig
    parquet_paths: list[Path]
    ground_truth_records: list[dict[str, object]]


def _load_ground_truth_records(output_dir: Path) -> list[dict[str, object]]:
    gt_dir = output_dir / "ground_truth"
    records: list[dict[str, object]] = []
    for path in sorted(gt_dir.glob("*.jsonl")):
        for line in path.read_text().splitlines():
            line = line.strip()
            if line:
                records.append(json.loads(line))
    return records


@pytest.fixture(scope="session")
def cur2_run(tmp_path_factory: pytest.TempPathFactory) -> CUR2Run:
    """Run the real director with ``output.cur.version: 2``.

    Uses ``cost_change_detection.yaml`` at seed 42 — the same scenario the
    golden fixtures use — constructing ``FluxDirector`` directly in Python
    per the golden-fixture regeneration procedure documented in
    ``tests/test_golden.py``'s module docstring, rather than through
    ``uv run curgen run`` (which nests output under a timestamped run dir).
    """
    output_dir = tmp_path_factory.mktemp("cur2_reconciliation")
    scenario = load_scenario(str(CUR2_SCENARIO_PATH))

    director = FluxDirector(scenario=scenario, output_dir=output_dir)

    cur2_observer = CUR2Observer(
        output_dir=output_dir,
        world_state=director.world,
        pricing_loader=director.pricing_loader,
        interval_ledger=director.interval_ledger,
        scenario=scenario,
    )
    ground_truth_observer = GroundTruthObserver(
        output_dir=output_dir,
        world_state=director.world,
        pricing_loader=director.pricing_loader,
    )
    director.add_observer(cur2_observer)
    director.add_observer(ground_truth_observer)
    director.run()

    parquet_paths = cur2_parquet_files(output_dir)
    assert parquet_paths, f"CUR 2.0 run produced no Parquet under {output_dir}"

    return CUR2Run(
        output_dir=output_dir,
        scenario=scenario,
        parquet_paths=parquet_paths,
        ground_truth_records=_load_ground_truth_records(output_dir),
    )


def reconstruct_ground_truth_resource_hours(
    records: list[dict[str, object]],
    sim_start: datetime,
    duration_hours: int,
) -> list[tuple[str, int, float]]:
    """Rebuild per-resource-hour ground-truth cost from the raw event stream.

    Ground truth only ever writes two record shapes: ``state_change`` (a
    signed hourly-rate delta for one resource) and ``hourly_checkpoint`` (the
    *aggregate* rate across all resources at an hour boundary). Neither is a
    per-resource-hour row, so this integrates the per-resource delta stream
    into a step function of "current hourly rate" and samples it at each hour
    boundary — independently of the billing-interval ledger CUR 2.0 itself
    renders from, so it is a genuine cross-check rather than a restatement.

    Args:
        records: Parsed ground-truth JSONL records (any order).
        sim_start: The simulation's start timestamp (hour 0).
        duration_hours: Number of hourly boundaries to sample.

    Returns:
        One ``(resource_id, hour, cost)`` tuple per resource per hour in which
        that resource carried a non-zero billable rate.
    """
    changes_by_resource: dict[str, list[tuple[datetime, float]]] = {}
    for rec in records:
        if rec.get("event_type") != "state_change":
            continue
        resource_id = str(rec["resource_id"])
        timestamp = datetime.fromisoformat(str(rec["timestamp"]).removesuffix("Z"))
        cost_delta = float(rec["cost_delta"])  # type: ignore[arg-type]
        changes_by_resource.setdefault(resource_id, []).append((timestamp, cost_delta))

    rate_timeline: dict[str, list[tuple[datetime, float]]] = {}
    for resource_id, changes in changes_by_resource.items():
        changes.sort(key=lambda pair: pair[0])
        running_rate = 0.0
        timeline: list[tuple[datetime, float]] = []
        for timestamp, delta in changes:
            running_rate += delta
            timeline.append((timestamp, running_rate))
        rate_timeline[resource_id] = timeline

    result: list[tuple[str, int, float]] = []
    for resource_id, timeline in rate_timeline.items():
        for hour in range(duration_hours):
            boundary = sim_start + timedelta(hours=hour)
            rate = 0.0
            for timestamp, running_rate in timeline:
                if timestamp <= boundary:
                    rate = running_rate
                else:
                    break
            if abs(rate) > 1e-12:
                result.append((resource_id, hour, rate))
    return result


def reconstruct_ground_truth_hourly_totals(
    records: list[dict[str, object]],
) -> dict[datetime, float]:
    """Read the official aggregate per-hour cost from ``hourly_checkpoint`` records."""
    totals: dict[datetime, float] = {}
    for rec in records:
        if rec.get("event_type") == "hourly_checkpoint":
            timestamp = datetime.fromisoformat(str(rec["timestamp"]).removesuffix("Z"))
            totals[timestamp] = float(rec["total_expected_cost"])  # type: ignore[arg-type]
    return totals


@pytest.fixture(scope="session")
def cur2_ground_truth_resource_hours(cur2_run: CUR2Run) -> list[tuple[str, int, float]]:
    """Per-resource-hour ground truth, reconstructed and self-consistency-checked."""
    sim_start = cur2_run.scenario.simulation.start_date
    duration_hours = cur2_run.scenario.simulation.duration_hours
    resource_hours = reconstruct_ground_truth_resource_hours(
        cur2_run.ground_truth_records, sim_start, duration_hours
    )

    # Self-consistency check: the reconstruction must roll up to the same
    # totals as the officially-written hourly_checkpoint aggregate, or the
    # reconstruction itself (not CUR 2.0) is broken.
    official_hourly = reconstruct_ground_truth_hourly_totals(cur2_run.ground_truth_records)
    reconstructed_hourly: dict[int, float] = {}
    for _resource_id, hour, cost in resource_hours:
        reconstructed_hourly[hour] = reconstructed_hourly.get(hour, 0.0) + cost

    for hour in range(duration_hours):
        boundary = sim_start + timedelta(hours=hour)
        expected = official_hourly.get(boundary)
        if expected is None:
            continue
        actual = reconstructed_hourly.get(hour, 0.0)
        assert actual == pytest.approx(expected, abs=1e-6), (
            f"Ground-truth reconstruction diverges from the official "
            f"hourly_checkpoint at hour {hour} ({boundary}): "
            f"reconstructed={actual}, official={expected}"
        )

    return resource_hours


@pytest.fixture()
def duckdb_conn(
    cur2_run: CUR2Run,
    cur2_ground_truth_resource_hours: list[tuple[str, int, float]],
) -> Iterator[duckdb.DuckDBPyConnection]:
    """DuckDB connection with the real CUR 2.0 Parquet and reconstructed
    per-resource-hour ground truth loaded as queryable relations.

    - ``cur2``: a view over the emitted Parquet, with a derived ``usage_hour``
      integer column (hours since the scenario's simulation start) so it can
      be joined against ground truth without timestamp/timezone gymnastics.
    - ``ground_truth_resource_hourly``: one row per ``(resource_id, hour,
      cost)`` from the independent reconstruction above.
    """
    conn = duckdb.connect()
    # Pin the session timezone to UTC: the director's simulation clock and
    # every timestamp it emits are UTC wall-clock, but DuckDB's default
    # session timezone is the host's local zone, and casting a TIMESTAMPTZ
    # column shifts it into session-local wall-clock — comparing that against
    # a naive UTC literal silently shifts every hour bucket by the host's
    # UTC offset.
    conn.execute("SET TimeZone='UTC'")
    sim_start_iso = cur2_run.scenario.simulation.start_date.strftime("%Y-%m-%d %H:%M:%S")
    cur2_files = ", ".join(f"'{path.as_posix()}'" for path in cur2_run.parquet_paths)
    conn.execute(
        f"""
        CREATE VIEW cur2 AS
        SELECT
            *,
            CAST(
                date_diff(
                    'hour',
                    TIMESTAMPTZ '{sim_start_iso}+00',
                    line_item_usage_start_date
                )
                AS BIGINT
            ) AS usage_hour
        FROM read_parquet([{cur2_files}], hive_partitioning=false)
        """
    )

    gt_table = pa.table(
        {
            "resource_id": [row[0] for row in cur2_ground_truth_resource_hours],
            "hour": [row[1] for row in cur2_ground_truth_resource_hours],
            "cost": [row[2] for row in cur2_ground_truth_resource_hours],
        }
    )
    conn.register("ground_truth_resource_hourly_raw", gt_table)
    conn.execute(
        "CREATE TABLE ground_truth_resource_hourly AS "
        "SELECT * FROM ground_truth_resource_hourly_raw"
    )
    conn.unregister("ground_truth_resource_hourly_raw")

    yield conn
    conn.close()
