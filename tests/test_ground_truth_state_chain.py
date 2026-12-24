"""Ground-truth ``state_change`` records form a consistent per-resource state chain.

Every ``state_change`` record's ``previous_state`` must equal the ``new_state``
of that resource's immediately preceding ``state_change`` record, including
records emitted for synthetic intermediate states such as ``UPDATING`` and
``STOPPING``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from curgen.director import FluxDirector
from curgen.models import ResourceState
from curgen.observers.ground_truth import GroundTruthObserver
from curgen.scenario import ScenarioConfig, load_scenario
from tests.service_helpers import ACCOUNT, REGION, make_director

PROJECT_ROOT = Path(__file__).parent.parent


def _records(output_dir: Path) -> list[dict[str, Any]]:
    """Read every JSONL record written under ``ground_truth/``, sorted by file path."""
    return [
        json.loads(line)
        for path in sorted((output_dir / "ground_truth").glob("*.jsonl"))
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _run_scenario(
    tmp_path: Path,
    scenario: ScenarioConfig,
    *,
    scenario_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Run a scenario with a ground-truth observer and return its records."""
    director = FluxDirector(
        scenario=scenario,
        output_dir=tmp_path,
        scenario_path=str(scenario_path) if scenario_path else None,
    )
    director.add_observer(
        GroundTruthObserver(
            output_dir=tmp_path,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
        )
    )
    director.run()
    return _records(tmp_path)


def _assert_state_chain(records: list[dict[str, Any]], label: str) -> None:
    """Assert each resource's state-change records chain from the previous ``new_state``."""
    last_new_state: dict[str, str] = {}
    errors: list[str] = []
    state_change_count = 0
    for record in records:
        if record.get("event_type") != "state_change":
            continue
        state_change_count += 1
        resource_id = record["resource_id"]
        previous_state = record["previous_state"]
        new_state = record["new_state"]
        if resource_id in last_new_state:
            expected = last_new_state[resource_id]
            if previous_state != expected:
                errors.append(
                    f"[{label}] resource {resource_id}: "
                    f"previous_state={previous_state!r}, expected {expected!r} "
                    f"from the preceding record's new_state; "
                    f"new_state={new_state!r}, timestamp={record.get('timestamp')!r}"
                )
        last_new_state[resource_id] = new_state
    assert state_change_count > 0, f"[{label}] no state_change records found"
    assert not errors, "\n".join(errors)


def test_full_lifecycle_scenario_keeps_state_chain(tmp_path: Path) -> None:
    """The full-lifecycle teaching scenario keeps every resource's state chain intact."""
    path = PROJECT_ROOT / "scenarios" / "teaching" / "full_lifecycle_test.yaml"
    scenario = load_scenario(str(path))
    records = _run_scenario(tmp_path, scenario, scenario_path=path)
    _assert_state_chain(records, "full_lifecycle")


def test_database_and_cache_scenario_keeps_state_chain(tmp_path: Path) -> None:
    """RDS, Redshift and ElastiCache lifecycle events keep a consistent state chain."""
    scenario = ScenarioConfig.model_validate(
        {
            "company": "test",
            "seed": 42,
            "simulation": {
                "start_date": "2024-01-15T00:00:00Z",
                "duration_hours": 10,
                "accounts": [{"id": "123456789012", "name": "test", "regions": ["us-east-1"]}],
            },
            "demand": {"enabled": False},
            "scripted_events": [
                {
                    "hour": 0,
                    "action": "create_rds_instances",
                    "count": 1,
                    "tags": {"Svc": "db"},
                },
                {
                    "hour": 0,
                    "action": "create_redshift_clusters",
                    "count": 1,
                    "node_type": "ra3.xlplus",
                    "number_of_nodes": 1,
                    "tags": {"Svc": "dw"},
                },
                {
                    "hour": 0,
                    "action": "create_elasticache_clusters",
                    "count": 1,
                    "engine": "redis",
                    "node_type": "cache.t3.micro",
                    "num_cache_nodes": 1,
                    "tags": {"Svc": "cache"},
                },
                {"hour": 2, "action": "stop_rds_instances", "selector": "tag:Svc=db"},
                {"hour": 2, "action": "pause_redshift_clusters", "selector": "tag:Svc=dw"},
                {
                    "hour": 2,
                    "action": "modify_elasticache_clusters",
                    "selector": "tag:Svc=cache",
                    "num_cache_nodes": 2,
                },
                {"hour": 4, "action": "start_rds_instances", "selector": "tag:Svc=db"},
                {"hour": 4, "action": "resume_redshift_clusters", "selector": "tag:Svc=dw"},
                {"hour": 4, "action": "delete_elasticache_clusters", "selector": "tag:Svc=cache"},
                {"hour": 6, "action": "delete_rds_instances", "selector": "tag:Svc=db"},
                {"hour": 6, "action": "delete_redshift_clusters", "selector": "tag:Svc=dw"},
            ],
        }
    )
    records = _run_scenario(tmp_path, scenario)
    _assert_state_chain(records, "database_and_cache")


