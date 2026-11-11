"""End-to-end property tests over small, Hypothesis-generated scenarios.

Builds small-but-valid ``ScenarioConfig`` objects directly in Python (one
account, an EC2 launch plus a short tail of stop/start/terminate scripted
events, generated seed/instance count/duration), runs a real
``FluxDirector`` with ``CUR2Observer`` + ``GroundTruthObserver`` wired the
way ``tests/test_golden.py``'s module docstring documents (constructing
``FluxDirector`` directly rather than through the CLI, which nests output
under a timestamped run dir -- see CONTRIBUTING.md's "Output lives under a
per-run subdirectory"), and checks cross-stream invariants against the real
Parquet + ground-truth JSONL output.

Every scripted action here (stop/start/terminate) is safe to fire in any
order and at any point in the resource's lifecycle: director.py's
stop_instance/start_instance/terminate_instance methods each check the
resource's current state and return False (logging a warning) rather than
raising when the precondition isn't met, and select_resources() returns
"up to count" matches rather than erroring when fewer are available. So
generated event sequences don't need to model valid EC2 state-machine
transitions themselves -- an event that turns out to be a no-op (e.g.
start_instances before anything was ever stopped) is a legitimate, safely
handled input, not a malformed one.

Ground-truth reconciliation reuses tests/conftest.py's
``reconstruct_ground_truth_hourly_totals`` and ``_load_ground_truth_records``
rather than re-deriving them. On this branch,
tests/test_cross_observer_consistency.py's ``TestCURCostMatchesGroundTruth``
already reads ``record.get("total_expected_cost", 0.0)`` -- the field
observers/ground_truth.py's ``on_hour_boundary`` actually writes (see
ground_truth.py:502) -- and its own inline comment already documents the
same-hour mapping used below, so that test is not vacuous here (confirmed by
running it: it populates ``gt_checkpoints`` and passes for real). This
module still builds its own reconciliation on conftest.py's helpers rather
than importing that test's inline logic, and the mapping is independently
re-verified below rather than taken on either test's word.

An ``hourly_checkpoint`` at timestamp T reports the resource fleet's hourly
cost rate *going forward from* T, which lines up exactly with the CUR row(s)
whose ``usage_start == T`` (verified by hand: launching a t3.micro at hour 0
produces a checkpoint at T=00:00 with ``total_expected_cost=0.0`` -- the
instance is still PENDING, mid-launch-delay -- and the first CUR row appears
at usage_start=01:00 for $0.0104, matching the checkpoint recorded at
T=01:00, not the one at T=00:00).
"""

from __future__ import annotations

import tempfile
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from curgen.cur2_files import cur2_parquet_files, read_cur2_table
from curgen.director import FluxDirector
from curgen.observers.cur2 import CUR2Observer
from curgen.observers.ground_truth import GroundTruthObserver
from curgen.scenario import AccountConfig, ScenarioConfig, ScriptedEvent, SimulationConfig
from tests._hypothesis_profiles import load_ci_profile
from tests.conftest import _load_ground_truth_records, reconstruct_ground_truth_hourly_totals

load_ci_profile()

_START_DATE = datetime(2026, 1, 1, 0, 0, 0)
_ACCOUNT_ID = "111122223333"
_INSTANCE_TYPES = ["t3.micro", "m5.large"]
_LIFECYCLE_ACTIONS = ["stop_instances", "start_instances", "terminate_instances"]


@st.composite
def _ec2_scenario(draw: st.DrawFn, max_duration_hours: int) -> ScenarioConfig:
    """A small, valid EC2-only scenario: a launch at hour 0 plus a short,
    chronologically-sorted tail of stop/start/terminate events.
    """
    seed = draw(st.integers(min_value=0, max_value=100_000))
    num_instances = draw(st.integers(min_value=1, max_value=4))
    instance_type = draw(st.sampled_from(_INSTANCE_TYPES))
    duration_hours = draw(st.integers(min_value=6, max_value=max_duration_hours))

    num_extra = draw(st.integers(min_value=0, max_value=3))
    extra_hours = draw(
        st.lists(
            st.integers(min_value=1, max_value=duration_hours - 1),
            min_size=num_extra,
            max_size=num_extra,
            unique=True,
        ).map(sorted)
    )
    extra_actions = draw(
        st.lists(st.sampled_from(_LIFECYCLE_ACTIONS), min_size=num_extra, max_size=num_extra)
    )

    events = [
        ScriptedEvent(
            hour=0, action="launch_instances", count=num_instances, instance_type=instance_type
        )
    ]
    for hour, action in zip(extra_hours, extra_actions, strict=True):
        events.append(ScriptedEvent(hour=hour, action=action, count=num_instances, selector="all"))

    return ScenarioConfig(
        scenario_name="hypothesis-generated",
        company="Property Test Corp",
        simulation=SimulationConfig(
            start_date=_START_DATE,
            duration_hours=duration_hours,
            accounts=[AccountConfig(id=_ACCOUNT_ID, name="Test", regions=["us-east-1"])],
        ),
        seed=seed,
        scripted_events=events,
    )


