"""What each service bills from creation, through a change, to deletion.

One scripted lifecycle per service, read back from the CUR 2.0 files, the
FOCUS files and the ground truth. Line item prices are pinned in the per-service modules; this one
checks that the right attributes reach pricing, that a change re-prices from the
hour it happens, and that nothing is billed after the resource goes away.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from curgen.pricing import LineItem, PricingLoader, sum_line_items
from tests.service_helpers import run_events

GIB = 1024**3
_Price = Callable[[PricingLoader], list[LineItem]]


@dataclass(frozen=True)
class Lifecycle:
    """A scripted lifecycle and the line items it should bill before and after its change."""

    create: tuple[str, dict[str, Any]]
    remove: str
    product_code: str
    usage_types: set[str]
    before: _Price
    change: tuple[str, dict[str, Any]] | None = None
    after: _Price | None = None
    #: Service-specific fields the ground-truth creation record must carry.
    recorded: dict[str, Any] = field(default_factory=dict)


LIFECYCLES: dict[str, Lifecycle] = {
    "lambda": Lifecycle(
        create=(
            "create_functions",
            {"memory_mb": 1024, "invocations_per_hour": 1000, "avg_duration_ms": 100},
        ),
        change=("invoke_functions", {"invocations_per_hour": 5000, "avg_duration_ms": 250}),
        remove="delete_functions",
        product_code="AWSLambda",
        usage_types={"Request", "Lambda-GB-Second"},
        before=lambda p: p.price_lambda(1024, "us-east-1", 1000, 100),
        after=lambda p: p.price_lambda(1024, "us-east-1", 5000, 250),
        recorded={"memory_mb": 1024, "invocations_per_hour": 1000, "avg_duration_ms": 100},
    ),
    "dynamodb": Lifecycle(
        create=(
            "create_tables",
            {"billing_mode": "PROVISIONED", "rcu": 10, "wcu": 20, "storage_gb": 50},
        ),
        change=("update_table_capacity", {"rcu": 100, "wcu": 40}),
        remove="delete_tables",
        product_code="AmazonDynamoDB",
        usage_types={"ReadCapacityUnit-Hrs", "WriteCapacityUnit-Hrs", "TimedStorage-ByteHrs"},
        before=lambda p: p.price_dynamodb("PROVISIONED", 10, 20, 50.0),
        after=lambda p: p.price_dynamodb("PROVISIONED", 100, 40, 50.0),
        recorded={
            "billing_mode": "PROVISIONED",
            "read_capacity_units": 10,
            "write_capacity_units": 20,
        },
    ),
    "ebs": Lifecycle(
        create=("create_volumes", {"volume_type": "gp3", "size_gb": 100}),
        change=("modify_volumes", {"size_gb": 300, "iops": 5000, "throughput": 200}),
        remove="delete_volumes",
        # AWS bills EBS under EC2; there is no "AmazonEBS" product code.
        product_code="AmazonEC2",
        usage_types={
            "EBS:VolumeUsage.gp3",
            "EBS:VolumeP-IOPS.gp3",
            "EBS:VolumeP-Throughput.gp3",
        },
        before=lambda p: p.price_ebs("gp3", 100),
        after=lambda p: p.price_ebs("gp3", 300, 5000, 200),
        recorded={"volume_type": "gp3", "size_gb": 100},
    ),
    "elb": Lifecycle(
        create=("create_load_balancers", {"lb_type": "network", "scheme": "internal"}),
        change=("update_load_balancers", {"lcu_hours": 12.5}),
        remove="delete_load_balancers",
        product_code="AWSELB",
        usage_types={"LoadBalancerUsage", "LCUUsage"},
        before=lambda p: p.price_elb("network"),
        after=lambda p: p.price_elb("network", lcu_hours=12.5),
        recorded={"lb_type": "network", "scheme": "internal"},
    ),
    "eks_cluster": Lifecycle(
        create=("create_eks_clusters", {"cluster_name": "prod"}),
        remove="delete_eks_clusters",
        product_code="AmazonEKS",
        usage_types={"USE1-AmazonEKS-Hours:perCluster"},
        before=lambda p: p.price_eks_cluster(),
    ),
    "eks_nodegroup": Lifecycle(
        create=(
            "create_eks_nodegroups",
            {
                "cluster_name": "prod",
                "instance_types": ["m5.large"],
                "desired_size": 2,
                "min_size": 1,
                "max_size": 9,
            },
        ),
        change=("scale_eks_nodegroups", {"desired_size": 5}),
        remove="delete_eks_nodegroups",
        product_code="AmazonEC2",
        usage_types={"BoxUsage:m5.large"},
        before=lambda p: p.price_eks_nodegroup(["m5.large"], 2),
        after=lambda p: p.price_eks_nodegroup(["m5.large"], 5),
    ),
    "ecs_service": Lifecycle(
        create=(
            "create_ecs_services",
            {
                "cluster_name": "prod",
                "desired_size": 2,
                "cpu": "512",
                "memory": "1024",
                "launch_type": "FARGATE",
            },
        ),
        change=("update_ecs_services", {"desired_size": 1}),
        remove="delete_ecs_services",
        product_code="AmazonECS",
        usage_types={"USE1-Fargate-vCPU-Hours:perCPU", "USE1-Fargate-GB-Hours"},
        before=lambda p: p.price_ecs_service("512", "1024", 2),
        after=lambda p: p.price_ecs_service("512", "1024", 1),
    ),
    "ecs_task": Lifecycle(
        create=(
            "run_ecs_tasks",
            {"cluster_name": "prod", "cpu": "512", "memory": "1024", "launch_type": "FARGATE"},
        ),
        remove="stop_ecs_tasks",
        product_code="AmazonECS",
        usage_types={"USE1-Fargate-vCPU-Hours:perCPU", "USE1-Fargate-GB-Hours"},
        before=lambda p: p.price_ecs_fargate("512", "1024"),
    ),
    "elasticache": Lifecycle(
        create=(
            "create_elasticache_clusters",
            {"engine": "redis", "node_type": "cache.m5.large", "num_cache_nodes": 2},
        ),
        change=(
            "modify_elasticache_clusters",
            {"node_type": "cache.r5.large", "num_cache_nodes": 3},
        ),
        remove="delete_elasticache_clusters",
        product_code="AmazonElastiCache",
        usage_types={"NodeUsage:cache.m5.large", "NodeUsage:cache.r5.large"},
        before=lambda p: p.price_elasticache("cache.m5.large", "redis", 2),
        after=lambda p: p.price_elasticache("cache.r5.large", "redis", 3),
    ),
    "cloudwatch_logs": Lifecycle(
        create=(
            "create_log_groups",
            {
                "log_group_name": "/app/api",
                "stored_bytes": 100 * GIB,
                "ingested_bytes_per_month": 50 * GIB,
            },
        ),
        remove="delete_log_groups",
        product_code="AmazonCloudWatch",
        usage_types={"TimedStorage-ByteHrs", "DataProcessing-Bytes"},
        before=lambda p: p.price_cloudwatchlogs(100, 50),
    ),
    "cloudwatch_metrics": Lifecycle(
        create=(
            "create_cloudwatch_metrics",
            {"metric_namespace": "Shop/Api", "metric_count": 300, "monthly_requests": 2_000_000},
        ),
        change=(
            "update_cloudwatch_metrics",
            {"metric_count": 900, "monthly_metrics_requested": 5_000_000},
        ),
        remove="delete_cloudwatch_metrics",
        product_code="AmazonCloudWatch",
        usage_types={"CW:MetricMonitorUsage", "CW:Requests", "CW:GMD-Metrics"},
        before=lambda p: p.price_cloudwatch_metrics(300, 2_000_000),
        after=lambda p: p.price_cloudwatch_metrics(900, 2_000_000, 5_000_000),
        recorded={"metric_namespace": "Shop/Api", "metric_count": 300, "region": "us-east-1"},
    ),
    "cloudwatch_alarm": Lifecycle(
        create=("create_cloudwatch_alarms", {"alarm_name": "errors", "metric_count": 2}),
        change=("update_cloudwatch_alarms", {"alarm_type": "high_resolution", "metric_count": 5}),
        remove="delete_cloudwatch_alarms",
        product_code="AmazonCloudWatch",
        usage_types={"CW:AlarmMonitorUsage", "CW:HighResAlarmMonitorUsage"},
        before=lambda p: p.price_cloudwatch_alarm("standard", 2),
        after=lambda p: p.price_cloudwatch_alarm("high_resolution", 5),
        recorded={"alarm_name": "errors", "alarm_type": "standard", "metric_count": 2},
    ),
    "cloudwatch_dashboard": Lifecycle(
        create=("create_cloudwatch_dashboards", {"dashboard_name": "ops", "metric_count": 51}),
        remove="delete_cloudwatch_dashboards",
        product_code="AmazonCloudWatch",
        usage_types={"DashboardsUsageHour"},
        before=lambda p: p.price_cloudwatch_dashboard(51),
        recorded={"dashboard_name": "ops", "metric_count": 51},
    ),
    "api_gateway": Lifecycle(
        create=("create_api_gateways", {"api_type": "HTTP", "monthly_requests": 7_300_000}),
        change=("update_api_gateways", {"monthly_requests": 73_000_000}),
        remove="delete_api_gateways",
        product_code="AmazonApiGateway",
        usage_types={"USE1-ApiGatewayHttpRequest"},
        before=lambda p: p.price_apigateway("HTTP", 7_300_000),
        after=lambda p: p.price_apigateway("HTTP", 73_000_000),
    ),
    "cloudfront": Lifecycle(
        create=("create_cloudfront_distributions", {"data_transfer_gb": 500.0}),
        remove="disable_cloudfront_distributions",
        product_code="AmazonCloudFront",
        usage_types={"US-Requests-Tier2-HTTPS", "US-DataTransfer-Out-Bytes"},
        before=lambda p: p.price_cloudfront(1_000_000, 500.0),
    ),
    "kms": Lifecycle(
        create=("create_kms_keys", {"key_spec": "RSA_2048"}),
        remove="delete_kms_keys",
        product_code="awskms",
        usage_types={"us-east-1-KMS-Keys", "us-east-1-KMS-Requests-Asymmetric"},
        before=lambda p: p.price_kms("RSA_2048", 10_000),
    ),
    "bedrock": Lifecycle(
        create=(
            "create_bedrock_endpoints",
            {
                "endpoint_name": "rag",
                "hourly_input_tokens": 1_000_000,
                "hourly_output_tokens": 100_000,
            },
        ),
        change=("update_bedrock_endpoints", {"hourly_input_tokens": 3_000_000}),
        remove="delete_bedrock_endpoints",
        product_code="AmazonBedrock",
        usage_types={"USE1-Nova2.0Lite-input-tokens", "USE1-Nova2.0Lite-output-tokens"},
        before=lambda p: p.price_bedrock("Amazon", "Nova 2.0 Lite", "standard", 1_000_000, 100_000),
        after=lambda p: p.price_bedrock("Amazon", "Nova 2.0 Lite", "standard", 3_000_000, 100_000),
    ),
    "sagemaker_endpoint": Lifecycle(
        create=("create_sagemaker_endpoints", {"instance_type": "ml.m5.xlarge"}),
        change=(
            "update_sagemaker_endpoints",
            {"instance_type": "ml.g5.xlarge", "instance_count": 3},
        ),
        remove="delete_sagemaker_endpoints",
        product_code="AmazonSageMaker",
        usage_types={"USE1-Host:ml.m5.xlarge", "USE1-Host:ml.g5.xlarge"},
        before=lambda p: p.price_sagemaker("ml.m5.xlarge", "inference"),
        after=lambda p: p.price_sagemaker("ml.g5.xlarge", "inference", 3),
    ),
    "sagemaker_notebook": Lifecycle(
        create=("create_sagemaker_notebooks", {"instance_type": "ml.t3.medium"}),
        remove="stop_sagemaker_notebooks",
        product_code="AmazonSageMaker",
        usage_types={"USE1-Notebk:ml.t3.medium"},
        before=lambda p: p.price_sagemaker("ml.t3.medium", "notebook"),
    ),
    "sagemaker_training_job": Lifecycle(
        create=(
            "create_sagemaker_jobs",
            {"instance_type": "ml.m5.xlarge", "instance_count": 2, "duration_hours": 24},
        ),
        remove="stop_sagemaker_jobs",
        product_code="AmazonSageMaker",
        usage_types={"USE1-Train:ml.m5.xlarge"},
        before=lambda p: p.price_sagemaker("ml.m5.xlarge", "training", 2),
    ),
    "athena_workgroup": Lifecycle(
        create=("create_athena_workgroups", {"monthly_tb_scanned": 73}),
        change=("update_athena_workgroups", {"monthly_tb_scanned": 730}),
        remove="delete_athena_workgroups",
        product_code="AmazonAthena",
        usage_types={"USE1-DataScannedInTB"},
        before=lambda p: p.price_athena_workgroup(73),
        after=lambda p: p.price_athena_workgroup(730),
    ),
    "athena_capacity_reservation": Lifecycle(
        create=("create_athena_capacity_reservations", {"dpus": 8}),
        change=("update_athena_capacity_reservations", {"dpus": 24}),
        remove="delete_athena_capacity_reservations",
        product_code="AmazonAthena",
        usage_types={"USE1-ReservedCapacityInDPUHours"},
        before=lambda p: p.price_athena_capacity_reservation(8),
        after=lambda p: p.price_athena_capacity_reservation(24),
    ),
    # Hourly runs that fill the hour, so every hour bills. test_glue.py covers the schedule.
    "glue_job": Lifecycle(
        create=("create_glue_jobs", {"run_every_hours": 1, "dpus": 4}),
        change=("update_glue_jobs", {"dpus": 20}),
        remove="delete_glue_jobs",
        product_code="AWSGlue",
        usage_types={"USE1-ETL-DPU-Hour"},
        before=lambda p: p.price_glue_job("STANDARD", 4 * 60),
        after=lambda p: p.price_glue_job("STANDARD", 20 * 60),
    ),
    "glue_crawler": Lifecycle(
        create=("create_glue_crawlers", {"run_every_hours": 1}),
        change=("update_glue_crawlers", {"run_minutes": 30}),
        remove="delete_glue_crawlers",
        product_code="AWSGlue",
        usage_types={"USE1-Crawler-DPU-Hour"},
        before=lambda p: p.price_glue_crawler(2 * 10),
        after=lambda p: p.price_glue_crawler(2 * 30),
    ),
    "glue_catalog": Lifecycle(
        create=("create_glue_catalogs", {"stored_objects": 500_000, "monthly_requests": 73}),
        change=("update_glue_catalogs", {"stored_objects": 900_000, "monthly_requests": 7300}),
        remove="delete_glue_catalogs",
        product_code="AWSGlue",
        usage_types={"USE1-Catalog-Storage", "USE1-Catalog-Request"},
        before=lambda p: p.price_glue_catalog(500_000, 73),
        after=lambda p: p.price_glue_catalog(900_000, 7300),
    ),
    "public_ipv4": Lifecycle(
        create=("create_public_ipv4_addresses", {"address_status": "idle"}),
        remove="delete_public_ipv4_addresses",
        product_code="AmazonVPC",
        usage_types={"USE1-PublicIPv4:IdleAddress"},
        before=lambda p: p.price_public_ipv4("idle"),
        recorded={"address_status": "idle"},
    ),
    "vpc_endpoint": Lifecycle(
        create=("create_vpc_endpoints", {"availability_zone_count": 3, "gb_per_hour": 20}),
        change=("update_vpc_endpoints", {"availability_zone_count": 2, "gb_per_hour": 50}),
        remove="delete_vpc_endpoints",
        product_code="AmazonVPC",
        usage_types={"USE1-VpcEndpoint-Hours", "USE1-VpcEndpoint-Bytes"},
        before=lambda p: p.price_vpc_endpoint(3, 20),
        after=lambda p: p.price_vpc_endpoint(2, 50),
        recorded={"availability_zone_count": 3, "gb_per_hour": 20},
    ),
}


@pytest.mark.parametrize("name", LIFECYCLES)
def test_bill_and_ground_truth_follow_the_lifecycle(name: str, tmp_path: Path) -> None:
    """Created in hour 0, changed at hour 2, removed at hour 4 of a 6-hour run."""
    case = LIFECYCLES[name]
    create_action, create_fields = case.create
    events: list[dict[str, Any]] = [
        {"hour": 0, "action": create_action, "tags": {"app": "x"}, **create_fields}
    ]
    if case.change is not None:
        action, fields = case.change
        events.append({"hour": 2, "action": action, "selector": "tag:app=x", **fields})
    events.append({"hour": 4, "action": case.remove, "selector": "tag:app=x"})

    run = run_events(tmp_path, events, hours=6)

    loader = run.director.pricing_loader
    before = sum_line_items(case.before(loader))
    after = before if case.after is None else sum_line_items(case.after(loader))
    assert before > 0
    # The creation hour is still provisioning when its hour is billed.
    expected = {1: before, 2: after, 3: after}
    assert run.cost_by_hour() == pytest.approx(expected)
    assert run.focus_cost_by_hour() == pytest.approx(expected)
    checkpoints = run.checkpoints()
    assert {hour: checkpoints[hour] for hour in expected} == pytest.approx(expected)
    assert checkpoints[5] == 0

    deltas = [before, -after] if case.after is None else [before, after - before, -after]
    assert run.cost_deltas() == pytest.approx(deltas)

    assert {row["line_item_product_code"] for row in run.cur_rows} == {case.product_code}
    assert {row["line_item_usage_type"] for row in run.cur_rows} == case.usage_types
    created = next(r for r in run.ground_truth if r["event_type"] == "state_change")
    assert {key: created[key] for key in case.recorded} == case.recorded
