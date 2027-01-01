"""Explicit zero values must not be replaced by defaults (issue #101).

Fields read as ``value or default`` turned a deliberate ``0`` into the
default. Where zero is valid (request counts, data volumes, desired counts,
visibility timeout, storage sizes, tokens) the director must keep it; where
AWS rejects zero (memory, volume size, allocated storage, provisioned capacity,
cache nodes, retention days) scenario validation must reject it at load time.

The count field stays ``event.count or 1``: ``count: 0`` is already rejected by
``ScriptedEvent.count``'s ``ge=1`` constraint, so it cannot reach the director.
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from curgen.director import FluxDirector
from curgen.scenario import (
    BaselineResource,
    PatternAction,
    ScenarioConfig,
    ScriptedEvent,
    StochasticDynamoDBCreateConfig,
    StochasticEBSCreateConfig,
    StochasticLambdaCreateConfig,
    StochasticRDSCreateConfig,
    WastePattern,
)

_ACCOUNT = "123456789012"
_REGION = "us-east-1"


def _run(
    events: list[dict[str, Any]], *, baseline: list[dict[str, Any]] | None = None
) -> FluxDirector:
    output = Path(tempfile.mkdtemp())
    payload: dict[str, Any] = {
        "seed": 42,
        "company": "Test Corp",
        "simulation": {
            "start_date": "2024-01-01T00:00:00",
            "duration_hours": 3,
            "accounts": [{"id": _ACCOUNT, "name": "test", "regions": [_REGION]}],
        },
        "demand": {"enabled": False},
        "scripted_events": events,
    }
    if baseline is not None:
        payload["baseline"] = {"resources": baseline}
    director = FluxDirector(scenario=ScenarioConfig.model_validate(payload), output_dir=output)
    director.run()
    return director


def _resource(director: FluxDirector, resource_type: str) -> Any:
    matches = [
        resource
        for resource in director.world.resources.values()
        if resource.resource_type == resource_type
    ]
    assert len(matches) == 1, f"expected one {resource_type}, found {len(matches)}"
    return matches[0]


_ZERO_CREATE_CASES: list[tuple[str, list[dict[str, Any]], str, Any, Any]] = [
    (
        "ecs-desired-size",
        [
            {"hour": 0, "action": "create_ecs_clusters", "cluster_name": "e1"},
            {
                "hour": 0,
                "action": "create_ecs_services",
                "cluster_name": "e1",
                "desired_size": 0,
            },
        ],
        "ecs_service",
        lambda r: r.desired_count,
        0,
    ),
    (
        "eks-desired-and-min-size",
        [
            {"hour": 0, "action": "create_eks_clusters", "cluster_name": "c1"},
            {
                "hour": 0,
                "action": "create_eks_nodegroups",
                "cluster_name": "c1",
                "desired_size": 0,
                "min_size": 0,
            },
        ],
        "eks_nodegroup",
        lambda r: (r.desired_size, r.min_size),
        (0, 0),
    ),
    (
        "api-gateway-monthly-requests",
        [{"hour": 0, "action": "create_api_gateways", "monthly_requests": 0}],
        "apigateway",
        lambda r: r.monthly_requests,
        0,
    ),
    (
        "cloudfront-data-transfer-and-requests",
        [
            {
                "hour": 0,
                "action": "create_cloudfront_distributions",
                "monthly_requests": 0,
                "data_transfer_gb": 0,
            }
        ],
        "cloudfront",
        lambda r: (r.monthly_requests, r.data_transfer_gb),
        (0, 0.0),
    ),
    (
        "secret-monthly-api-calls",
        [{"hour": 0, "action": "create_secrets", "monthly_api_calls": 0}],
        "secretsmanager",
        lambda r: r.monthly_api_calls,
        0,
    ),
    (
        "glue-catalog-objects-and-requests",
        [
            {
                "hour": 0,
                "action": "create_glue_catalogs",
                "stored_objects": 0,
                "monthly_requests": 0,
            }
        ],
        "glue_catalog",
        lambda r: (r.stored_objects, r.monthly_requests),
        (0, 0),
    ),
    (
        "athena-monthly-tb-scanned",
        [{"hour": 0, "action": "create_athena_workgroups", "monthly_tb_scanned": 0}],
        "athena_workgroup",
        lambda r: r.monthly_tb_scanned,
        0,
    ),
    (
        "sqs-monthly-requests-and-visibility-timeout",
        [
            {
                "hour": 0,
                "action": "create_sqs_queues",
                "monthly_requests": 0,
                "visibility_timeout": 0,
            }
        ],
        "sqs",
        lambda r: (r.monthly_requests, r.visibility_timeout_seconds),
        (0, 0),
    ),
    (
        "sns-monthly-notifications",
        [{"hour": 0, "action": "create_sns_topics", "monthly_notifications": 0}],
        "sns",
        lambda r: r.monthly_notifications,
        0,
    ),
    (
        "kms-monthly-requests",
        [{"hour": 0, "action": "create_kms_keys", "monthly_requests": 0}],
        "kms",
        lambda r: r.monthly_requests,
        0,
    ),
    (
        "dynamodb-storage-gb",
        [{"hour": 0, "action": "create_tables", "storage_gb": 0}],
        "dynamodb",
        lambda r: r.storage_gb,
        0.0,
    ),
    (
        "s3-storage-gb",
        [{"hour": 0, "action": "create_s3_buckets", "storage_gb": 0}],
        "s3",
        lambda r: r.storage_bytes,
        0,
    ),
    (
        "log-group-stored-and-ingested-bytes",
        [
            {
                "hour": 0,
                "action": "create_log_groups",
                "stored_bytes": 0,
                "ingested_bytes_per_month": 0,
            }
        ],
        "cloudwatchlogs",
        lambda r: (r.stored_bytes, r.ingested_bytes_per_month),
        (0, 0),
    ),
    (
        "cloudwatch-metrics-metric-count",
        [{"hour": 0, "action": "create_cloudwatch_metrics", "metric_count": 0}],
        "cloudwatch_metrics",
        lambda r: r.metric_count,
        0,
    ),
    (
        "cloudwatch-dashboards-metric-count",
        [{"hour": 0, "action": "create_cloudwatch_dashboards", "metric_count": 0}],
        "cloudwatch_dashboard",
        lambda r: r.metric_count,
        0,
    ),
    (
        "lambda-invocations-per-hour",
        [{"hour": 0, "action": "create_functions", "invocations_per_hour": 0}],
        "lambda",
        lambda r: r.invocations_per_hour,
        0,
    ),
]


@pytest.mark.parametrize(
    ("events", "resource_type", "getter", "expected"),
    [case[1:] for case in _ZERO_CREATE_CASES],
    ids=[case[0] for case in _ZERO_CREATE_CASES],
)
def test_create_events_honour_explicit_zero(
    events: list[dict[str, Any]],
    resource_type: str,
    getter: Any,
    expected: Any,
) -> None:
    """A deliberate zero on a create event reaches the resource unchanged."""
    director = _run(events)
    assert getter(_resource(director, resource_type)) == expected


_ZERO_UPDATE_CASES: list[tuple[str, list[dict[str, Any]], str, Any, Any]] = [
    (
        "s3-storage",
        [
            {"hour": 0, "action": "create_s3_buckets", "storage_gb": 1000},
            {
                "hour": 1,
                "action": "update_s3_bucket_storage",
                "selector": "resource_type=s3",
                "storage_gb": 0,
            },
        ],
        "s3",
        lambda r: r.storage_bytes,
        0,
    ),
    (
        "sqs-monthly-requests",
        [
            {"hour": 0, "action": "create_sqs_queues", "monthly_requests": 1000},
            {
                "hour": 1,
                "action": "update_sqs_queues",
                "selector": "resource_type=sqs",
                "monthly_requests": 0,
            },
        ],
        "sqs",
        lambda r: r.monthly_requests,
        0,
    ),
    (
        "sns-monthly-notifications",
        [
            {"hour": 0, "action": "create_sns_topics", "monthly_notifications": 1000},
            {
                "hour": 1,
                "action": "update_sns_topics",
                "selector": "resource_type=sns",
                "monthly_notifications": 0,
            },
        ],
        "sns",
        lambda r: r.monthly_notifications,
        0,
    ),
    (
        "nat-data-transfer",
        [
            {"hour": 0, "action": "create_nat_gateways", "data_transfer_gb": 100},
            {
                "hour": 1,
                "action": "update_nat_gateways",
                "selector": "resource_type=natgateway",
                "data_transfer_gb": 0,
            },
        ],
        "natgateway",
        lambda r: r.data_processed_gb,
        0.0,
    ),
    (
        "vpc-endpoint-gb-per-hour",
        [
            {"hour": 0, "action": "create_vpc_endpoints", "gb_per_hour": 100},
            {"hour": 1, "action": "update_vpc_endpoints", "gb_per_hour": 0},
        ],
        "vpc_endpoint",
        lambda r: r.gb_per_hour,
        0.0,
    ),
    (
        "elb-lcu-hours",
        [
            {"hour": 0, "action": "create_load_balancers", "lcu_hours": 50},
            {
                "hour": 1,
                "action": "update_load_balancers",
                "selector": "resource_type=elb",
                "lcu_hours": 0,
            },
        ],
        "elb",
        lambda r: r.lcu_hours,
        0.0,
    ),
    (
        "api-gateway-monthly-requests",
        [
            {"hour": 0, "action": "create_api_gateways", "monthly_requests": 500},
            {
                "hour": 1,
                "action": "update_api_gateways",
                "selector": "resource_type=apigateway",
                "monthly_requests": 0,
            },
        ],
        "apigateway",
        lambda r: r.monthly_requests,
        0,
    ),
    (
        "secret-monthly-api-calls",
        [
            {"hour": 0, "action": "create_secrets", "monthly_api_calls": 500},
            {
                "hour": 1,
                "action": "update_secrets",
                "selector": "resource_type=secretsmanager",
                "monthly_api_calls": 0,
            },
        ],
        "secretsmanager",
        lambda r: r.monthly_api_calls,
        0,
    ),
    (
        "eks-nodegroup-desired-size",
        [
            {"hour": 0, "action": "create_eks_clusters", "cluster_name": "c1"},
            {
                "hour": 0,
                "action": "create_eks_nodegroups",
                "cluster_name": "c1",
                "desired_size": 2,
                "min_size": 0,
                "max_size": 5,
            },
            {
                "hour": 1,
                "action": "scale_eks_nodegroups",
                "selector": "resource_type=eks_nodegroup",
                "desired_size": 0,
            },
        ],
        "eks_nodegroup",
        lambda r: r.desired_size,
        0,
    ),
    (
        "ecs-service-desired-size",
        [
            {"hour": 0, "action": "create_ecs_clusters", "cluster_name": "e1"},
            {
                "hour": 0,
                "action": "create_ecs_services",
                "cluster_name": "e1",
                "desired_size": 2,
            },
            {
                "hour": 1,
                "action": "update_ecs_services",
                "selector": "resource_type=ecs_service",
                "desired_size": 0,
            },
        ],
        "ecs_service",
        lambda r: r.desired_count,
        0,
    ),
    (
        "lambda-invocations-per-hour",
        [
            {"hour": 0, "action": "create_functions", "invocations_per_hour": 1000},
            {
                "hour": 1,
                "action": "invoke_functions",
                "selector": "resource_type=lambda",
                "invocations_per_hour": 0,
            },
        ],
        "lambda",
        lambda r: r.invocations_per_hour,
        0,
    ),
    (
        "glue-start-hour",
        [
            {"hour": 0, "action": "create_glue_jobs", "start_hour_utc": 5},
            {"hour": 1, "action": "update_glue_jobs", "start_hour_utc": 0},
        ],
        "glue_job",
        lambda r: r.start_hour_utc,
        0,
    ),
    (
        "athena-monthly-tb-scanned",
        [
            {"hour": 0, "action": "create_athena_workgroups", "monthly_tb_scanned": 50},
            {
                "hour": 1,
                "action": "update_athena_workgroups",
                "selector": "resource_type=athena_workgroup",
                "monthly_tb_scanned": 0,
            },
        ],
        "athena_workgroup",
        lambda r: r.monthly_tb_scanned,
        0,
    ),
    (
        "bedrock-tokens",
        [
            {
                "hour": 0,
                "action": "create_bedrock_endpoints",
                "hourly_input_tokens": 1000,
                "hourly_output_tokens": 200,
            },
            {
                "hour": 1,
                "action": "update_bedrock_endpoints",
                "selector": "resource_type=bedrock",
                "hourly_input_tokens": 0,
                "hourly_output_tokens": 0,
                "hourly_cache_read_tokens": 0,
                "hourly_cache_write_tokens": 0,
            },
        ],
        "bedrock",
        lambda r: (
            r.hourly_input_tokens,
            r.hourly_output_tokens,
            r.hourly_cache_read_tokens,
            r.hourly_cache_write_tokens,
        ),
        (0, 0, 0, 0),
    ),
]


@pytest.mark.parametrize(
    ("events", "resource_type", "getter", "expected"),
    [case[1:] for case in _ZERO_UPDATE_CASES],
    ids=[case[0] for case in _ZERO_UPDATE_CASES],
)
def test_update_events_honour_explicit_zero(
    events: list[dict[str, Any]],
    resource_type: str,
    getter: Any,
    expected: Any,
) -> None:
    """A deliberate zero on an update event is written, not replaced by the default."""
    director = _run(events)
    assert getter(_resource(director, resource_type)) == expected


def test_baseline_dynamodb_zero_storage_is_preserved() -> None:
    """The baseline dispatcher no longer turns storage_gb_ddb=0 into 1.0."""
    director = _run(
        [],
        baseline=[
            {
                "service": "dynamodb",
                "billing_mode": "PAY_PER_REQUEST",
                "storage_gb_ddb": 0,
            }
        ],
    )
    assert _resource(director, "dynamodb").storage_gb == 0.0


_INVALID_ZERO_EVENT_FIELDS: list[tuple[str, dict[str, Any]]] = [
    ("lambda-memory", {"action": "create_functions", "memory_mb": 0}),
    ("lambda-timeout", {"action": "create_functions", "timeout_seconds": 0}),
    ("ebs-size", {"action": "create_volumes", "size_gb": 0}),
    ("ebs-iops", {"action": "create_volumes", "iops": 0}),
    ("ebs-throughput", {"action": "create_volumes", "throughput": 0}),
    ("rds-allocated-storage", {"action": "create_rds_instances", "allocated_storage": 0}),
    ("dynamodb-rcu", {"action": "create_tables", "rcu": 0}),
    ("dynamodb-wcu", {"action": "create_tables", "wcu": 0}),
    ("dynamodb-update-rcu", {"action": "update_table_capacity", "rcu": 0}),
    ("dynamodb-update-wcu", {"action": "update_table_capacity", "wcu": 0}),
    ("elasticache-nodes", {"action": "create_elasticache_clusters", "num_cache_nodes": 0}),
    ("logs-retention", {"action": "create_log_groups", "retention_days": 0}),
    ("eks-max-size", {"action": "create_eks_nodegroups", "max_size": 0}),
    ("opensearch-instance-count", {"action": "create_opensearch_domains", "instance_count": 0}),
    ("redshift-nodes", {"action": "create_redshift_clusters", "number_of_nodes": 0}),
]


@pytest.mark.parametrize(
    "fields",
    [case[1] for case in _INVALID_ZERO_EVENT_FIELDS],
    ids=[case[0] for case in _INVALID_ZERO_EVENT_FIELDS],
)
def test_scripted_event_rejects_zero_where_aws_invalid(fields: dict[str, Any]) -> None:
    """Zero is rejected at scenario load for fields AWS requires to be positive."""
    with pytest.raises(ValidationError):
        ScriptedEvent(hour=0, **fields)


@pytest.mark.parametrize(
    "fields",
    [
        {"service": "ebs", "size_gb": 0},
        {"service": "lambda", "memory_mb": 0},
        {"service": "rds", "allocated_storage": 0},
        {"service": "dynamodb", "read_capacity_units": 0},
        {"service": "dynamodb", "write_capacity_units": 0},
        {"service": "elasticache", "num_cache_nodes": 0},
    ],
)
def test_baseline_rejects_zero_where_aws_invalid(fields: dict[str, Any]) -> None:
    """Baseline validation rejects zero for fields AWS requires to be positive."""
    with pytest.raises(ValidationError):
        BaselineResource(**fields)


def test_waste_rejects_zero_volume_size() -> None:
    with pytest.raises(ValidationError):
        WastePattern(type="unattached_ebs", size_gb=0)


@pytest.mark.parametrize(
    ("factory", "message"),
    [
        (
            lambda: StochasticLambdaCreateConfig(rate_per_day=(1, 1), memory_range=(0, 512)),
            "memory_range",
        ),
        (
            lambda: StochasticEBSCreateConfig(rate_per_day=(1, 1), size_range=(0, 500)),
            "size_range",
        ),
        (
            lambda: StochasticDynamoDBCreateConfig(rate_per_day=(1, 1), rcu_range=(0, 10)),
            "rcu_range",
        ),
        (
            lambda: StochasticDynamoDBCreateConfig(rate_per_day=(1, 1), wcu_range=(0, 10)),
            "wcu_range",
        ),
        (
            lambda: StochasticRDSCreateConfig(
                rate_per_day=(1, 1), allocated_storage_range=(0, 100)
            ),
            "allocated_storage_range",
        ),
    ],
)
def test_stochastic_create_ranges_reject_zero(factory: Any, message: str) -> None:
    """Stochastic create ranges reject zero with the field named in the error."""
    with pytest.raises(ValidationError, match=message):
        factory()


def test_count_zero_is_rejected_so_count_or_one_is_safe() -> None:
    """count: 0 already fails validation, so event.count or 1 never replaces a valid zero."""
    with pytest.raises(ValidationError):
        ScriptedEvent(hour=0, action="launch_instances", count=0)
    with pytest.raises(ValidationError):
        PatternAction(action="launch_instances", count=0)