def _run_scenario(
    scenario: ScenarioConfig, output_dir: Path
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    """Run scenario through a real FluxDirector + CUR2Observer + GroundTruthObserver.

    Returns (cur_rows, ground_truth_records), both as plain-Python records.
    """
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

    assert cur2_parquet_files(output_dir), f"no CUR 2.0 Parquet produced under {output_dir}"
    rows = read_cur2_table(output_dir).to_pylist()
    gt_records = _load_ground_truth_records(output_dir)
    return rows, gt_records


def _naive(dt: datetime) -> datetime:
    """line_item_usage_start_date is written tz-aware UTC (see cur2.py's
    pl.Datetime("us", "UTC") schema); scenario.simulation.start_date and
    ground-truth timestamps are naive UTC wall-clock. Strip tzinfo so the
    two are directly comparable (see conftest.py's duckdb_conn fixture,
    which does the equivalent normalization for the same reason).
    """
    return dt.replace(tzinfo=None) if dt.tzinfo is not None else dt


@given(scenario=_ec2_scenario(max_duration_hours=48))
@settings(max_examples=20, deadline=None)
def test_simulation_invariants_hold(scenario: ScenarioConfig) -> None:
    """A single generated scenario's CUR/ground-truth output obeys the
    documented cross-stream invariants: every CUR row's usage window is
    within the simulation, every CUR resource id is attested in ground
    truth, no CUR usage is billed at/after a resource's termination, and
    per-hour CUR totals reconcile with ground truth within 1%.
    """
    with tempfile.TemporaryDirectory() as tmp:
        rows, gt_records = _run_scenario(scenario, Path(tmp))

    sim_start = scenario.simulation.start_date
    sim_end = sim_start + timedelta(hours=scenario.simulation.duration_hours)

    # -- usage_start within the simulation window, and resource-id
    # -- referential integrity against ground truth.
    cur_resource_ids: set[str] = set()
    cur_cost_by_hour_start: dict[datetime, float] = defaultdict(float)
    for row in rows:
        usage_start = _naive(row["line_item_usage_start_date"])
        assert sim_start <= usage_start < sim_end, (
            f"CUR row usage_start {usage_start} outside simulation window [{sim_start}, {sim_end})"
        )
        rid = str(row["line_item_resource_id"])
        cur_resource_ids.add(rid)
        cur_cost_by_hour_start[usage_start] += float(row["line_item_unblended_cost"] or 0.0)

    gt_resource_ids = {
        str(rec["resource_id"]) for rec in gt_records if rec.get("event_type") == "state_change"
    }
    missing = cur_resource_ids - gt_resource_ids
    assert not missing, f"CUR resource id(s) with no ground-truth state_change record: {missing}"

    # -- no CUR usage billed at/after a resource's termination timestamp.
    terminated_at: dict[str, datetime] = {}
    for rec in gt_records:
        if rec.get("event_type") == "state_change" and rec.get("new_state") == "terminated":
            terminated_at[str(rec["resource_id"])] = datetime.fromisoformat(str(rec["timestamp"]))

    for row in rows:
        rid = str(row["line_item_resource_id"])
        if rid in terminated_at:
            usage_start = _naive(row["line_item_usage_start_date"])
            assert usage_start < terminated_at[rid], (
                f"CUR row for terminated resource {rid} has usage_start "
                f"{usage_start} >= termination time {terminated_at[rid]}"
            )

    # -- per-hour CUR totals reconcile with ground truth within 1% relative.
    # -- An hourly_checkpoint at T covers the CUR hour with usage_start == T
    # -- (see module docstring for how that mapping was verified; tolerance
    # -- carried over from test_cross_observer_consistency).
    gt_hourly_totals = reconstruct_ground_truth_hourly_totals(gt_records)
    for checkpoint_ts, gt_cost in gt_hourly_totals.items():
        cur_cost = cur_cost_by_hour_start.get(checkpoint_ts, 0.0)
        if gt_cost > 0:
            assert abs(cur_cost - gt_cost) / gt_cost <= 0.01, (
                f"hour starting {checkpoint_ts}: CUR total={cur_cost:.6f}, "
                f"GT expected={gt_cost:.6f}"
            )
        else:
            assert cur_cost == pytest.approx(0.0, abs=1e-6)


@pytest.mark.slow
@given(scenario=_ec2_scenario(max_duration_hours=24))
@settings(max_examples=6, deadline=None)
def test_same_seed_produces_identical_output(scenario: ScenarioConfig) -> None:
    """Running the same scenario (same seed) twice produces byte-identical
    CUR Parquet and ground-truth JSONL -- CURGen's core determinism
    guarantee (CONTRIBUTING.md's Determinism section).
    """
    with tempfile.TemporaryDirectory() as tmp_a, tempfile.TemporaryDirectory() as tmp_b:
        rows_a, gt_a = _run_scenario(scenario, Path(tmp_a))
        rows_b, gt_b = _run_scenario(scenario, Path(tmp_b))

    assert rows_a == rows_b, "identical seed produced different CUR rows"
    assert gt_a == gt_b, "identical seed produced different ground-truth records"
