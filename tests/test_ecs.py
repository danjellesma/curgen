"""ECS: Fargate prices, scripted naming, tasks and selectors.

The bill and ground truth over a lifecycle are in test_service_billing.py; refusals
shared by every service and attribute bounds are in test_service_guards.py.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from curgen.models import ECSClusterResource, ECSServiceResource, ECSTaskResource, ECSTaskState
from curgen.pricing import PricingLoader
from curgen.selector import select_resources
from tests.service_helpers import (
    ACCOUNT,
    REGION,
    SECONDS_PER_HOUR,
    assert_line_items,
    make_director,
    rates,
)


@pytest.mark.parametrize(
    ("cpu", "memory", "vcpus", "gigabytes"),
    [("256", "512", 0.25, 0.5), ("1024", "2048", 1, 2), ("4096", "30720", 4, 30)],
)
def test_fargate_bills_vcpu_and_memory(
    cpu: str, memory: str, vcpus: float, gigabytes: float
) -> None:
    """Task sizes are declared in CPU units and MiB but billed in vCPUs and GB."""
    loader = PricingLoader()
    rate = rates(loader, "ecs")["fargate"]
    assert_line_items(
        loader.price_ecs_fargate(cpu, memory),
        [
            ("USE1-Fargate-vCPU-Hours:perCPU", "hours", vcpus, rate["cpu_per_vcpu_hour"]),
            ("USE1-Fargate-GB-Hours", "hours", gigabytes, rate["memory_per_gb_hour"]),
        ],
    )


def test_fargate_spot_is_cheaper_than_on_demand() -> None:
    """Fargate Spot prices below on-demand, for a task and for a service using it."""
    loader = PricingLoader()
    on_demand = loader.get_ecs_fargate_hourly_price("256", "512", spot=False)
    spot = loader.get_ecs_fargate_hourly_price("256", "512", spot=True)
    assert 0 < spot < on_demand
    assert loader.get_ecs_service_hourly_price(
        "256", "512", 3, launch_type="FARGATE_SPOT"
    ) == pytest.approx(3 * spot)


@pytest.mark.parametrize("tasks", [0, 1, 10])
def test_a_service_costs_its_tasks(tasks: int) -> None:
    """Fargate charges for tasks; the service itself is free."""
    loader = PricingLoader()
    assert loader.get_ecs_service_hourly_price("512", "1024", tasks) == pytest.approx(
        tasks * loader.get_ecs_fargate_hourly_price("512", "1024")
    )


@pytest.mark.parametrize("count", [1, 25])
def test_scripted_names_are_exact_alone_and_unique_in_a_batch(count: int, tmp_path: Path) -> None:
    """AWS names are unique per cluster and account, so a batch treats the name as a prefix."""
    director = make_director(
        tmp_path,
        [
            {
                "hour": 0,
                "action": "create_ecs_clusters",
                "count": count,
                "cluster_name": "main",
            },
            {
                "hour": 0,
                "action": "create_ecs_services",
                "count": count,
                "cluster_name": "main",
                "service_name": "api",
            },
        ],
        hours=1,
    )
    director.run()

    resources = list(director.world.resources.values())
    clusters = {r.cluster_name for r in resources if isinstance(r, ECSClusterResource)}
    services = {r.service_name for r in resources if isinstance(r, ECSServiceResource)}
    if count == 1:
        assert (clusters, services) == ({"main"}, {"api"})
    else:
        assert (len(clusters), len(services)) == (count, count)
        assert all(name.startswith("main-") for name in clusters)
        assert all(name.startswith("api-") for name in services)


def test_service_runs_its_desired_tasks(tmp_path: Path) -> None:
    """Tasks are pending, and so unbilled, until they have started."""
    director = make_director(tmp_path)
    service_id = director.create_ecs_service(
        "main", "api", "t:1", 3, "FARGATE", "256", "512", ACCOUNT, REGION
    )
    service = director.world.get_resource(service_id)
    assert isinstance(service, ECSServiceResource)
    assert (service.running_count, service.pending_count) == (0, 3)
    director.env.run(until=SECONDS_PER_HOUR)
    assert (service.running_count, service.pending_count) == (3, 0)


def test_stopped_task_records_when_and_why(tmp_path: Path) -> None:
    """The stop reason and time survive the transition to STOPPED."""
    director = make_director(tmp_path)
    task_id = director.run_ecs_task("main", "t:1", "FARGATE", "256", "512", ACCOUNT, REGION)
    director.env.run(until=SECONDS_PER_HOUR)
    task = director.world.get_resource(task_id)
    assert isinstance(task, ECSTaskResource)
    assert task.ecs_task_state is ECSTaskState.RUNNING

    assert director.stop_ecs_task(task_id, reason="SPOT_INTERRUPTION")
    assert director.stop_ecs_task(task_id) is False
    director.env.run(until=2 * SECONDS_PER_HOUR)

    assert task.ecs_task_state is ECSTaskState.STOPPED
    assert task.stop_code == "SPOT_INTERRUPTION"
    assert task.stopped_at == task.state_transitions[-1].timestamp


def test_selectors(tmp_path: Path) -> None:
    """cluster_name reaches a cluster and what runs in it; launch_type skips the cluster."""
    director = make_director(tmp_path)
    owned: dict[str, list[str]] = {}
    for cluster, launch_type in (("blue", "FARGATE"), ("green", "EC2")):
        owned[cluster] = [
            director.create_ecs_cluster(cluster, ACCOUNT, REGION),
            director.create_ecs_service(
                cluster, "api", "t:1", 1, launch_type, "256", "512", ACCOUNT, REGION
            ),
            director.run_ecs_task(cluster, "t:1", launch_type, "256", "512", ACCOUNT, REGION),
        ]
    director.env.run(until=SECONDS_PER_HOUR)

    in_blue = {r.id for r in select_resources(director.world, "cluster_name=blue", 10)}
    assert in_blue == set(owned["blue"])
    on_ec2 = {r.id for r in select_resources(director.world, "launch_type=EC2", 10)}
    assert on_ec2 == set(owned["green"][1:])
