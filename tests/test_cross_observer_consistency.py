"""Cross-observer consistency tests for CURGen.

Verifies that the CUR and GroundTruth data streams agree with each other
when produced from the same simulation: ground truth is the answer key, so
it must describe exactly what CUR bills.

All tests are marked @pytest.mark.slow and share a single session-scoped
fixture that generates data once.
"""

from __future__ import annotations

import json
import tempfile
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.observers import GroundTruthObserver
from curgen.observers.cur2 import CUR2Observer
from curgen.scenario import load_scenario

# ---------------------------------------------------------------------------
# Scenario path — use the teaching scenario (small, fast, deterministic)
# ---------------------------------------------------------------------------
SCENARIO_PATH = (
    Path(__file__).parent.parent / "scenarios" / "teaching" / "cost_change_detection.yaml"
)

# ---------------------------------------------------------------------------
# Data loading helpers
# ---------------------------------------------------------------------------


def load_cur_rows(data_dir: Path) -> list[dict[str, Any]]:
    """Load all CUR 2.0 rows from the emitted Parquet output."""
    return read_cur2_table(data_dir).to_pylist()


def _naive(dt: datetime) -> datetime:
    """Strip tzinfo from a CUR 2.0 timestamp for comparison with naive sim times."""
    return dt.replace(tzinfo=None)


def load_ground_truth_records(data_dir: Path) -> list[dict[str, Any]]:
    """Load all ground truth records."""
    gt_dir = data_dir / "ground_truth"
    if not gt_dir.exists():
        return []
    records: list[dict[str, Any]] = []
    for f in sorted(gt_dir.glob("*.jsonl")):
        for line in f.read_text().strip().split("\n"):
            line = line.strip()
            if line:
                records.append(json.loads(line))
    return records


# ---------------------------------------------------------------------------
# Extraction helpers
# ---------------------------------------------------------------------------


def parse_timestamp(ts_str: str) -> datetime:
    """Parse an ISO 8601 timestamp string with optional trailing Z."""
    ts_str = ts_str.rstrip("Z")
    # Handle both with and without microseconds
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%S.%f"):
        try:
            return datetime.strptime(ts_str, fmt)
        except ValueError:
            continue
    raise ValueError(f"Cannot parse timestamp: {ts_str}")


