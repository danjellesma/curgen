"""Ground-truth ``cause`` attribution for non-scripted changes.

``GroundTruthObserver.on_state_change`` reads the cause stored on ``WorldState``
for the resource. A synchronous change runs under the director's active cause
(``"scripted_event"`` for scripted events, ``"stochastic_event"`` for stochastic
churn, ``"automatic_restart"`` for RDS's seven-day restart), and delayed
transitions inherit the cause that started them.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from curgen.director import FluxDirector
from curgen.observers.ground_truth import GroundTruthObserver
from curgen.stochastic import StochasticEvent
from curgen.world import WorldState
from tests.priced_run_helpers import tagged
from tests.service_helpers import ACCOUNT, REGION, make_director, run_events


def _records(output_dir: Path) -> list[dict[str, Any]]:
    """Read every JSONL record written under ``ground_truth/``."""
    return [
        json.loads(line)
        for path in sorted((output_dir / "ground_truth").glob("*.jsonl"))
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _state_changes(records: list[dict[str, Any]], resource_id: str) -> list[tuple[str, str, str]]:
    """Return ``(previous_state, new_state, cause)`` for one resource's state changes."""
    return [
        (record["previous_state"], record["new_state"], record["cause"])
        for record in records
        if record.get("event_type") == "state_change" and record.get("resource_id") == resource_id
    ]


def _run_stochastic(
    tmp_path: Path,
    timeline: list[StochasticEvent],
    *,
    events: list[dict[str, Any]] | None = None,
    hours: int = 5,
) -> tuple[FluxDirector, list[dict[str, Any]]]:
    """Run a scenario with an explicit stochastic timeline and ground-truth observer."""
    director = make_director(tmp_path, events or [], hours=hours)
    director.add_observer(
        GroundTruthObserver(
            output_dir=tmp_path,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
        )
    )
    director._stochastic_timeline = timeline
    director.run()
    return director, _records(tmp_path)


def test_scripted_lifecycle_changes_and_delayed_transitions_report_scripted_event(
    tmp_path: Path,
) -> None:
    """Both halves of a scripted stop carry ``cause: "scripted_event"``."""
    run = run_events(
        tmp_path,
        [
            {"hour": 0, "action": "launch_instances", "count": 1, "tags": {"team": "web"}},
            {"hour": 1, "action": "stop_instances", "selector": "tag:team=web"},
        ],
        hours=3,
    )
    (instance_id,) = run.director.world.resources

    assert _state_changes(run.ground_truth, instance_id) == [
        ("pending", "pending", "scripted_event"),
        ("pending", "running", "scripted_event"),
        ("running", "stopping", "scripted_event"),
        ("stopping", "stopped", "scripted_event"),
    ]


def test_stochastic_changes_and_delayed_transitions_report_stochastic_event(
    tmp_path: Path,
) -> None:
    """A stochastic launch/stop and the transitions it schedules carry the stochastic cause."""
    _, records = _run_stochastic(
        tmp_path,
        [
            StochasticEvent(
                sim_seconds=3600,
                action="launch",
                service="ec2",
                instance_type="t3.micro",
                tags={"team": "churn"},
            ),
            StochasticEvent(
                sim_seconds=7200,
                action="stop",
                service="ec2",
                selector="tag:team=churn",
            ),
        ],
        hours=4,
    )
    resource_ids = {
        record["resource_id"] for record in records if record.get("event_type") == "state_change"
    }
    assert len(resource_ids) == 1
    (resource_id,) = resource_ids
    assert _state_changes(records, resource_id) == [
        ("pending", "pending", "stochastic_event"),
        ("pending", "running", "stochastic_event"),
        ("running", "stopping", "stochastic_event"),
        ("stopping", "stopped", "stochastic_event"),
    ]


