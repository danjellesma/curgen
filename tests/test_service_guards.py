"""Director actions refuse a resource they cannot act on.

A refused action returns ``False`` and leaves the resource alone; the event
dispatcher turns that into a ``refused_actions`` entry in the manifest. Refusals
that depend on one service's own sub-states live in that service's module.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from curgen.director import FluxDirector
from curgen.models import Resource, ResourceState
from curgen.observers.base import Observer
from curgen.world import WorldState
from tests.service_helpers import ACCOUNT, REGION, SECONDS_PER_HOUR, make_director

_Create = Callable[[FluxDirector], str]
_Action = Callable[[FluxDirector, str], bool]


def _volume(d: FluxDirector) -> str:
    return d.create_volume("gp3", 100, ACCOUNT, REGION)


def _load_balancer(d: FluxDirector) -> str:
    return d.create_load_balancer("application", "internal", ACCOUNT, REGION)


def _function(d: FluxDirector) -> str:
    return d.create_function("fn", "python3.12", 512, 30, ACCOUNT, REGION)


def _table(d: FluxDirector) -> str:
    return d.create_table("orders", "PROVISIONED", ACCOUNT, REGION)


def _eks_cluster(d: FluxDirector) -> str:
    return d.create_eks_cluster("prod", "1.29", ACCOUNT, REGION)


def _nodegroup(d: FluxDirector) -> str:
    return d.create_eks_nodegroup("prod", "ng", ["m5.large"], 2, 1, 5, 20, ACCOUNT, REGION)


def _ecs_cluster(d: FluxDirector) -> str:
    return d.create_ecs_cluster("prod", ACCOUNT, REGION)


def _ecs_service(d: FluxDirector) -> str:
    return d.create_ecs_service("prod", "api", "t:1", 2, "FARGATE", "256", "512", ACCOUNT, REGION)


def _ecs_task(d: FluxDirector) -> str:
    return d.run_ecs_task("prod", "t:1", "FARGATE", "256", "512", ACCOUNT, REGION)


def _cache(d: FluxDirector) -> str:
    return d.create_elasticache_cluster("c1", "redis", "cache.m5.large", ACCOUNT, REGION)


def _log_group(d: FluxDirector) -> str:
    return d.create_log_group("/app", ACCOUNT, REGION, retention_days=30)


def _metrics(d: FluxDirector) -> str:
    return d.create_cloudwatch_metrics("Shop/Api", ACCOUNT, REGION)


def _alarm(d: FluxDirector) -> str:
    return d.create_cloudwatch_alarm("errors", ACCOUNT, REGION)


def _dashboard(d: FluxDirector) -> str:
    return d.create_cloudwatch_dashboard("ops", ACCOUNT)


def _api(d: FluxDirector) -> str:
    return d.create_api_gateway("REST", ACCOUNT, REGION)


def _distribution(d: FluxDirector) -> str:
    return d.create_cloudfront_distribution(ACCOUNT)


def _key(d: FluxDirector) -> str:
    return d.create_kms_key(ACCOUNT, REGION)


def _bedrock(d: FluxDirector) -> str:
    return d.create_bedrock_endpoint("rag", ACCOUNT, REGION)


def _sagemaker_endpoint(d: FluxDirector) -> str:
    return d.create_sagemaker_endpoint("rank", ACCOUNT, REGION)


def _sagemaker_notebook(d: FluxDirector) -> str:
    return d.create_sagemaker_notebook("lab", ACCOUNT, REGION)


def _sagemaker_job(d: FluxDirector) -> str:
    return d.create_sagemaker_job("train-1", 5, ACCOUNT, REGION)


def _workgroup(d: FluxDirector) -> str:
    return d.create_athena_workgroup("ad-hoc", ACCOUNT, REGION)


def _query_capacity(d: FluxDirector) -> str:
    return d.create_athena_capacity_reservation("dashboards", ACCOUNT, REGION)


def _glue_job(d: FluxDirector) -> str:
    return d.create_glue_job("nightly", ACCOUNT, REGION)


def _crawler(d: FluxDirector) -> str:
    return d.create_glue_crawler("lake", ACCOUNT, REGION)


def _catalog(d: FluxDirector) -> str:
    return d.create_glue_catalog(ACCOUNT, REGION)


def _address(d: FluxDirector) -> str:
    return d.create_public_ipv4_address(ACCOUNT, REGION)


def _endpoint(d: FluxDirector) -> str:
    return d.create_vpc_endpoint(ACCOUNT, REGION)


def _transit_gateway(d: FluxDirector) -> str:
    return d.create_transit_gateway(ACCOUNT, REGION, "core")


def _attachment(d: FluxDirector) -> str:
    _transit_gateway(d)
    gateway = d.find_transit_gateway(REGION, "core")
    assert gateway is not None
    return d.create_transit_gateway_attachment(ACCOUNT, gateway)


def _aurora_cluster(d: FluxDirector) -> str:
    return d.create_aurora_cluster("orders", ACCOUNT, REGION)


def _aurora_serverless_instance(d: FluxDirector) -> str:
    cluster_id = d.create_aurora_cluster("orders", ACCOUNT, REGION, average_acu=2)
    return next(r.id for r in d.world.resources.values() if r.id != cluster_id)


ACTIONS: dict[str, tuple[_Create, _Action]] = {
    "delete_aurora_cluster": (_aurora_cluster, lambda d, r: d.delete_aurora_cluster(r)),
    "stop_aurora_cluster": (_aurora_cluster, lambda d, r: d.stop_aurora_cluster(r)),
    "start_aurora_cluster": (_aurora_cluster, lambda d, r: d.start_aurora_cluster(r)),
    "update_aurora_cluster": (
        _aurora_cluster,
        lambda d, r: d.update_aurora_cluster(r, storage_gb=50),
    ),
    "add_aurora_readers": (_aurora_cluster, lambda d, r: d.add_aurora_readers(r)),
    "remove_aurora_readers": (_aurora_cluster, lambda d, r: d.remove_aurora_readers(r)),
    "update_aurora_instance": (
        _aurora_serverless_instance,
        lambda d, r: d.update_aurora_instance(r, average_acu=4),
    ),
    "delete_volume": (_volume, lambda d, r: d.delete_volume(r)),
    "attach_volume": (_volume, lambda d, r: d.attach_volume(r, "i-any")),
    "detach_volume": (_volume, lambda d, r: d.detach_volume(r)),
    "modify_volume": (_volume, lambda d, r: d.modify_volume(r, new_size_gb=200)),
    "delete_load_balancer": (_load_balancer, lambda d, r: d.delete_load_balancer(r)),
    "update_load_balancer": (_load_balancer, lambda d, r: d.update_load_balancer(r, lcu_hours=5)),
    "delete_function": (_function, lambda d, r: d.delete_function(r)),
    "invoke_function": (_function, lambda d, r: d.invoke_function(r, count=5)),
    "delete_table": (_table, lambda d, r: d.delete_table(r)),
    "update_table_capacity": (_table, lambda d, r: d.update_table_capacity(r, rcu=50)),
    "delete_eks_cluster": (_eks_cluster, lambda d, r: d.delete_eks_cluster(r)),
    "delete_eks_nodegroup": (_nodegroup, lambda d, r: d.delete_eks_nodegroup(r)),
    "scale_eks_nodegroup": (_nodegroup, lambda d, r: d.scale_eks_nodegroup(r, desired_size=4)),
    "delete_ecs_cluster": (_ecs_cluster, lambda d, r: d.delete_ecs_cluster(r)),
    "delete_ecs_service": (_ecs_service, lambda d, r: d.delete_ecs_service(r)),
    "update_ecs_service": (_ecs_service, lambda d, r: d.update_ecs_service(r, desired_count=4)),
    "stop_ecs_task": (_ecs_task, lambda d, r: d.stop_ecs_task(r)),
    "delete_elasticache_cluster": (_cache, lambda d, r: d.delete_elasticache_cluster(r)),
    "modify_elasticache_cluster": (
        _cache,
        lambda d, r: d.modify_elasticache_cluster(r, num_cache_nodes=3),
    ),
    "delete_log_group": (_log_group, lambda d, r: d.delete_log_group(r)),
    "update_log_group_retention": (
        _log_group,
        lambda d, r: d.update_log_group_retention(r, retention_days=7),
    ),
    "delete_cloudwatch_metrics": (_metrics, lambda d, r: d.delete_cloudwatch_metrics(r)),
    "update_cloudwatch_metrics": (
        _metrics,
        lambda d, r: d.update_cloudwatch_metrics(r, metric_count=5),
    ),
    "delete_cloudwatch_alarm": (_alarm, lambda d, r: d.delete_cloudwatch_alarm(r)),
    "update_cloudwatch_alarm": (
        _alarm,
        lambda d, r: d.update_cloudwatch_alarm(r, metric_count=5),
    ),
    "delete_cloudwatch_dashboard": (_dashboard, lambda d, r: d.delete_cloudwatch_dashboard(r)),
    "update_cloudwatch_dashboard": (
        _dashboard,
        lambda d, r: d.update_cloudwatch_dashboard(r, metric_count=5),
    ),
    "delete_api_gateway": (_api, lambda d, r: d.delete_api_gateway(r)),
    "update_api_gateway": (_api, lambda d, r: d.update_api_gateway(r, monthly_requests=5)),
    "disable_cloudfront_distribution": (
        _distribution,
        lambda d, r: d.disable_cloudfront_distribution(r),
    ),
    "delete_cloudfront_distribution": (
        _distribution,
        lambda d, r: d.delete_cloudfront_distribution(r),
    ),
    "disable_kms_key": (_key, lambda d, r: d.disable_kms_key(r)),
    "enable_kms_key": (_key, lambda d, r: d.enable_kms_key(r)),
    "delete_kms_key": (_key, lambda d, r: d.delete_kms_key(r)),
    "cancel_kms_key_deletion": (_key, lambda d, r: d.cancel_kms_key_deletion(r)),
    "delete_bedrock_endpoint": (_bedrock, lambda d, r: d.delete_bedrock_endpoint(r)),
    "update_bedrock_endpoint": (
        _bedrock,
        lambda d, r: d.update_bedrock_endpoint(r, hourly_input_tokens=5),
    ),
    "delete_sagemaker_endpoint": (
        _sagemaker_endpoint,
        lambda d, r: d.delete_sagemaker_endpoint(r),
    ),
    "update_sagemaker_endpoint": (
        _sagemaker_endpoint,
        lambda d, r: d.update_sagemaker_endpoint(r, instance_count=4),
    ),
    "delete_sagemaker_notebook": (
        _sagemaker_notebook,
        lambda d, r: d.delete_sagemaker_notebook(r),
    ),
    "stop_sagemaker_notebook": (_sagemaker_notebook, lambda d, r: d.stop_sagemaker_notebook(r)),
    "start_sagemaker_notebook": (_sagemaker_notebook, lambda d, r: d.start_sagemaker_notebook(r)),
    "update_sagemaker_notebook": (
        _sagemaker_notebook,
        lambda d, r: d.update_sagemaker_notebook(r, instance_type="ml.m5.xlarge"),
    ),
    "stop_sagemaker_job": (_sagemaker_job, lambda d, r: d.stop_sagemaker_job(r)),
    "delete_athena_workgroup": (_workgroup, lambda d, r: d.delete_athena_workgroup(r)),
    "update_athena_workgroup": (
        _workgroup,
        lambda d, r: d.update_athena_workgroup(r, monthly_tb_scanned=5),
    ),
    "delete_athena_capacity_reservation": (
        _query_capacity,
        lambda d, r: d.delete_athena_capacity_reservation(r),
    ),
    "update_athena_capacity_reservation": (
        _query_capacity,
        lambda d, r: d.update_athena_capacity_reservation(r, dpus=8),
    ),
    "delete_glue_job": (_glue_job, lambda d, r: d.delete_glue_job(r)),
    "update_glue_job": (_glue_job, lambda d, r: d.update_glue_job(r, dpus=8)),
    "delete_glue_crawler": (_crawler, lambda d, r: d.delete_glue_crawler(r)),
    "update_glue_crawler": (_crawler, lambda d, r: d.update_glue_crawler(r, dpus=8)),
    "delete_glue_catalog": (_catalog, lambda d, r: d.delete_glue_catalog(r)),
    "update_glue_catalog": (_catalog, lambda d, r: d.update_glue_catalog(r, stored_objects=8)),
    "delete_public_ipv4_address": (_address, lambda d, r: d.delete_public_ipv4_address(r)),
    "update_public_ipv4_address": (
        _address,
        lambda d, r: d.update_public_ipv4_address(r, address_status="idle"),
    ),
    "delete_vpc_endpoint": (_endpoint, lambda d, r: d.delete_vpc_endpoint(r)),
    "update_vpc_endpoint": (_endpoint, lambda d, r: d.update_vpc_endpoint(r, gb_per_hour=5)),
    "delete_transit_gateway": (_transit_gateway, lambda d, r: d.delete_transit_gateway(r)),
    "delete_transit_gateway_attachment": (
        _attachment,
        lambda d, r: d.delete_transit_gateway_attachment(r),
    ),
    "update_transit_gateway_attachment": (
        _attachment,
        lambda d, r: d.update_transit_gateway_attachment(r, gb_per_hour=5),
    ),
}

#: ECS services are ACTIVE from creation and a pending task may be stopped, as in AWS.
_ALLOWED_WHILE_CREATING = {"delete_ecs_service", "update_ecs_service", "stop_ecs_task"}


class _CountingObserver(Observer):
    """Counts the state-change notifications it receives."""

    def __init__(self, output_dir: Path, world_state: WorldState) -> None:
        super().__init__(output_dir, world_state)
        self.state_changes = 0

    def on_state_change(
        self,
        resource: Resource,  # noqa: ARG002
        old_state: ResourceState,  # noqa: ARG002
        new_state: ResourceState,  # noqa: ARG002
        timestamp: datetime,  # noqa: ARG002
    ) -> None:
        self.state_changes += 1

    def on_hour_boundary(self, hour: int, timestamp: datetime) -> None:
        pass

    def on_tag_change(
        self,
        resource: Resource,
        old_tags: dict[str, str],
        new_tags: dict[str, str],
        timestamp: datetime,
    ) -> None:
        pass

    def finalize(self) -> None:
        pass


def test_delete_function_refuses_an_already_terminated_function(tmp_path: Path) -> None:
    """A second delete of a terminated function is refused without notifying again."""
    director = make_director(tmp_path)
    observer = _CountingObserver(tmp_path, director.world)
    director.add_observer(observer)
    function_id = _function(director)
    director.env.run(until=SECONDS_PER_HOUR)
    before_delete = observer.state_changes

    assert director.delete_function(function_id) is True
    assert observer.state_changes == before_delete + 1

    resource = director.world.get_resource(function_id)
    assert resource is not None
    terminated = resource.model_copy(deep=True)
    assert director.delete_function(function_id) is False
    assert observer.state_changes == before_delete + 1
    assert resource == terminated


def _assert_refused(director: FluxDirector, action: _Action, resource_id: str) -> None:
    resource = director.world.get_resource(resource_id)
    assert resource is not None
    unchanged = resource.model_copy(deep=True)
    assert action(director, resource_id) is False
    assert resource == unchanged


@pytest.mark.parametrize("name", ACTIONS)
def test_refuses_an_unknown_id(name: str, tmp_path: Path) -> None:
    """A stale or mistyped id is refused, not raised on."""
    assert ACTIONS[name][1](make_director(tmp_path), "does-not-exist") is False


@pytest.mark.parametrize("name", ACTIONS)
def test_refuses_another_services_resource(name: str, tmp_path: Path) -> None:
    """A resource of the wrong type is left alone even when it is active."""
    director = make_director(tmp_path)
    other = director.create_sns_topic("alerts", ACCOUNT, REGION)
    director.env.run(until=SECONDS_PER_HOUR)
    _assert_refused(director, ACTIONS[name][1], other)


@pytest.mark.parametrize("name", [name for name in ACTIONS if name not in _ALLOWED_WHILE_CREATING])
def test_refuses_a_resource_still_being_created(name: str, tmp_path: Path) -> None:
    """Nothing can be changed or deleted before it finishes provisioning."""
    create, action = ACTIONS[name]
    director = make_director(tmp_path)
    _assert_refused(director, action, create(director))


@pytest.mark.parametrize(
    ("create", "field", "allowed", "rejected"),
    [
        (_function, "memory_mb", 128, 127),
        (_function, "memory_mb", 10240, 10241),
        (_function, "timeout_seconds", 900, 901),
        (_function, "avg_duration_ms", 1, 0),
        (_function, "invocations_per_hour", 0, -1),
        (_volume, "size_gb", 1, 0),
        (_volume, "size_gb", 16384, 16385),
        (_volume, "iops", 100, 99),
        (_volume, "throughput", 125, 124),
        (_table, "read_capacity_units", 1, 0),
        (_table, "write_capacity_units", 1, 0),
        (_table, "storage_gb", 0, -1),
        (_load_balancer, "lcu_hours", 0, -1),
        (_nodegroup, "desired_size", 0, -1),
        (_nodegroup, "max_size", 1, 0),
        (_ecs_service, "desired_count", 0, -1),
        (_cache, "num_cache_nodes", 1, 0),
        (_log_group, "stored_bytes", 0, -1),
        (_log_group, "ingested_bytes_per_month", 0, -1),
        (_metrics, "metric_count", 0, -1),
        (_metrics, "monthly_requests", 0, -1),
        (_metrics, "monthly_metrics_requested", 0, -1),
        (_alarm, "metric_count", 1, 0),
        (_alarm, "alarm_type", "composite", "anomaly_detection"),
        (_dashboard, "metric_count", 0, -1),
        (_api, "monthly_requests", 0, -1),
        (_api, "api_type", "HTTP", "GRAPHQL"),
        (_api, "endpoint_type", "EDGE", "GLOBAL"),
        (_distribution, "monthly_requests", 0, -1),
        (_distribution, "data_transfer_gb", 0, -1),
        (_distribution, "price_class", "PriceClass_100", "PriceClass_300"),
        (_key, "monthly_requests", 0, -1),
        (_key, "key_spec", "RSA_4096", "RSA_1024"),
        (_aurora_cluster, "storage_gb", 0, -1),
        (_aurora_cluster, "monthly_io_requests", 0, -1),
        (_aurora_cluster, "backup_storage_gb", 0, -1),
        (_aurora_serverless_instance, "average_acu", 0, -0.5),
        (_aurora_serverless_instance, "average_acu", 256, 256.5),
        (_bedrock, "hourly_input_tokens", 0, -1),
        (_bedrock, "hourly_output_tokens", 0, -1),
        (_bedrock, "hourly_cache_read_tokens", 0, -1),
        (_bedrock, "hourly_cache_write_tokens", 0, -1),
        (_sagemaker_endpoint, "instance_count", 1, 0),
        (_sagemaker_job, "duration_hours", 1, 0),
        (_sagemaker_job, "job_type", "processing", "labeling"),
        (_workgroup, "monthly_tb_scanned", 0, -0.1),
        (_query_capacity, "dpus", 4, 0),
        (_query_capacity, "dpus", 8, 10),
        (_glue_job, "dpus", 2, 1),
        (_glue_job, "run_minutes", 1440, 1441),
        (_glue_job, "start_hour_utc", 23, 24),
        (_glue_job, "run_every_hours", 24, 25),
        (_glue_job, "execution_class", "FLEX", "SPOT"),
        (_crawler, "dpus", 1, 0),
        (_crawler, "run_minutes", 10, 9),
        (_catalog, "stored_objects", 0, -1),
        (_catalog, "monthly_requests", 0, -1),
        (_address, "address_status", "idle", "spare"),
        (_endpoint, "availability_zone_count", 1, 0),
        (_endpoint, "gb_per_hour", 0, -1),
        (_attachment, "gb_per_hour", 0, -1),
    ],
)
def test_priced_attributes_are_bounded(
    create: _Create, field: str, allowed: object, rejected: object, tmp_path: Path
) -> None:
    """A priced attribute accepts its limit and rejects the next value past it."""
    director = make_director(tmp_path)
    resource = director.world.get_resource(create(director))
    assert resource is not None
    values = resource.model_dump()
    type(resource).model_validate({**values, field: allowed})
    with pytest.raises(ValidationError, match=field):
        type(resource).model_validate({**values, field: rejected})