# ---------------------------------------------------------------------------
# Session-scoped fixture: generate data once, share across all tests
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
def simulation_output_dir() -> Path:
    """Run the teaching scenario once and return the output directory.

    The directory persists for the entire test session.
    """
    tmpdir = tempfile.mkdtemp(prefix="curgen_b2_")
    output_dir = Path(tmpdir)

    scenario = load_scenario(str(SCENARIO_PATH))

    director = FluxDirector(scenario=scenario, output_dir=output_dir)

    cur_observer = CUR2Observer(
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

    director.add_observer(cur_observer)
    director.add_observer(ground_truth_observer)

    director.run()

    return output_dir


@pytest.fixture(scope="session")
def cur_rows(simulation_output_dir: Path) -> list[dict[str, str]]:
    """All CUR CSV rows from the simulation."""
    return load_cur_rows(simulation_output_dir)


@pytest.fixture(scope="session")
def ground_truth_records(simulation_output_dir: Path) -> list[dict[str, Any]]:
    """All ground truth records from the simulation."""
    return load_ground_truth_records(simulation_output_dir)


# ---------------------------------------------------------------------------
# Sanity checks — ensure we actually got data from both observers
# ---------------------------------------------------------------------------


@pytest.mark.slow
class TestDataPresence:
    """Verify both output streams produced data."""

    def test_cur_has_rows(self, cur_rows: list[dict[str, Any]]) -> None:
        assert len(cur_rows) > 0, "CUR produced no rows"

    def test_ground_truth_has_records(self, ground_truth_records: list[dict[str, Any]]) -> None:
        assert len(ground_truth_records) > 0, "GroundTruth produced no records"


# ---------------------------------------------------------------------------
# Check 2: Terminated resources stop appearing in CUR
# ---------------------------------------------------------------------------


@pytest.mark.slow
class TestTerminatedResourcesStopBilling:
    """After termination/stop, a resource should not appear in CUR for
    subsequent billing hours (the current partial hour is acceptable)."""

    def test_terminated_resources_not_billed_after_termination(
        self,
        cur_rows: list[dict[str, Any]],
        ground_truth_records: list[dict[str, Any]],
    ) -> None:
        # Build a map of resource_id -> termination/stop timestamp. A
        # running -> stopping transition is where both stop and terminate
        # begin, i.e. the moment the StopInstances API call happens.
        termination_times: dict[str, datetime] = {}
        for record in ground_truth_records:
            if (
                record.get("event_type") == "state_change"
                and record.get("previous_state") == "running"
                and record.get("new_state") == "stopping"
            ):
                rid = record.get("resource_id", "")
                ts_str = record.get("timestamp", "")
                if rid and ts_str:
                    ts = parse_timestamp(ts_str)
                    # Keep the earliest termination time
                    if rid not in termination_times or ts < termination_times[rid]:
                        termination_times[rid] = ts

        if not termination_times:
            pytest.skip("No termination/stop events in this scenario")

        # Check CUR rows — any row for a terminated resource must have
        # usage_start BEFORE or EQUAL to the termination hour
        violations: list[str] = []
        for row in cur_rows:
            rid = row.get("line_item_resource_id", "").strip()
            if rid not in termination_times:
                continue

            usage_start_dt = row.get("line_item_usage_start_date")
            if not usage_start_dt:
                continue
            usage_start = _naive(usage_start_dt)

            term_time = termination_times[rid]
            # Allow the hour in which termination occurred
            # The billing hour starting at or after termination should not exist
            term_hour_start = term_time.replace(minute=0, second=0, microsecond=0)
            # If termination happened exactly on the hour, that hour is the cutoff
            # If mid-hour, the next full hour is the cutoff
            if term_time == term_hour_start:
                cutoff = term_hour_start
            else:
                cutoff = term_hour_start + timedelta(hours=1)

            if usage_start >= cutoff:
                violations.append(
                    f"Resource {rid} terminated at {term_time.isoformat()} "
                    f"but billed for hour starting {usage_start.isoformat()}"
                )

        assert violations == [], (
            f"Found {len(violations)} CUR row(s) billing terminated resources "
            f"after termination:\n" + "\n".join(violations[:10])
        )


# ---------------------------------------------------------------------------
# Check 3: Resource IDs are consistent across CUR and GroundTruth
# ---------------------------------------------------------------------------


@pytest.mark.slow
class TestResourceIdConsistency:
    """Resource IDs should use the same format across CUR and GroundTruth."""

    def test_ec2_id_format_consistent(
        self,
        cur_rows: list[dict[str, Any]],
        ground_truth_records: list[dict[str, Any]],
    ) -> None:
        """All EC2 IDs should start with 'i-' across all streams."""
        # CUR EC2 IDs
        cur_ec2_ids: set[str] = set()
        for row in cur_rows:
            if row.get("line_item_product_code") == "AmazonEC2":
                rid = row.get("line_item_resource_id", "").strip()
                if rid:
                    cur_ec2_ids.add(rid)

        # GroundTruth EC2 IDs
        gt_ec2_ids: set[str] = set()
        for record in ground_truth_records:
            if record.get("resource_type") == "ec2" and record.get("event_type") == "state_change":
                rid = record.get("resource_id", "")
                if rid:
                    gt_ec2_ids.add(rid)

        # Verify all IDs have the i- prefix
        all_id_sets = {
            "CUR": cur_ec2_ids,
            "GroundTruth": gt_ec2_ids,
        }
        for source, ids in all_id_sets.items():
            bad_ids = {rid for rid in ids if not rid.startswith("i-")}
            assert bad_ids == set(), (
                f"{source} contains EC2 IDs that don't start with 'i-': {sorted(bad_ids)[:5]}"
            )

    def test_same_ec2_ids_across_all_streams(
        self,
        cur_rows: list[dict[str, Any]],
        ground_truth_records: list[dict[str, Any]],
    ) -> None:
        """Every EC2 ID billed in CUR should be known to GroundTruth."""
        # CUR EC2 IDs
        cur_ec2_ids: set[str] = set()
        for row in cur_rows:
            if row.get("line_item_product_code") == "AmazonEC2":
                rid = row.get("line_item_resource_id", "").strip()
                if rid:
                    cur_ec2_ids.add(rid)

        # GroundTruth EC2 state_change IDs
        gt_ec2_ids: set[str] = set()
        for record in ground_truth_records:
            if record.get("resource_type") == "ec2" and record.get("event_type") == "state_change":
                rid = record.get("resource_id", "")
                if rid:
                    gt_ec2_ids.add(rid)

        cur_not_in_gt = cur_ec2_ids - gt_ec2_ids
        assert cur_not_in_gt == set(), (
            f"{len(cur_not_in_gt)} EC2 ID(s) in CUR but not in GroundTruth: "
            f"{sorted(cur_not_in_gt)[:5]}"
        )


# ---------------------------------------------------------------------------
# Check 4: Timestamps are temporally ordered and within simulation bounds
# ---------------------------------------------------------------------------


@pytest.mark.slow
class TestTemporalOrdering:
    """Timestamps should be ordered and within the simulation period."""

    def test_cur_billing_periods_within_simulation(
        self,
        cur_rows: list[dict[str, Any]],
    ) -> None:
        """CUR usage start/end dates should fall within the simulation window."""
        sim_start = datetime(2024, 1, 1, 0, 0, 0)
        sim_end = datetime(2024, 1, 4, 0, 0, 0)

        violations: list[str] = []
        for row in cur_rows:
            start_dt = row.get("line_item_usage_start_date")
            end_dt = row.get("line_item_usage_end_date")
            if not start_dt or not end_dt:
                continue

            start = _naive(start_dt)
            end = _naive(end_dt)

            if start < sim_start or end > sim_end:
                violations.append(
                    f"CUR row for {row.get('line_item_resource_id', '?')}: "
                    f"period [{start.isoformat()}, {end.isoformat()}] outside simulation window"
                )

        assert violations == [], (
            f"{len(violations)} CUR row(s) have timestamps outside the "
            f"simulation period:\n" + "\n".join(violations[:10])
        )

    def test_cur_billing_periods_are_sequential(
        self,
        cur_rows: list[dict[str, Any]],
    ) -> None:
        """For each resource, CUR billing periods should be sequential 1-hour windows."""
        # Group CUR rows by resource_id
        rows_by_resource: dict[str, list[tuple[datetime, datetime]]] = defaultdict(list)
        for row in cur_rows:
            rid = row.get("line_item_resource_id", "").strip()
            start_dt = row.get("line_item_usage_start_date")
            end_dt = row.get("line_item_usage_end_date")
            if rid and start_dt and end_dt:
                rows_by_resource[rid].append((_naive(start_dt), _naive(end_dt)))

        violations: list[str] = []
        for rid, periods in rows_by_resource.items():
            # Sort by start time
            periods.sort(key=lambda p: p[0])

            for start, end in periods:
                # Each period should be exactly 1 hour
                expected_end = start + timedelta(hours=1)
                if end != expected_end:
                    violations.append(
                        f"Resource {rid}: period [{start.isoformat()}, "
                        f"{end.isoformat()}] is not a 1-hour window"
                    )

            # Check for duplicate billing periods
            starts = [p[0] for p in periods]
            if len(starts) != len(set(starts)):
                violations.append(f"Resource {rid}: has duplicate billing periods")

        assert violations == [], f"{len(violations)} CUR billing period issue(s):\n" + "\n".join(
            violations[:10]
        )


# ---------------------------------------------------------------------------
# Check 5: CUR total cost matches GroundTruth hourly checkpoints
# ---------------------------------------------------------------------------


@pytest.mark.slow
class TestCURCostMatchesGroundTruth:
    """The total CUR cost for each hour should match the GroundTruth
    hourly checkpoint expected cost."""

    def test_hourly_cur_total_approximates_ground_truth(
        self,
        cur_rows: list[dict[str, Any]],
        ground_truth_records: list[dict[str, Any]],
    ) -> None:
        """Per-hour CUR cost totals should approximate GroundTruth checkpoints."""
        # Sum CUR costs per hour
        cur_cost_by_hour: dict[str, float] = defaultdict(float)
        for row in cur_rows:
            start_dt = row.get("line_item_usage_start_date")
            cost = row.get("line_item_unblended_cost", 0.0)
            if start_dt:
                start_key = _naive(start_dt).strftime("%Y-%m-%dT%H:%M:%SZ")
                cur_cost_by_hour[start_key] += cost or 0.0

        # Extract GT hourly checkpoint costs
        gt_checkpoints: dict[str, float] = {}
        for record in ground_truth_records:
            if record.get("event_type") == "hourly_checkpoint":
                ts = record.get("timestamp", "")
                expected_cost = record.get("total_expected_cost", 0.0)
                if ts and expected_cost is not None:
                    gt_checkpoints[ts] = float(expected_cost)

        if not gt_checkpoints:
            pytest.skip("No hourly checkpoints in ground truth")

        # Compare costs for matching hours
        mismatches: list[str] = []
        for gt_ts, gt_cost in sorted(gt_checkpoints.items()):
            # The GT checkpoint at time T snapshots the resources billable at T,
            # i.e. the cost about to be incurred over [T, T+1) -- the same window
            # a CUR row with usage_start == T covers. So the mapping is
            # same-hour, not shifted.
            gt_dt = parse_timestamp(gt_ts)
            cur_start = gt_dt.strftime("%Y-%m-%dT%H:%M:%SZ")

            cur_cost = cur_cost_by_hour.get(cur_start, 0.0)

            if gt_cost > 0 and abs(cur_cost - gt_cost) / gt_cost > 0.01:
                mismatches.append(
                    f"Hour starting {cur_start}: CUR total={cur_cost:.6f}, "
                    f"GT expected={gt_cost:.6f}, diff={abs(cur_cost - gt_cost):.6f}"
                )

        assert mismatches == [], (
            f"{len(mismatches)} hour(s) where CUR total cost diverges from "
            f"GroundTruth by > 1%:\n" + "\n".join(mismatches[:10])
        )