def test_ecs_deletes_scenario_keeps_state_chain(tmp_path: Path) -> None:
    """ECS cluster/service deletes and task stops keep a consistent state chain."""
    scenario = ScenarioConfig.model_validate(
        {
            "company": "test",
            "seed": 42,
            "simulation": {
                "start_date": "2024-01-15T00:00:00Z",
                "duration_hours": 6,
                "accounts": [{"id": "123456789012", "name": "test", "regions": ["us-east-1"]}],
            },
            "demand": {"enabled": False},
            "scripted_events": [
                {
                    "hour": 0,
                    "action": "create_ecs_clusters",
                    "count": 1,
                    "cluster_name": "e1",
                    "tags": {"Svc": "cluster"},
                },
                {
                    "hour": 0,
                    "action": "create_ecs_services",
                    "count": 1,
                    "cluster_name": "e1",
                    "service_name": "s1",
                    "task_definition": "t:1",
                    "launch_type": "FARGATE",
                    "desired_size": 1,
                    "tags": {"Svc": "svc"},
                },
                {
                    "hour": 1,
                    "action": "run_ecs_tasks",
                    "count": 1,
                    "cluster_name": "e1",
                    "task_definition": "t:1",
                    "launch_type": "FARGATE",
                    "cpu": "256",
                    "memory": "512",
                    "tags": {"Svc": "task"},
                },
                {"hour": 2, "action": "stop_ecs_tasks", "selector": "tag:Svc=task"},
                {"hour": 2, "action": "delete_ecs_services", "selector": "tag:Svc=svc"},
                {"hour": 2, "action": "delete_ecs_clusters", "selector": "tag:Svc=cluster"},
            ],
        }
    )
    records = _run_scenario(tmp_path, scenario)
    _assert_state_chain(records, "ecs_deletes")


def test_interrupted_transition_while_updating_keeps_state_chain(tmp_path: Path) -> None:
    """A delete notification during a synthetic UPDATING state chains from ``UPDATING``."""
    director = make_director(tmp_path, events=[], hours=2)
    observer = GroundTruthObserver(
        output_dir=tmp_path,
        world_state=director.world,
        pricing_loader=director.pricing_loader,
    )
    director.add_observer(observer)

    domain_id = director.create_opensearch_domain(
        domain_name="d",
        engine_version="OpenSearch_2.11",
        instance_type="m5.large.search",
        instance_count=1,
        ebs_volume_size=100,
        account_id=ACCOUNT,
        region=REGION,
    )
    director.env.run(until=200)

    assert director.update_opensearch_domain(domain_id, instance_count=2) is True
    resource = director.world.get_resource(domain_id)
    assert resource is not None
    assert resource.state == ResourceState.ACTIVE

    director._notify_state_change(
        resource,
        resource.state,
        ResourceState.DELETING,
        director._get_simulation_time(),
    )
    observer.finalize()

    records = _records(tmp_path)
    _assert_state_chain(records, "interrupted")

    changes = [
        (record["previous_state"], record["new_state"])
        for record in records
        if record.get("event_type") == "state_change" and record.get("resource_id") == domain_id
    ]
    assert changes == [
        (ResourceState.CREATING.value, ResourceState.CREATING.value),
        (ResourceState.CREATING.value, ResourceState.ACTIVE.value),
        (ResourceState.ACTIVE.value, ResourceState.UPDATING.value),
        (ResourceState.UPDATING.value, ResourceState.DELETING.value),
    ]
