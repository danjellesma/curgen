"""ECS services and tasks select ``cluster_name`` by exact cluster name (#99)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from curgen.models import (
    ECSLaunchType,
    ECSServiceResource,
    ECSTaskResource,
    ECSTaskState,
    ResourceState,
)
from curgen.selector import select_resources
from curgen.world import WorldState

ACCOUNT = "123456789012"
REGION = "us-east-1"
CREATED = datetime(2024, 1, 1, tzinfo=UTC)


def _service(cluster: str) -> ECSServiceResource:
    return ECSServiceResource(
        id=f"arn:aws:ecs:{REGION}:{ACCOUNT}:service/{cluster}/web",
        account_id=ACCOUNT,
        region=REGION,
        state=ResourceState.ACTIVE,
        created_at=CREATED,
        tags={},
        service_name="web",
        service_arn=f"arn:aws:ecs:{REGION}:{ACCOUNT}:service/{cluster}/web",
        cluster_arn=f"arn:aws:ecs:{REGION}:{ACCOUNT}:cluster/{cluster}",
        task_definition="web:1",
        launch_type=ECSLaunchType.FARGATE,
    )


def _task(cluster: str) -> ECSTaskResource:
    task_id = f"task-{cluster}"
    return ECSTaskResource(
        id=f"arn:aws:ecs:{REGION}:{ACCOUNT}:task/{cluster}/{task_id}",
        account_id=ACCOUNT,
        region=REGION,
        state=ResourceState.RUNNING,
        created_at=CREATED,
        tags={},
        task_arn=f"arn:aws:ecs:{REGION}:{ACCOUNT}:task/{cluster}/{task_id}",
        task_definition_arn=f"arn:aws:ecs:{REGION}:{ACCOUNT}:task-definition/web:1",
        cluster_arn=f"arn:aws:ecs:{REGION}:{ACCOUNT}:cluster/{cluster}",
        launch_type=ECSLaunchType.FARGATE,
        cpu="256",
        memory="512",
        ecs_task_state=ECSTaskState.RUNNING,
    )


@pytest.fixture
def world_state() -> WorldState:
    world = WorldState(seed=42)
    for cluster in ("prod", "prod-east"):
        world.add_resource(_service(cluster))
        world.add_resource(_task(cluster))
    return world


def _ids(world_state: WorldState, selector: str) -> list[str]:
    return [resource.id for resource in select_resources(world_state, selector, 10)]


def test_cluster_name_matches_prod_services_and_tasks_only(world_state: WorldState) -> None:
    assert _ids(world_state, "cluster_name=prod") == [
        f"arn:aws:ecs:{REGION}:{ACCOUNT}:service/prod/web",
        f"arn:aws:ecs:{REGION}:{ACCOUNT}:task/prod/task-prod",
    ]


def test_cluster_name_matches_prod_east_services_and_tasks_only(
    world_state: WorldState,
) -> None:
    assert _ids(world_state, "cluster_name=prod-east") == [
        f"arn:aws:ecs:{REGION}:{ACCOUNT}:service/prod-east/web",
        f"arn:aws:ecs:{REGION}:{ACCOUNT}:task/prod-east/task-prod-east",
    ]


@pytest.mark.parametrize("value", ["us-east-1", "prod-", "pro", "east", "arn:aws:ecs"])
def test_cluster_name_does_not_match_substrings_or_region(
    world_state: WorldState, value: str
) -> None:
    assert _ids(world_state, f"cluster_name={value}") == []
