"""Create scripted events must apply every field they accept.

Issue #96: create actions loaded fields such as ``lcu_hours`` or
``monthly_requests`` without error and then ignored them, so the resource
billed at its default until an update event ran. The parametrised table below
sets every field a create action accepts to a non-default value, runs the real
``FluxDirector``, and checks the created resource carries that value.

The billing test then pins the issue's contract more directly: creating with a
value bills the same hourly amount as creating with the default and updating
to that value, and that amount equals the pricing loader's list price.

Not covered by the field table because they are target/identity plumbing rather
than create configuration: hour, action, count, selector, account_id, and
availability_zone (exercised by the zone and lifecycle suites). Fields declared
on the shared ScriptedEvent schema that have no meaning for a create action
(for example ``monthly_notifications`` on ``create_s3_buckets``) are listed in
the audit report, not here.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

import pytest

from curgen.director import FluxDirector
from curgen.observers.ground_truth import GroundTruthObserver
from curgen.pricing import sum_line_items
from curgen.scenario import ScenarioConfig

_ACCOUNT = "123456789012"
_REGION = "us-east-1"


def _scenario(events: list[dict[str, Any]], duration_hours: int = 1) -> ScenarioConfig:
    payload: dict[str, Any] = {
        "seed": 42,
        "company": "Test Corp",
        "simulation": {
            "start_date": "2024-01-01T00:00:00",
            "duration_hours": duration_hours,
            "accounts": [
                {"id": _ACCOUNT, "name": "test", "regions": [_REGION]},
            ],
        },
        "demand": {"enabled": False},
        "scripted_events": events,
    }
    if any(event.get("purchase_option") == "spot" for event in events):
        payload["spot"] = {"discount_percent": 65}
    return ScenarioConfig.model_validate(payload)


def _run(
    events: list[dict[str, Any]], *, duration_hours: int = 1
) -> tuple[FluxDirector, list[dict[str, Any]]]:
    output = Path(tempfile.mkdtemp())
    director = FluxDirector(scenario=_scenario(events, duration_hours), output_dir=output)
    director.add_observer(
        GroundTruthObserver(
            output_dir=output,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
        )
    )
    director.run()
    records: list[dict[str, Any]] = []
    for path in sorted((output / "ground_truth").glob("*.jsonl")):
        records.extend(json.loads(line) for line in path.read_text().splitlines() if line.strip())
    return director, records


def _only_resource(director: FluxDirector, resource_type: str) -> Any:
    matches = [
        resource
        for resource in director.world.resources.values()
        if resource.resource_type == resource_type
    ]
    assert len(matches) == 1, f"expected one {resource_type}, found {len(matches)}"
    return matches[0]


def _tag(resource: Any, key: str) -> str:
    return str(resource.tags[key])


# (action, prerequisites, fields, resource_type, expected attr getter, expected)
_FIELD_CASES: list[tuple[str, list[dict[str, Any]], dict[str, Any], str, Any, Any]] = [
    (
        "launch_instances",
        [],
        {"instance_type": "m5.large", "operating_system": "Windows", "tenancy": "Dedicated"},
        "ec2",
        lambda r: (r.instance_type, r.operating_system, r.tenancy),
        ("m5.large", "Windows", "Dedicated"),
    ),
    (
        "launch_instances",
        [],
        {"purchase_option": "spot", "tags": {"team": "batch"}},
        "ec2",
        lambda r: (r.purchase_option, r.tags["team"]),
        ("spot", "batch"),
    ),
    (
        "create_load_balancers",
        [],
        {
            "lb_type": "network",
            "scheme": "internal",
            "lcu_hours": 50.0,
            "tags": {"tier": "edge"},
        },
        "elb",
        lambda r: (r.lb_type, r.scheme, r.lcu_hours, r.tags["tier"]),
        ("network", "internal", 50.0, "edge"),
    ),
    (
        "create_volumes",
        [],
        {
            "volume_type": "gp3",
            "size_gb": 250,
            "iops": 4000,
            "throughput": 200,
            "tags": {"tier": "data"},
        },
        "ebs",
        lambda r: (r.volume_type, r.size_gb, r.iops, r.throughput, r.tags["tier"]),
        ("gp3", 250, 4000, 200, "data"),
    ),
    (
        "create_functions",
        [],
        {
            "runtime": "nodejs20.x",
            "memory_mb": 512,
            "timeout_seconds": 30,
            "handler": "app.handler",
            "invocations_per_hour": 2000,
            "avg_duration_ms": 250,
            "tags": {"team": "api"},
        },
        "lambda",
        lambda r: (
            r.runtime,
            r.memory_mb,
            r.timeout_seconds,
            r.handler,
            r.invocations_per_hour,
            r.avg_duration_ms,
            r.tags["team"],
        ),
        ("nodejs20.x", 512, 30, "app.handler", 2000, 250, "api"),
    ),
    (
        "create_functions",
        [],
        {"invocation_count": 3000},
        "lambda",
        lambda r: r.invocations_per_hour,
        3000,
    ),
    (
        "create_tables",
        [],
        {
            "billing_mode": "PROVISIONED",
            "rcu": 25,
            "wcu": 30,
            "table_class": "STANDARD_IA",
            "storage_gb": 5.0,
            "tags": {"team": "api"},
        },
        "dynamodb",
        lambda r: (
            r.billing_mode.value,
            r.read_capacity_units,
            r.write_capacity_units,
            r.table_class.value,
            r.storage_gb,
            r.tags["team"],
        ),
        ("PROVISIONED", 25, 30, "STANDARD_IA", 5.0, "api"),
    ),
    (
        "create_rds_instances",
        [],
        {
            "db_instance_class": "db.m5.large",
            "engine": "postgres",
            "engine_version": "15.4",
            "allocated_storage": 100,
            "storage_type": "io1",
            "iops": 3000,
            "multi_az": True,
            "extended_support": True,
            "extended_support_tier": "yr3",
            "tags": {"team": "data"},
        },
        "rds",
        lambda r: (
            r.db_instance_class,
            r.engine,
            r.engine_version,
            r.allocated_storage,
            r.storage_type,
            r.iops,
            r.multi_az,
            r.extended_support,
            r.extended_support_tier,
            r.tags["team"],
        ),
        (
            "db.m5.large",
            "postgres",
            "15.4",
            100,
            "io1",
            3000,
            True,
            True,
            "yr3",
            "data",
        ),
    ),
    (
        "create_eks_clusters",
        [],
        {
            "cluster_name": "c1",
            "kubernetes_version": "1.30",
            "extended_support": True,
            "tags": {"team": "platform"},
        },
        "eks_cluster",
        lambda r: (
            r.cluster_name,
            r.kubernetes_version,
            r.extended_support,
            r.tags["team"],
        ),
        ("c1", "1.30", True, "platform"),
    ),
    (
        "create_eks_nodegroups",
        [{"hour": 0, "action": "create_eks_clusters", "cluster_name": "c1"}],
        {
            "cluster_name": "c1",
            "nodegroup_name": "ng1",
            "instance_types": ["m5.large"],
            "desired_size": 3,
            "min_size": 2,
            "max_size": 5,
            "disk_size": 50,
            "ami_type": "AL2_ARM_64",
            "tags": {"team": "platform"},
        },
        "eks_nodegroup",
        lambda r: (
            r.nodegroup_name,
            r.instance_types,
            r.desired_size,
            r.min_size,
            r.max_size,
            r.disk_size,
            r.ami_type,
            r.tags["team"],
        ),
        ("ng1", ["m5.large"], 3, 2, 5, 50, "AL2_ARM_64", "platform"),
    ),
    (
        "create_ecs_clusters",
        [],
        {"cluster_name": "e1", "tags": {"team": "platform"}},
        "ecs_cluster",
        lambda r: (r.cluster_name, r.tags["team"]),
        ("e1", "platform"),
    ),
    (
        "create_ecs_services",
        [{"hour": 0, "action": "create_ecs_clusters", "cluster_name": "e1"}],
        {
            "cluster_name": "e1",
            "service_name": "svc",
            "task_definition": "task:2",
            "desired_size": 3,
            "launch_type": "FARGATE",
            "cpu": "512",
            "memory": "1024",
            "tags": {"team": "api"},
        },
        "ecs_service",
        lambda r: (
            r.service_name,
            r.task_definition,
            r.desired_count,
            r.launch_type.value,
            r.tags["_cpu"],
            r.tags["_memory"],
            r.tags["team"],
        ),
        ("svc", "task:2", 3, "FARGATE", "512", "1024", "api"),
    ),
    (
        "run_ecs_tasks",
        [{"hour": 0, "action": "create_ecs_clusters", "cluster_name": "e1"}],
        {
            "cluster_name": "e1",
            "task_definition": "task:2",
            "launch_type": "FARGATE",
            "cpu": "512",
            "memory": "1024",
            "tags": {"team": "api"},
        },
        "ecs_task",
        lambda r: (
            r.task_definition_arn,
            r.launch_type.value,
            r.cpu,
            r.memory,
            r.tags["team"],
        ),
        ("task:2", "FARGATE", "512", "1024", "api"),
    ),
    (
        "create_elasticache_clusters",
        [],
        {
            "engine": "memcached",
            "node_type": "cache.m5.large",
            "num_cache_nodes": 3,
            "engine_version": "1.6.22",
            "tags": {"team": "cache"},
        },
        "elasticache",
        lambda r: (
            r.engine,
            r.node_type,
            r.num_cache_nodes,
            r.engine_version,
            r.tags["team"],
        ),
        ("memcached", "cache.m5.large", 3, "1.6.22", "cache"),
    ),
    (
        "create_opensearch_domains",
        [],
        {
            "domain_name": "dom",
            "engine_version": "OpenSearch_2.13",
            "instance_type": "r6g.large.search",
            "instance_count": 3,
            "ebs_volume_size": 200,
            "ebs_volume_type": "gp2",
            "dedicated_master_enabled": True,
            "dedicated_master_type": "m6g.large.search",
            "dedicated_master_count": 3,
            "tags": {"team": "search"},
        },
        "opensearch",
        lambda r: (
            r.domain_name,
            r.engine_version,
            r.instance_type,
            r.instance_count,
            r.ebs_volume_size,
            r.ebs_volume_type,
            r.dedicated_master_enabled,
            r.dedicated_master_type,
            r.dedicated_master_count,
            r.tags["team"],
        ),
        (
            "dom",
            "OpenSearch_2.13",
            "r6g.large.search",
            3,
            200,
            "gp2",
            True,
            "m6g.large.search",
            3,
            "search",
        ),
    ),
    (
        "create_s3_buckets",
        [],
        {
            "bucket_name": "my-bucket",
            "storage_class": "STANDARD_IA",
            "versioning_enabled": True,
            "encryption_enabled": True,
            "storage_gb": 1000,
            "tags": {"team": "assets"},
        },
        "s3",
        lambda r: (
            r.bucket_name,
            r.storage_class.value,
            r.versioning_enabled,
            r.encryption_enabled,
            r.storage_bytes,
            r.tags["team"],
        ),
        ("my-bucket", "STANDARD_IA", True, True, 1000 * 1_073_741_824, "assets"),
    ),
    (
        "create_sqs_queues",
        [],
        {
            "queue_name": "q",
            "fifo_queue": True,
            "message_retention_seconds": 600,
            "visibility_timeout": 60,
            "monthly_requests": 900000000,
            "tags": {"team": "api"},
        },
        "sqs",
        lambda r: (
            r.queue_name,
            r.fifo_queue,
            r.message_retention_seconds,
            r.visibility_timeout_seconds,
            r.monthly_requests,
            r.tags["team"],
        ),
        ("q", True, 600, 60, 900000000, "api"),
    ),
    (
        "create_sns_topics",
        [],
        {
            "topic_name": "t",
            "fifo_topic": True,
            "monthly_notifications": 900000000,
            "tags": {"team": "api"},
        },
        "sns",
        lambda r: (
            r.topic_name,
            r.fifo_topic,
            r.monthly_notifications,
            r.tags["team"],
        ),
        ("t.fifo", True, 900000000, "api"),
    ),
    (
        "create_nat_gateways",
        [],
        {
            "subnet_id": "subnet-custom",
            "connectivity_type": "public",
            "data_transfer_gb": 500.0,
            "allocation_id": "eipalloc-custom",
            "tags": {"team": "network"},
        },
        "natgateway",
        lambda r: (
            r.subnet_id,
            r.connectivity_type,
            r.data_processed_gb,
            r.elastic_ip_allocation_id,
            r.tags["team"],
        ),
        ("subnet-custom", "public", 500.0, "eipalloc-custom", "network"),
    ),
    (
        "create_public_ipv4_addresses",
        [],
        {"address_status": "idle", "tags": {"team": "network"}},
        "public_ipv4",
        lambda r: (r.address_status, r.tags["team"]),
        ("idle", "network"),
    ),
    (
        "create_vpc_endpoints",
        [],
        {
            "availability_zone_count": 2,
            "endpoint_service": "sqs",
            "gb_per_hour": 7.5,
            "tags": {"team": "network"},
            "vpc_id": "vpc-custom",
        },
        "vpc_endpoint",
        lambda r: (
            r.availability_zone_count,
            r.endpoint_service,
            r.gb_per_hour,
            r.tags["team"],
            r.vpc_id,
        ),
        (2, "com.amazonaws.us-east-1.sqs", 7.5, "network", "vpc-custom"),
    ),
    (
        "create_transit_gateways",
        [],
        {"tags": {"team": "network"}, "transit_gateway_name": "core"},
        "transit_gateway",
        lambda r: (r.tags["team"], r.transit_gateway_name),
        ("network", "core"),
    ),
    (
        "create_transit_gateway_attachments",
        [{"hour": 0, "action": "create_transit_gateways", "transit_gateway_name": "core"}],
        {
            "gb_per_hour": 7.5,
            "tags": {"team": "network"},
            "transit_gateway_name": "core",
            "vpc_id": "vpc-custom",
        },
        "transit_gateway_attachment",
        lambda r: (r.gb_per_hour, r.tags["team"], r.transit_gateway_name, r.vpc_id),
        (7.5, "network", "core", "vpc-custom"),
    ),
    (
        "create_log_groups",
        [],
        {
            "log_group_name": "/custom/group",
            "retention_days": 14,
            "stored_bytes": 12345,
            "ingested_bytes_per_month": 67890,
            "tags": {"team": "logs"},
        },
        "cloudwatchlogs",
        lambda r: (
            r.log_group_name,
            r.retention_days,
            r.stored_bytes,
            r.ingested_bytes_per_month,
            r.tags["team"],
        ),
        ("/custom/group", 14, 12345, 67890, "logs"),
    ),
    (
        "create_cloudwatch_metrics",
        [],
        {
            "metric_namespace": "Custom/Metrics",
            "metric_count": 321,
            "monthly_requests": 654,
            "monthly_metrics_requested": 987,
            "tags": {"team": "ops"},
        },
        "cloudwatch_metrics",
        lambda r: (
            r.metric_namespace,
            r.metric_count,
            r.monthly_requests,
            r.monthly_metrics_requested,
            r.tags["team"],
        ),
        ("Custom/Metrics", 321, 654, 987, "ops"),
    ),
    (
        "create_cloudwatch_alarms",
        [],
        {
            "alarm_name": "custom-alarm",
            "alarm_type": "high_resolution",
            "metric_count": 7,
            "tags": {"team": "ops"},
        },
        "cloudwatch_alarm",
        lambda r: (r.alarm_name, r.alarm_type, r.metric_count, r.tags["team"]),
        ("custom-alarm", "high_resolution", 7, "ops"),
    ),
    (
        "create_cloudwatch_dashboards",
        [],
        {"dashboard_name": "custom-board", "metric_count": 12, "tags": {"team": "ops"}},
        "cloudwatch_dashboard",
        lambda r: (r.dashboard_name, r.metric_count, r.tags["team"]),
        ("custom-board", 12, "ops"),
    ),
    (
        "create_api_gateways",
        [],
        {
            "api_name": "my-api",
            "api_type": "HTTP",
            "endpoint_type": "EDGE",
            "monthly_requests": 500000,
            "tags": {"team": "api"},
        },
        "apigateway",
        lambda r: (
            r.api_name,
            r.api_type,
            r.endpoint_type,
            r.monthly_requests,
            r.tags["team"],
        ),
        ("my-api", "HTTP", "EDGE", 500000, "api"),
    ),
    (
        "create_cloudfront_distributions",
        [],
        {
            "origin_domain": "origin.example.com",
            "price_class": "PriceClass_200",
            "monthly_requests": 500000,
            "data_transfer_gb": 250.0,
            "tags": {"team": "cdn"},
        },
        "cloudfront",
        lambda r: (
            r.origin_domain,
            r.price_class,
            r.monthly_requests,
            r.data_transfer_gb,
            r.tags["team"],
        ),
        ("origin.example.com", "PriceClass_200", 500000, 250.0, "cdn"),
    ),
    (
        "create_secrets",
        [],
        {
            "secret_name": "my-secret",
            "rotation_enabled": True,
            "monthly_api_calls": 5000,
            "tags": {"team": "security"},
        },
        "secretsmanager",
        lambda r: (
            r.secret_name,
            r.rotation_enabled,
            r.monthly_api_calls,
            r.tags["team"],
        ),
        ("my-secret", True, 5000, "security"),
    ),
    (
        "create_kms_keys",
        [],
        {
            "key_spec": "RSA_2048",
            "key_usage": "SIGN_VERIFY",
            "monthly_requests": 20000,
            "tags": {"team": "security"},
        },
        "kms",
        lambda r: (
            r.key_spec,
            r.key_usage,
            r.monthly_requests,
            r.tags["team"],
        ),
        ("RSA_2048", "SIGN_VERIFY", 20000, "security"),
    ),
    (
        "create_bedrock_endpoints",
        [],
        {
            "endpoint_name": "ep",
            "provider": "Anthropic",
            "model_id": "Claude 3.5 Sonnet",
            "tier": "standard",
            "hourly_input_tokens": 11,
            "hourly_output_tokens": 22,
            "hourly_cache_read_tokens": 33,
            "hourly_cache_write_tokens": 44,
            "tags": {"team": "ai"},
        },
        "bedrock",
        lambda r: (
            r.endpoint_name,
            r.provider,
            r.model_id,
            r.tier,
            r.hourly_input_tokens,
            r.hourly_output_tokens,
            r.hourly_cache_read_tokens,
            r.hourly_cache_write_tokens,
            r.tags["team"],
        ),
        ("ep", "Anthropic", "Claude 3.5 Sonnet", "standard", 11, 22, 33, 44, "ai"),
    ),
    (
        "create_bedrock_endpoints",
        [],
        {"provider": "Amazon", "model": "Nova 2.0 Pro"},
        "bedrock",
        lambda r: (r.provider, r.model_id),
        ("Amazon", "Nova 2.0 Pro"),
    ),
    (
        "create_athena_workgroups",
        [],
        {"workgroup_name": "ad-hoc", "monthly_tb_scanned": 2.5, "tags": {"team": "data"}},
        "athena_workgroup",
        lambda r: (r.workgroup_name, r.monthly_tb_scanned, r.tags["team"]),
        ("ad-hoc", 2.5, "data"),
    ),
    (
        "create_athena_capacity_reservations",
        [],
        {"reservation_name": "dashboards", "dpus": 12, "tags": {"team": "bi"}},
        "athena_capacity_reservation",
        lambda r: (r.reservation_name, r.dpus, r.tags["team"]),
        ("dashboards", 12, "bi"),
    ),
    (
        "create_glue_jobs",
        [],
        {
            "job_name": "nightly",
            "execution_class": "FLEX",
            "dpus": 20,
            "start_hour_utc": 5,
            "run_every_hours": 12,
            "run_minutes": 90,
            "tags": {"team": "data"},
        },
        "glue_job",
        lambda r: (
            r.job_name,
            r.execution_class.value,
            r.dpus,
            r.start_hour_utc,
            r.run_every_hours,
            r.run_minutes,
            r.tags["team"],
        ),
        ("nightly", "FLEX", 20, 5, 12, 90, "data"),
    ),
    (
        "create_glue_crawlers",
        [],
        {
            "crawler_name": "lake",
            "dpus": 3,
            "start_hour_utc": 5,
            "run_every_hours": 6,
            "run_minutes": 15,
            "tags": {"team": "data"},
        },
        "glue_crawler",
        lambda r: (
            r.crawler_name,
            r.dpus,
            r.start_hour_utc,
            r.run_every_hours,
            r.run_minutes,
            r.tags["team"],
        ),
        ("lake", 3, 5, 6, 15, "data"),
    ),
    (
        "create_glue_catalogs",
        [],
        {"stored_objects": 7, "monthly_requests": 11, "tags": {"team": "data"}},
        "glue_catalog",
        lambda r: (r.stored_objects, r.monthly_requests, r.tags["team"]),
        (7, 11, "data"),
    ),
    (
        "create_redshift_clusters",
        [],
        {
            "node_type": "ra3.4xlarge",
            "number_of_nodes": 4,
            "tags": {"team": "warehouse"},
        },
        "redshift",
        lambda r: (r.node_type, r.number_of_nodes, r.tags["team"]),
        ("ra3.4xlarge", 4, "warehouse"),
    ),
    (
        "create_sagemaker_endpoints",
        [],
        {
            "endpoint_name": "rank",
            "instance_type": "ml.g5.xlarge",
            "instance_count": 2,
            "tags": {"team": "ml"},
        },
        "sagemaker_endpoint",
        lambda r: (r.endpoint_name, r.instance_type, r.instance_count, r.tags["team"]),
        ("rank", "ml.g5.xlarge", 2, "ml"),
    ),
    (
        "create_sagemaker_notebooks",
        [],
        {"notebook_name": "lab", "instance_type": "ml.m5.xlarge", "tags": {"team": "ml"}},
        "sagemaker_notebook",
        lambda r: (r.notebook_name, r.instance_type, r.instance_count, r.tags["team"]),
        ("lab", "ml.m5.xlarge", 1, "ml"),
    ),
    (
        "create_sagemaker_jobs",
        [],
        {
            "job_name": "features",
            "job_type": "processing",
            "instance_type": "ml.c5.xlarge",
            "instance_count": 3,
            "duration_hours": 5,
            "tags": {"team": "ml"},
        },
        "sagemaker_job",
        lambda r: (
            r.job_name.rpartition("-")[0],
            r.job_type,
            r.instance_type,
            r.instance_count,
            r.duration_hours,
            r.tags["team"],
        ),
        ("features", "processing", "ml.c5.xlarge", 3, 5, "ml"),
    ),
]


@pytest.mark.parametrize(
    ("action", "prerequisites", "fields", "resource_type", "getter", "expected"),
    _FIELD_CASES,
    ids=[f"{case[0]}-{sorted(case[2])[0]}" for case in _FIELD_CASES],
)
def test_create_action_applies_each_accepted_field(
    action: str,
    prerequisites: list[dict[str, Any]],
    fields: dict[str, Any],
    resource_type: str,
    getter: Any,
    expected: Any,
) -> None:
    """Setting a create-event field must reach the created resource."""
    events = [*prerequisites, {"hour": 0, "action": action, "count": 1, **fields}]
    director, _ = _run(events)
    resource = _only_resource(director, resource_type)
    assert getter(resource) == expected


# (id, create action, create field, value, selector type, update action, expected price)
_BILLABLE_CREATE_CASES: list[tuple[str, str, str, Any, str, str]] = [
    ("s3", "create_s3_buckets", "storage_gb", 1000, "s3", "update_s3_bucket_storage"),
    ("sqs", "create_sqs_queues", "monthly_requests", 900000000, "sqs", "update_sqs_queues"),
    ("sns", "create_sns_topics", "monthly_notifications", 900000000, "sns", "update_sns_topics"),
    ("nat", "create_nat_gateways", "data_transfer_gb", 500.0, "natgateway", "update_nat_gateways"),
    ("elb", "create_load_balancers", "lcu_hours", 50.0, "elb", "update_load_balancers"),
]


def _expected_hourly_price(service: str, value: Any, loader: Any) -> float:
    if service == "s3":
        items = loader.price_s3(storage_class="STANDARD", storage_gb=float(value), region=_REGION)
    elif service == "sqs":
        items = loader.price_sqs(fifo_queue=False, monthly_requests=value, region=_REGION)
    elif service == "sns":
        items = loader.price_sns(monthly_notifications=value, region=_REGION, fifo_topic=False)
    elif service == "nat":
        items = loader.price_natgateway(data_processed_gb=float(value), region=_REGION)
    elif service == "elb":
        items = loader.price_elb(lb_type="application", region=_REGION, lcu_hours=float(value))
    else:  # pragma: no cover - table-driven
        raise AssertionError(service)
    return sum_line_items(items)


def _checkpoint_cost(records: list[dict[str, Any]], hour: int) -> float:
    matches = [
        record
        for record in records
        if record["event_type"] == "hourly_checkpoint" and record["hour"] == hour
    ]
    assert len(matches) == 1
    return float(matches[0]["total_expected_cost"])


@pytest.mark.parametrize(
    ("service", "create_action", "field", "value", "selector_type", "update_action"),
    _BILLABLE_CREATE_CASES,
    ids=[case[0] for case in _BILLABLE_CREATE_CASES],
)
def test_create_with_value_bills_same_as_create_then_update(
    service: str,
    create_action: str,
    field: str,
    value: Any,
    selector_type: str,
    update_action: str,
) -> None:
    """Create-with-value must bill from the first hour at the same rate as updating to it."""
    created, created_records = _run(
        [{"hour": 0, "action": create_action, "count": 1, field: value}],
        duration_hours=4,
    )
    _updated, updated_records = _run(
        [
            {"hour": 0, "action": create_action, "count": 1},
            {
                "hour": 2,
                "action": update_action,
                "count": 1,
                "selector": f"resource_type={selector_type}",
                field: value,
            },
        ],
        duration_hours=4,
    )
    expected = _expected_hourly_price(service, value, created.pricing_loader)
    create_hourly = _checkpoint_cost(created_records, 1)
    update_hourly = _checkpoint_cost(updated_records, 3)
    assert create_hourly == pytest.approx(expected, rel=0, abs=1e-9)
    assert update_hourly == pytest.approx(expected, rel=0, abs=1e-9)
    assert create_hourly == pytest.approx(update_hourly, rel=0, abs=1e-9)


def test_create_only_billable_fields_change_hourly_cost() -> None:
    """KMS, CloudFront and RDS create fields that have no update action still bill."""
    cases = [
        (
            "kms",
            "create_kms_keys",
            {"monthly_requests": 5000000},
            lambda loader: sum_line_items(
                loader.price_kms(
                    key_spec="SYMMETRIC_DEFAULT", monthly_requests=5000000, region=_REGION
                )
            ),
        ),
        (
            "cloudfront",
            "create_cloudfront_distributions",
            {"monthly_requests": 300000000},
            lambda loader: sum_line_items(
                loader.price_cloudfront(
                    monthly_requests=300000000, data_transfer_gb=100.0, region=_REGION
                )
            ),
        ),
        (
            "rds",
            "create_rds_instances",
            {
                "db_instance_class": "db.t3.medium",
                "engine": "mysql",
                "storage_type": "io1",
                "allocated_storage": 100,
                "iops": 3000,
            },
            lambda loader: sum_line_items(
                loader.price_rds(
                    engine="mysql",
                    db_instance_class="db.t3.medium",
                    allocated_storage=100,
                    storage_type="io1",
                    iops=3000,
                    multi_az=False,
                    region=_REGION,
                    extended_support=False,
                    extended_support_tier="yr1_yr2",
                    engine_version="8.0",
                )
            ),
        ),
    ]
    for service, action, fields, expected_price in cases:
        director, records = _run(
            [{"hour": 0, "action": action, "count": 1, **fields}], duration_hours=2
        )
        expected = expected_price(director.pricing_loader)
        assert _checkpoint_cost(records, 1) == pytest.approx(expected, rel=0, abs=1e-9), service