def test_scripted_event_after_stochastic_overwrites_stored_cause(tmp_path: Path) -> None:
    """A later scripted change replaces the stochastic cause for it and its delayed transition."""
    _, records = _run_stochastic(
        tmp_path,
        [
            StochasticEvent(
                sim_seconds=3600,
                action="launch",
                service="ec2",
                instance_type="t3.micro",
                tags={"team": "churn"},
            ),
            StochasticEvent(
                sim_seconds=7200,
                action="stop",
                service="ec2",
                selector="tag:team=churn",
            ),
        ],
        events=[{"hour": 3, "action": "start_instances", "selector": "tag:team=churn"}],
        hours=5,
    )
    resource_ids = {
        record["resource_id"] for record in records if record.get("event_type") == "state_change"
    }
    assert len(resource_ids) == 1
    (resource_id,) = resource_ids
    assert _state_changes(records, resource_id) == [
        ("pending", "pending", "stochastic_event"),
        ("pending", "running", "stochastic_event"),
        ("running", "stopping", "stochastic_event"),
        ("stopping", "stopped", "stochastic_event"),
        ("stopped", "pending", "scripted_event"),
        ("pending", "running", "scripted_event"),
    ]


def test_rds_automatic_restart_reports_automatic_restart_cause(tmp_path: Path) -> None:
    """The scripted stop stays scripted; the seven-day restart and its completion do not."""
    run = run_events(
        tmp_path,
        [
            {
                "hour": 0,
                "action": "create_rds_instances",
                "count": 1,
                "db_instance_class": "db.m5.large",
                "engine": "postgres",
                "tags": {"Svc": "rds"},
            },
            {"hour": 2, "action": "stop_rds_instances", "selector": "tag:Svc=rds"},
        ],
        hours=175,
    )
    (instance,) = tagged(run, "rds")

    changes = _state_changes(run.ground_truth, instance.id)
    assert ("active", "stopping", "scripted_event") in changes
    assert any(
        new_state == "stopped" and cause == "scripted_event" for _, new_state, cause in changes
    )
    assert ("stopped", "pending", "automatic_restart") in changes
    assert ("pending", "active", "automatic_restart") in changes


def test_scripted_tag_change_reports_scripted_event(tmp_path: Path) -> None:
    """A scripted ``modify_tags`` record carries the scripted cause."""
    run = run_events(
        tmp_path,
        [
            {"hour": 0, "action": "launch_instances", "count": 1, "tags": {"team": "web"}},
            {
                "hour": 1,
                "action": "modify_tags",
                "selector": "tag:team=web",
                "tags": {"team": "web", "env": "prod"},
            },
        ],
        hours=2,
    )
    (tag_record,) = [
        record for record in run.ground_truth if record.get("event_type") == "tag_change"
    ]
    assert tag_record["cause"] == "scripted_event"


def test_tag_change_reads_non_default_world_state_cause(tmp_path: Path) -> None:
    """A non-default cause recorded through the director reaches the tag_change record."""
    director = make_director(tmp_path, hours=1)
    observer = GroundTruthObserver(
        output_dir=tmp_path,
        world_state=director.world,
        pricing_loader=director.pricing_loader,
    )
    director.add_observer(observer)
    resource_id = director.launch_instance(
        instance_type="t3.micro", account_id=ACCOUNT, region=REGION
    )
    resource = director.world.get_resource(resource_id)
    assert resource is not None

    with director._change_cause("stochastic_event"):
        director._notify_tag_change(
            resource,
            {"team": "web"},
            {"team": "web", "env": "prod"},
            director._get_simulation_time(),
        )
    observer.finalize()

    (tag_record,) = [
        record for record in _records(tmp_path) if record.get("event_type") == "tag_change"
    ]
    assert tag_record["cause"] == "stochastic_event"


def test_world_state_change_cause_defaults_and_overwrites() -> None:
    """The accessor defaults to scripted_event and stores the latest cause per resource."""
    world = WorldState(seed=42)
    assert world.change_cause("res-1") == "scripted_event"

    world.set_change_cause("res-1", "stochastic_event")
    assert world.change_cause("res-1") == "stochastic_event"
    assert world.change_cause("res-2") == "scripted_event"

    world.set_change_cause("res-1", "automatic_restart")
    assert world.change_cause("res-1") == "automatic_restart"
