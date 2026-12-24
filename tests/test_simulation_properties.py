"""CUR 2.0 and ground truth agree on small generated scenarios.

Each example launches EC2 instances and then stops, starts or terminates them at random
hours. The director ignores an action whose precondition does not hold (starting an instance
that was never stopped), so the generated events need not form a valid lifecycle.

An ``hourly_checkpoint`` at time T is the cost of the hour starting at T, which is what the
CUR rows with ``usage_start == T`` bill. A launch at hour 0 therefore has a checkpoint of
zero at 00:00, while the instance is pending, and its first CUR row at 01:00.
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
    """CUR timestamps are aware UTC and parsed ground truth is made naive UTC; make them comparable."""
    return dt.replace(tzinfo=None) if dt.tzinfo is not None else dt


@given(scenario=_ec2_scenario(max_duration_hours=48))
@settings(max_examples=20, deadline=None)
def test_simulation_invariants_hold(scenario: ScenarioConfig) -> None:
    """Usage stays inside the run, belongs to a known resource, stops at termination, and
    costs what ground truth says, hour by hour.
    """
    with tempfile.TemporaryDirectory() as tmp:
        rows, gt_records = _run_scenario(scenario, Path(tmp))

    sim_start = scenario.simulation.start_date
    sim_end = sim_start + timedelta(hours=scenario.simulation.duration_hours)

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

    terminated_at: dict[str, datetime] = {}
    for rec in gt_records:
        if rec.get("event_type") == "state_change" and rec.get("new_state") == "terminated":
            terminated_at[str(rec["resource_id"])] = datetime.fromisoformat(
                str(rec["timestamp"]).removesuffix("Z")
            )

    for row in rows:
        rid = str(row["line_item_resource_id"])
        if rid in terminated_at:
            usage_start = _naive(row["line_item_usage_start_date"])
            assert usage_start < terminated_at[rid], (
                f"CUR row for terminated resource {rid} has usage_start "
                f"{usage_start} >= termination time {terminated_at[rid]}"
            )

    hourly = reconstruct_ground_truth_hourly_totals(gt_records)
    assert len(hourly) == scenario.simulation.duration_hours
    assert set(cur_cost_by_hour_start) <= set(hourly)
    for hour, expected in hourly.items():
        assert cur_cost_by_hour_start.get(hour, 0.0) == pytest.approx(expected, abs=1e-9), hour


@pytest.mark.slow
@given(scenario=_ec2_scenario(max_duration_hours=24))
@settings(max_examples=6, deadline=None)
def test_same_seed_produces_identical_output(scenario: ScenarioConfig) -> None:
    """The same scenario and seed give the same rows and records."""
    with tempfile.TemporaryDirectory() as tmp_a, tempfile.TemporaryDirectory() as tmp_b:
        rows_a, gt_a = _run_scenario(scenario, Path(tmp_a))
        rows_b, gt_b = _run_scenario(scenario, Path(tmp_b))

    assert rows_a == rows_b, "identical seed produced different CUR rows"
    assert gt_a == gt_b, "identical seed produced different ground-truth records"
