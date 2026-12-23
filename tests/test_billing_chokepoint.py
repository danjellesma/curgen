"""Every mutation of a priced attribute must reach the interval ledger.

CUR and FOCUS rows are rendered from the ledger's intervals, which snapshot a resource's billing
key. A director method that changes what a resource costs without going through
``FluxDirector._record_billing_change`` leaves the old key in place, so the bill keeps charging
for the old size. These tests change one priced attribute per service and check the ledger's
active interval follows it.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from curgen.billing_interval import extract_billing_key
from curgen.director import FluxDirector
from curgen.models import EC2Resource, ResourceState
from curgen.scenario import AccountConfig, ScenarioConfig, SimulationConfig

ACCOUNT = "123456789012"
REGION = "us-east-1"
PLACE = {"account_id": ACCOUNT, "region": REGION}
#: Long enough for every service's provisioning delay (CloudFront's is the longest).
SETTLED = 400


@pytest.fixture
def director(tmp_path: Path) -> FluxDirector:
    """A director over an empty one-account scenario."""
    scenario = ScenarioConfig(
        scenario_name="chokepoint",
        company="TestCorp",
        simulation=SimulationConfig(
            start_date=datetime(2024, 1, 1),
            duration_hours=24,
            accounts=[AccountConfig(id=ACCOUNT, name="test-account", regions=[REGION])],
        ),
        seed=42,
    )
    return FluxDirector(scenario=scenario, output_dir=tmp_path)


def test_state_change_opens_an_interval_with_the_resources_key(director: FluxDirector) -> None:
    """The state-change notification is itself routed through the chokepoint."""
    resource = EC2Resource(
        id="i-test",
        **PLACE,
        state=ResourceState.PENDING,
        created_at=datetime(2024, 1, 1),
        instance_type="t3.micro",
        launch_time=datetime(2024, 1, 1),
    )
    resource.state = ResourceState.RUNNING
    at = datetime(2024, 1, 1, 2)
    director._notify_state_change(resource, ResourceState.PENDING, ResourceState.RUNNING, at)

    active = director.interval_ledger.active_intervals["i-test"]
    assert active.start_time == at
    assert active.key == extract_billing_key(resource)


def _stopped_instance(director: FluxDirector) -> str:
    instance_id = director.launch_instance(instance_type="t3.micro", **PLACE)
    director.env.run(until=200)
    assert director.stop_instance(instance_id)
    return instance_id


#: ``service: (create, mutate, attributes the mutation must leave behind)``.
MUTATIONS: dict[
    str,
    tuple[
        Callable[[FluxDirector], str],
        Callable[[FluxDirector, str], bool],
        dict[str, Any],
    ],
] = {
    "dynamodb": (
        lambda d: d.create_table(table_name="t", billing_mode="PROVISIONED", rcu=5, wcu=5, **PLACE),
        lambda d, rid: d.update_table_capacity(rid, rcu=25, wcu=35),
        {"read_capacity_units": 25, "write_capacity_units": 35},
    ),
    "s3": (
        lambda d: d.create_s3_bucket(bucket_name="b", **PLACE),
        lambda d, rid: d.update_s3_bucket_storage(rid, storage_bytes=10**11, object_count=5000),
        {"storage_bytes": 10**11, "object_count": 5000},
    ),
    "eks_nodegroup": (
        lambda d: d.create_eks_nodegroup(
            cluster_name="c",
            nodegroup_name="n",
            instance_types=["t3.medium"],
            desired_size=2,
            min_size=1,
            max_size=5,
            disk_size=20,
            **PLACE,
        ),
        lambda d, rid: d.scale_eks_nodegroup(rid, desired_size=6, min_size=2, max_size=10),
        {"desired_size": 6},
    ),
    "ebs": (
        lambda d: d.create_volume(volume_type="gp3", size_gb=50, **PLACE),
        lambda d, rid: d.modify_volume(rid, new_size_gb=150, new_iops=4000, new_throughput=250),
        {"size_gb": 150, "iops": 4000, "throughput": 250},
    ),
    "ec2": (
        _stopped_instance,
        lambda d, rid: d.modify_instance_type(rid, "t3.large"),
        {"instance_type": "t3.large"},
    ),
    "ecs": (
        lambda d: d.create_ecs_service(
            cluster_name="c",
            service_name="s",
            task_definition="app:1",
            desired_count=4,
            launch_type="FARGATE",
            cpu="256",
            memory="512",
            **PLACE,
        ),
        lambda d, rid: d.update_ecs_service(rid, desired_count=1),
        {"desired_count": 1, "running_count": 1},
    ),
    "elasticache": (
        lambda d: d.create_elasticache_cluster(
            cluster_id="cache",
            engine="redis",
            node_type="cache.t3.micro",
            num_cache_nodes=1,
            **PLACE,
        ),
        lambda d, rid: d.modify_elasticache_cluster(
            resource_id=rid, num_cache_nodes=2, node_type="cache.t3.small"
        ),
        {"num_cache_nodes": 2, "node_type": "cache.t3.small"},
    ),
    "opensearch": (
        lambda d: d.create_opensearch_domain(
            domain_name="domain",
            engine_version="OpenSearch_2.5",
            instance_type="t3.small.search",
            instance_count=1,
            ebs_volume_size=20,
            **PLACE,
        ),
        lambda d, rid: d.update_opensearch_domain(
            resource_id=rid, instance_count=3, ebs_volume_size=50
        ),
        {"instance_count": 3, "ebs_volume_size": 50},
    ),
    "api_gateway": (
        lambda d: d.create_api_gateway(api_type="REST", monthly_requests=100_000, **PLACE),
        lambda d, rid: d.update_api_gateway(rid, monthly_requests=500_000),
        {"monthly_requests": 500_000},
    ),
    "cloudfront": (
        lambda d: d.create_cloudfront_distribution(**PLACE),
        lambda d, rid: d.disable_cloudfront_distribution(rid),
        {},
    ),
    "lambda": (
        lambda d: d.create_function(
            function_name="fn", runtime="python3.12", memory_mb=512, timeout_seconds=30, **PLACE
        ),
        lambda d, rid: d.invoke_function(rid, count=25_000, avg_duration_ms=250),
        {"invocations_per_hour": 25_000, "avg_duration_ms": 250},
    ),
}


@pytest.mark.parametrize("service", MUTATIONS)
def test_priced_mutation_reaches_the_ledger(director: FluxDirector, service: str) -> None:
    """The active interval's key changes, and matches the resource as it now is."""
    create, mutate, expected = MUTATIONS[service]
    resource_id = create(director)
    director.env.run(until=SETTLED)
    before = director.interval_ledger.active_intervals[resource_id].key

    assert mutate(director, resource_id)

    resource = director.world.get_resource(resource_id)
    after = director.interval_ledger.active_intervals[resource_id].key
    assert after != before
    assert after == extract_billing_key(resource)
    assert {name: getattr(resource, name) for name in expected} == expected
