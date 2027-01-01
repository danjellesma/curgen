"""Baseline resources existed before the run: they bill from hour 0 and are not a change."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.models import EBSState, ResourceState
from curgen.observers import GroundTruthObserver
from curgen.observers.cur2 import CUR2Observer
from curgen.scenario import ScenarioConfig

START = datetime(2024, 1, 1)
HOURS = 6


@dataclass(frozen=True)
class _Run:
    director: FluxDirector
    cur_rows: list[dict[str, Any]]
    checkpoints: list[dict[str, Any]]
    changes: list[dict[str, Any]]


def _run(output_dir: Path, *, events: list[dict[str, Any]] | None = None, **baseline: Any) -> _Run:
    """Run six hours with demand variation off, so quantities stay as declared."""
    scenario = ScenarioConfig.model_validate(
        {
            "company": "Test Corp",
            "seed": 42,
            "simulation": {
                "start_date": START.isoformat(),
                "duration_hours": HOURS,
                "accounts": [{"id": "123456789012", "name": "test", "regions": ["us-east-1"]}],
            },
            "demand": {"enabled": False},
            "baseline": baseline,
            "scripted_events": events or [],
        }
    )
    director = FluxDirector(scenario=scenario, output_dir=output_dir)
    common = {
        "output_dir": output_dir,
        "world_state": director.world,
        "pricing_loader": director.pricing_loader,
    }
    director.add_observer(
        CUR2Observer(**common, interval_ledger=director.interval_ledger, scenario=scenario)
    )
    director.add_observer(GroundTruthObserver(**common))
    director.run()
    records = [
        json.loads(line)
        for path in sorted((output_dir / "ground_truth").glob("ground_truth_*.jsonl"))
        for line in path.read_text().splitlines()
    ]
    return _Run(
        director=director,
        cur_rows=read_cur2_table(output_dir).to_pylist(),
        checkpoints=[r for r in records if r["event_type"] == "hourly_checkpoint"],
        changes=[r for r in records if r["event_type"] != "hourly_checkpoint"],
    )


@pytest.mark.parametrize(
    ("section", "entry", "state", "billed"),
    [
        ("resources", {"service": "ec2"}, ResourceState.RUNNING, True),
        ("resources", {"service": "ec2", "state": "stopped"}, ResourceState.STOPPED, False),
        ("resources", {"service": "ebs"}, ResourceState.RUNNING, True),
        ("resources", {"service": "elb"}, ResourceState.ACTIVE, True),
        ("resources", {"service": "lambda"}, ResourceState.ACTIVE, True),
        ("resources", {"service": "dynamodb"}, ResourceState.ACTIVE, True),
        ("resources", {"service": "rds"}, ResourceState.ACTIVE, True),
        ("resources", {"service": "elasticache"}, ResourceState.ACTIVE, True),
        ("resources", {"service": "s3"}, ResourceState.ACTIVE, False),
        ("waste", {"type": "stopped_instances"}, ResourceState.STOPPED, False),
        ("waste", {"type": "unattached_ebs"}, ResourceState.RUNNING, True),
        ("waste", {"type": "unused_alb"}, ResourceState.ACTIVE, True),
        ("waste", {"type": "idle_rds"}, ResourceState.ACTIVE, True),
        ("waste", {"type": "idle_public_ipv4"}, ResourceState.ACTIVE, True),
    ],
    ids=lambda value: "-".join(map(str, value.values())) if isinstance(value, dict) else "",
)
def test_every_kind_is_backdated_and_bills_from_hour_0(
    tmp_path: Path, section: str, entry: dict[str, Any], state: ResourceState, billed: bool
) -> None:
    """A new S3 bucket is empty and a stopped instance has no compute, so neither costs."""
    run = _run(tmp_path, **{section: [entry | {"count": 2, "age_days": 30, "tags": {"a": "b"}}]})

    resources = run.director.world.get_all_resources()
    assert [(r.state, r.created_at, r.tags) for r in resources] == [
        (state, datetime(2023, 12, 2), {"a": "b"})
    ] * 2
    if entry.get("type") == "unattached_ebs":
        assert {r.ebs_state for r in resources} == {EBSState.AVAILABLE}  # type: ignore[attr-defined]

    hours_billed = {
        (row["line_item_resource_id"], row["line_item_usage_start_date"].hour)
        for row in run.cur_rows
        if row["line_item_unblended_cost"] > 0
    }
    assert len(hours_billed) == (2 * HOURS if billed else 0)


def test_baseline_is_a_steady_state_and_a_launch_is_a_change(tmp_path: Path) -> None:
    """Ground truth records nothing for the baseline, then exactly the launch's cost."""
    run = _run(
        tmp_path,
        resources=[{"service": "ec2", "count": 5, "instance_type": "t3.micro", "age_days": 30}],
        events=[{"hour": 3, "action": "launch_instances", "count": 3, "instance_type": "m5.large"}],
    )
    price = run.director.pricing_loader.get_hourly_price
    baseline = 5 * price("ec2", "us-east-1", "t3.micro")
    launched = 3 * price("ec2", "us-east-1", "m5.large")

    totals = [c["total_expected_cost"] for c in run.checkpoints]
    assert totals == pytest.approx([baseline] * 4 + [baseline + launched] * 2)
    deltas = [c["cost_delta_from_previous_hour"] for c in run.checkpoints]
    assert deltas == pytest.approx([0, 0, 0, 0, launched, 0])
    assert {r["resource_id"] for r in run.changes} == {
        r.id for r in run.director.world.get_all_resources() if r.created_at >= START
    }
