"""Scenario configuration loading and validation for CURGen.

This module provides Pydantic models for validating scenario YAML files
and a function to load them with clear validation error messages.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    ValidationError,
    field_validator,
    model_validator,
)

from curgen.adjustments import CreditConfig, RefundConfig, TaxConfig, resolve_adjustments
from curgen.commitments.models import (
    RI_SERVICES,
    CommitmentTerm,
    PaymentOption,
    RIOfferingClass,
    RIScope,
    SavingsPlanOfferingType,
    aurora_reservation_error,
    default_payment_option,
    reserved_capacity_error,
)
from curgen.commitments.normalization import parse_instance_family_and_size
from curgen.cost_categories import CostCategoryConfig, resolve_cost_categories
from curgen.data import data_root
from curgen.demand import (
    DEMAND_VARIABLE_SERVICES,
    CadencePolicy,
    DemandOverride,
    DemandPolicy,
    SeasonalityPolicy,
    parse_cadence_hours,
)
from curgen.discounts import DISCOUNTABLE_SERVICES, DiscountConfig
from curgen.marketplace import MarketplaceSubscriptionConfig
from curgen.models import (
    ATHENA_MIN_RESERVED_DPUS,
    ATHENA_RESERVED_DPU_STEP,
    AURORA_ENGINES,
    AURORA_IO_OPTIMIZED,
    AURORA_MAX_READERS,
    AURORA_SERVERLESS_CLASS,
    AURORA_STANDARD,
    GLUE_MIN_CRAWLER_MINUTES,
    GLUE_MIN_JOB_DPUS,
    CloudWatchAlarmType,
    PublicIPv4Status,
    SageMakerJobType,
)
from curgen.parquet_writer import ParquetCompression
from curgen.s3_storage import LIFECYCLE_TRANSITIONS, access_error, access_tiers_error
from curgen.schemas import LATEST_FOCUS_VERSION, SUPPORTED_FOCUS_VERSIONS
from curgen.selector import validate_selector_string
from curgen.spot import SpotConfig
from curgen.support import SupportConfig, resolve_support
from curgen.tagging import TaggingPolicyConfig, resolve_tagging_policy
from curgen.timestamps import as_utc
from curgen.usage_types import REGION_PREFIX

logger = logging.getLogger(__name__)

#: The three principal ARNs AWS documents for ``line_item_iam_principal``.
IAM_PRINCIPAL_PATTERN = (
    r"^arn:aws(-cn|-us-gov)?:"
    r"(iam::\d{12}:(user|role)/\S+|sts::\d{12}:assumed-role/[^/\s]+/\S+)$"
)

#: The names Athena accepts for a workgroup or a capacity reservation.
ATHENA_NAME_PATTERN = r"^[a-zA-Z0-9._-]{1,128}$"

#: ``load_scenario`` suppresses the per-event unknown-field warning while it
#: validates, because the director reports ignored fields once per distinct
#: action/field (and in ``manifest.json``). Constructing a ``ScriptedEvent``
#: directly still warns, so a library caller sees the mistake immediately.
_suppress_unknown_field_warnings = False

#: Valid values for a baseline resource's ``state`` annotation.
BASELINE_RESOURCE_STATES: frozenset[str] = frozenset(
    {"running", "active", "available", "in-use", "stopped"}
)
#: Harmless readability annotations accepted on any baseline service.
BASELINE_STATE_ANNOTATIONS: frozenset[str] = frozenset({"running", "active", "available", "in-use"})

# Every scripted-event action the simulation engine accepts. The single source of
# truth for the action vocabulary: `ScriptedEvent.validate_action` gates on this,
# `director.core.FluxDirector._execute_scripted_event` dispatches it, and
# `scripts/gen_docs.py` generates `docs/reference/actions.md` from it. Comments
# below group actions by service and are preserved in the generated reference.
VALID_ACTIONS: frozenset[str] = frozenset(
    {
        "launch_instances",
        "terminate_instances",
        "interrupt_spot_instances",
        "stop_instances",
        "start_instances",
        "modify_tags",
        "modify_instance_type",
        # EC2 On-Demand Capacity Reservation actions
        "create_capacity_reservations",
        "modify_capacity_reservations",
        "cancel_capacity_reservations",
        # EBS actions
        "create_volumes",
        "delete_volumes",
        "attach_volumes",
        "detach_volumes",
        "modify_volumes",
        # EBS snapshot actions
        "create_snapshots",
        "archive_snapshots",
        "restore_snapshots",
        "delete_snapshots",
        # ELB actions
        "create_load_balancers",
        "delete_load_balancers",
        "update_load_balancers",
        # Lambda actions
        "create_functions",
        "delete_functions",
        "invoke_functions",
        # DynamoDB actions
        "create_tables",
        "delete_tables",
        "update_table_capacity",
        # RDS actions
        "create_rds_instances",
        "delete_rds_instances",
        "stop_rds_instances",
        "start_rds_instances",
        "update_rds_extended_support",
        # Aurora actions
        "create_aurora_clusters",
        "delete_aurora_clusters",
        "stop_aurora_clusters",
        "start_aurora_clusters",
        "update_aurora_clusters",
        "add_aurora_readers",
        "remove_aurora_readers",
        "update_aurora_instances",
        # EKS actions
        "create_eks_clusters",
        "delete_eks_clusters",
        "update_eks_cluster_extended_support",
        "create_eks_nodegroups",
        "delete_eks_nodegroups",
        "scale_eks_nodegroups",
        # ECS actions
        "create_ecs_clusters",
        "delete_ecs_clusters",
        "create_ecs_services",
        "delete_ecs_services",
        "update_ecs_services",
        "run_ecs_tasks",
        "stop_ecs_tasks",
        # OpenSearch actions
        "create_opensearch_domains",
        "delete_opensearch_domains",
        "update_opensearch_domains",
        # ElastiCache actions
        "create_elasticache_clusters",
        "delete_elasticache_clusters",
        "modify_elasticache_clusters",
        # S3 actions
        "create_s3_buckets",
        "delete_s3_buckets",
        "update_s3_bucket_storage",
        "update_s3_bucket_access",
        "transition_s3_buckets",
        # SQS actions
        "create_sqs_queues",
        "delete_sqs_queues",
        "update_sqs_queues",
        # SNS actions
        "create_sns_topics",
        "delete_sns_topics",
        "update_sns_topics",
        # NAT Gateway actions
        "create_nat_gateways",
        "delete_nat_gateways",
        "update_nat_gateways",
        # Amazon VPC actions
        "create_public_ipv4_addresses",
        "delete_public_ipv4_addresses",
        "update_public_ipv4_addresses",
        "create_vpc_endpoints",
        "delete_vpc_endpoints",
        "update_vpc_endpoints",
        "create_transit_gateways",
        "delete_transit_gateways",
        "create_transit_gateway_attachments",
        "delete_transit_gateway_attachments",
        "update_transit_gateway_attachments",
        # CloudWatch Logs actions
        "create_log_groups",
        "delete_log_groups",
        "update_log_group_retention",
        # CloudWatch metric, alarm and dashboard actions
        "create_cloudwatch_metrics",
        "update_cloudwatch_metrics",
        "delete_cloudwatch_metrics",
        "create_cloudwatch_alarms",
        "update_cloudwatch_alarms",
        "delete_cloudwatch_alarms",
        "create_cloudwatch_dashboards",
        "update_cloudwatch_dashboards",
        "delete_cloudwatch_dashboards",
        # API Gateway actions
        "create_api_gateways",
        "delete_api_gateways",
        "update_api_gateways",
        # CloudFront actions
        "create_cloudfront_distributions",
        "delete_cloudfront_distributions",
        "disable_cloudfront_distributions",
        # Secrets Manager actions
        "create_secrets",
        "delete_secrets",
        "update_secrets",
        # KMS actions
        "create_kms_keys",
        "delete_kms_keys",
        "cancel_kms_key_deletions",
        # Redshift actions
        "create_redshift_clusters",
        "delete_redshift_clusters",
        "pause_redshift_clusters",
        "resume_redshift_clusters",
        # Amazon Bedrock actions
        "create_bedrock_endpoints",
        "delete_bedrock_endpoints",
        "update_bedrock_endpoints",
        # Amazon SageMaker actions
        "create_sagemaker_endpoints",
        "delete_sagemaker_endpoints",
        "update_sagemaker_endpoints",
        "create_sagemaker_notebooks",
        "delete_sagemaker_notebooks",
        "stop_sagemaker_notebooks",
        "start_sagemaker_notebooks",
        "update_sagemaker_notebooks",
        "create_sagemaker_jobs",
        "stop_sagemaker_jobs",
        # Amazon Athena actions
        "create_athena_workgroups",
        "delete_athena_workgroups",
        "update_athena_workgroups",
        "create_athena_capacity_reservations",
        "delete_athena_capacity_reservations",
        "update_athena_capacity_reservations",
        # AWS Glue actions
        "create_glue_jobs",
        "delete_glue_jobs",
        "update_glue_jobs",
        "create_glue_crawlers",
        "delete_glue_crawlers",
        "update_glue_crawlers",
        "create_glue_catalogs",
        "delete_glue_catalogs",
        "update_glue_catalogs",
        # Commitment actions
        "purchase_reserved_instance",
        "purchase_savings_plan",
        "exchange_reservation",
        "expire_commitment",
    }
)


# EC2 platform vocabulary shared by baseline resources, scripted launch events
# and Reserved Instance configs. AWS prices and reserves each platform
# separately, so a typo is rejected at scenario-load time instead of becoming a
# resource that no commitment can ever match.
EC2_OPERATING_SYSTEMS: frozenset[str] = frozenset({"Linux", "Windows", "RHEL", "SUSE"})
EC2_TENANCIES: frozenset[str] = frozenset({"Shared", "Dedicated", "Host"})
PurchaseOption = Literal["on_demand", "spot"]


def _validate_spot_launch(
    purchase_option: str, tenancy: str | None, action: str | None, context: str
) -> None:
    """Reject Spot on an action that launches no EC2 instance, or on a tenancy without Spot."""
    if purchase_option != "spot":
        return
    if action is not None and action != "launch_instances":
        raise ValueError(f"{context}: purchase_option: spot is only valid for launch_instances")
    if tenancy is not None and tenancy != "Shared":
        raise ValueError(
            f"{context}: Spot instances require Shared tenancy; {tenancy!r} is not supported "
            "for Spot"
        )


def _validate_ec2_operating_system(v: str | None) -> str | None:
    """Reject an EC2 operating system outside the AWS/RI vocabulary."""
    if v is not None and v not in EC2_OPERATING_SYSTEMS:
        raise ValueError(
            f"Invalid operating_system {v!r}. Must be one of: "
            f"{', '.join(sorted(EC2_OPERATING_SYSTEMS))}"
        )
    return v


def _validate_ec2_tenancy(v: str | None) -> str | None:
    """Reject an EC2 tenancy outside the AWS/RI vocabulary."""
    if v is not None and v not in EC2_TENANCIES:
        raise ValueError(
            f"Invalid tenancy {v!r}. Must be one of: {', '.join(sorted(EC2_TENANCIES))}"
        )
    return v


def _validate_snapshot_sizes(
    stored_size_gb: float | None,
    changed_percent: float | None,
    full_size_gb: float | None,
    context: str,
) -> None:
    """Reject EBS snapshot sizes that contradict each other."""
    if stored_size_gb is not None and changed_percent is not None:
        raise ValueError(f"{context}: set stored_size_gb or changed_percent, not both")
    if stored_size_gb is not None and full_size_gb is not None and stored_size_gb > full_size_gb:
        raise ValueError(
            f"{context}: stored_size_gb ({stored_size_gb}) cannot exceed "
            f"full_size_gb ({full_size_gb})"
        )


def _validate_capacity_reservation(
    instance_type: str | None, availability_zone: str | None, tenancy: str | None, context: str
) -> None:
    """Reject a capacity reservation that names no type or zone, or a tenancy not modelled."""
    missing = [
        name
        for name, value in (
            ("instance_type", instance_type),
            ("availability_zone", availability_zone),
        )
        if not value
    ]
    if missing:
        raise ValueError(
            f"{context} requires {' and '.join(repr(name) for name in missing)}: a capacity "
            "reservation holds one instance type in one Availability Zone"
        )
    if tenancy not in (None, "Shared"):
        raise ValueError(
            f"{context}: only Shared tenancy capacity reservations are modelled, got {tenancy!r}"
        )


def _validate_s3_access(
    context: str, storage_class: str | None, config: ScriptedEvent | BaselineResource
) -> None:
    """Reject impossible access tier shares, and settings ``storage_class`` does not have.

    An event on an existing bucket passes ``None`` for the class: the director checks it, and
    records a refusal.
    """
    problem = None if config.access_tiers is None else access_tiers_error(config.access_tiers)
    if problem is None and storage_class is not None:
        problem = access_error(
            storage_class,
            retrieval_gb=config.retrieval_gb,
            retrieval_speed=config.retrieval_speed,
            access_tiers=config.access_tiers,
        )
    if problem is not None:
        raise ValueError(f"{context}: {problem}")


#: Actions whose ``dpus`` sizes an Athena capacity reservation.
_ATHENA_DPU_ACTIONS: frozenset[str] = frozenset(
    {"create_athena_capacity_reservations", "update_athena_capacity_reservations"}
)


def _validate_athena_dpus(dpus: int, context: str) -> None:
    """Reject a capacity reservation size AWS does not sell."""
    if dpus < ATHENA_MIN_RESERVED_DPUS or dpus % ATHENA_RESERVED_DPU_STEP:
        raise ValueError(
            f"{context}: dpus must be at least {ATHENA_MIN_RESERVED_DPUS} and a multiple of "
            f"{ATHENA_RESERVED_DPU_STEP} for an Athena capacity reservation, got {dpus}"
        )


#: Glue actions that set a run, to the fewest DPUs and minutes AWS accepts or bills.
_GLUE_RUN_MINIMUMS: dict[str, tuple[int, int]] = {
    "create_glue_jobs": (GLUE_MIN_JOB_DPUS, 1),
    "update_glue_jobs": (GLUE_MIN_JOB_DPUS, 1),
    "create_glue_crawlers": (1, GLUE_MIN_CRAWLER_MINUTES),
    "update_glue_crawlers": (1, GLUE_MIN_CRAWLER_MINUTES),
}


def _validate_selector_field(v: str | None) -> str | None:
    """Shared field-validator body for every model that carries a `selector`.

    Raises ValueError (via `curgen.selector.validate_selector_string`) if the
    selector references an unrecognized selector key, with a did-you-mean
    suggestion. `selector.py` is the single source of truth for the valid
    key vocabulary -- this does not duplicate it.
    """
    if v is not None:
        validate_selector_string(v)
    return v


class ScriptedEvent(BaseModel):
    """A scripted event that occurs at a specific simulation hour.

    Scripted events enable deterministic cost change scenarios with known impacts.
    Supported actions: launch_instances, terminate_instances, stop_instances,
    start_instances, modify_tags.

    Attributes:
        hour: The simulation hour when this event should occur (0-indexed).
        action: The action to perform (e.g., 'launch_instances').
        count: Number of instances affected (optional, depends on action). For terminate/delete
            actions with a selector and no explicit count, defaults to all matching resources.
            When neither selector nor count is provided, defaults to 1.
        instance_type: EC2 instance type (optional, for launch actions).
        selector: Query string to select target instances (optional).
        tags: Tags to apply or modify (optional).
        availability_zone: Availability Zone for a zonal Reserved Instance, and the
            zone any resources this event creates are placed in (optional).
    """

    model_config = ConfigDict(extra="allow")

    # Set by anomaly compilation, never read from YAML or included in dumps.
    _anomaly_index: int | None = PrivateAttr(default=None)

    hour: int = Field(..., ge=0, description="Simulation hour when event occurs")
    action: str = Field(..., description="Action to perform")
    account_id: str | None = Field(
        default=None,
        description="Account to create resources in. Defaults to the first declared account.",
    )
    count: int | None = Field(
        default=None,
        ge=1,
        description="Number of resources affected. For terminate/delete with selector, "
        "defaults to all matching. A create action's explicit name is kept for count 1 "
        "and suffixed per resource for count > 1.",
    )
    instance_type: str | None = Field(default=None, description="EC2 instance type")
    new_instance_type: str | None = Field(
        default=None, description="New EC2 instance type for modify_instance_type"
    )
    selector: str | None = Field(default=None, description="Query to select target resources")
    tags: dict[str, str] | None = Field(default=None, description="Tags to apply or modify")
    # EBS-specific fields
    volume_type: str | None = Field(default=None, description="EBS volume type")
    size_gb: int | None = Field(default=None, ge=1, description="EBS volume size in GB")
    new_size_gb: int | None = Field(
        default=None, ge=1, description="New EBS volume size in GB for modify_volumes"
    )
    iops: int | None = Field(default=None, ge=100, description="Provisioned IOPS")
    throughput: int | None = Field(default=None, ge=125, description="Throughput in MB/s")
    # EBS snapshot fields
    stored_size_gb: float | None = Field(
        default=None,
        ge=0,
        description="GB an EBS snapshot stores. The first snapshot of a volume stores the "
        "whole volume by default",
    )
    changed_percent: float | None = Field(
        default=None,
        ge=0,
        le=100,
        description="Size of an EBS snapshot as the percentage of its volume that changed "
        "since the previous one. Ignored for the first snapshot of a volume, which is full",
    )
    full_size_gb: float | None = Field(
        default=None,
        ge=0,
        description="GB written to the volume, which an EBS snapshot stores once archived. "
        "Defaults to the full size of the previous snapshot, or the whole volume",
    )
    restore_days: int | None = Field(
        default=None,
        ge=1,
        le=180,
        description="Days a temporary restore of an archived EBS snapshot lasts. Without it, "
        "restore_snapshots restores permanently",
    )
    min_age_days: int | None = Field(
        default=None,
        ge=0,
        description="Act only on EBS snapshots at least this many days old",
    )
    # Lambda-specific fields
    runtime: str | None = Field(default=None, description="Lambda runtime (e.g., python3.12)")
    memory_mb: int | None = Field(default=None, ge=128, le=10240, description="Lambda memory in MB")
    timeout_seconds: int | None = Field(default=None, ge=1, le=900, description="Lambda timeout")
    handler: str | None = Field(default=None, description="Lambda handler")
    invocation_count: int | None = Field(
        default=None,
        ge=0,
        description="Lambda invocations per hour (alias for invocations_per_hour)",
    )
    invocations_per_hour: int | None = Field(
        default=None, ge=0, description="Lambda invocations per hour"
    )
    avg_duration_ms: int | None = Field(
        default=None, ge=1, description="Average Lambda invocation duration in milliseconds"
    )

    # EKS-specific fields
    cluster_name: str | None = Field(
        default=None,
        description="EKS/ECS cluster name. Batch create actions suffix it per resource "
        "when count > 1.",
    )
    kubernetes_version: str | None = Field(default=None, description="Kubernetes version")
    nodegroup_name: str | None = Field(default=None, description="EKS node group name")
    desired_size: int | None = Field(default=None, ge=0, description="Desired node/task count")
    min_size: int | None = Field(default=None, ge=0, description="Minimum node count")
    max_size: int | None = Field(default=None, ge=1, description="Maximum node count")
    ami_type: str | None = Field(default=None, description="AMI type for EKS nodes")
    disk_size: int | None = Field(default=None, ge=1, description="Node disk size in GB")
    # ECS-specific fields
    service_name: str | None = Field(
        default=None,
        description="ECS service name. Batch creates suffix it per service when count > 1.",
    )
    task_definition: str | None = Field(default=None, description="ECS task definition")
    launch_type: str | None = Field(default=None, description="ECS launch type (FARGATE, EC2)")
    cpu: str | None = Field(default=None, description="ECS task CPU units")
    memory: str | None = Field(default=None, description="ECS task memory in MB")
    # OpenSearch-specific fields
    domain_name: str | None = Field(
        default=None,
        description="OpenSearch domain name. Batch creates suffix it per domain when count > 1.",
    )
    engine_version: str | None = Field(default=None, description="OpenSearch engine version")
    instance_count: int | None = Field(
        default=None,
        ge=1,
        description="Number of OpenSearch data node instances, of instances an EC2 capacity "
        "reservation holds, or of instances a SageMaker endpoint or job runs on",
    )
    ebs_volume_size: int | None = Field(
        default=None, ge=10, description="EBS volume size in GB per node"
    )
    ebs_volume_type: str | None = Field(default=None, description="EBS volume type (gp3, gp2)")
    dedicated_master_enabled: bool | None = Field(
        default=None, description="Enable dedicated master nodes"
    )
    dedicated_master_type: str | None = Field(
        default=None, description="Dedicated master instance type"
    )
    dedicated_master_count: int | None = Field(
        default=None, ge=0, description="Number of dedicated masters"
    )
    # ElastiCache-specific fields
    engine: str | None = Field(default=None, description="ElastiCache engine (redis, memcached)")
    node_type: str | None = Field(
        default=None, description="ElastiCache node type (e.g., cache.t3.micro)"
    )
    num_cache_nodes: int | None = Field(default=None, ge=1, description="Number of cache nodes")
    instance_types: str | list[str] | None = Field(
        default=None, description="Instance types for EKS nodegroups"
    )
    # S3-specific fields
    bucket_name: str | None = Field(
        default=None,
        description="S3 bucket name. Batch creates suffix it per bucket when count > 1.",
    )
    storage_class: str | None = Field(default=None, description="S3 storage class")
    versioning_enabled: bool | None = Field(default=None, description="Enable S3 versioning")
    encryption_enabled: bool | None = Field(default=None, description="Enable S3 encryption")
    storage_gb: int | None = Field(default=None, ge=0, description="Storage size in GB")
    object_count: int | None = Field(
        default=None, ge=0, description="Number of objects in an S3 bucket"
    )
    retrieval_gb: float | None = Field(
        default=None, ge=0, description="GB read from a cold S3 storage class per month"
    )
    retrieval_speed: Literal["standard", "bulk"] | None = Field(
        default=None, description="S3 GLACIER retrieval speed (default standard)"
    )
    access_tiers: dict[str, float] | None = Field(
        default=None,
        description="Share of an S3 INTELLIGENT_TIERING bucket's data in each access tier "
        "(frequent, infrequent, archive_instant, archive, deep_archive), adding up to 1",
    )
    # SQS-specific fields
    queue_name: str | None = Field(
        default=None,
        description="SQS queue name. Batch creates suffix it before any .fifo suffix when "
        "count > 1.",
    )
    fifo_queue: bool | None = Field(default=None, description="FIFO queue flag")
    message_retention_seconds: int | None = Field(
        default=None, ge=60, le=1209600, description="Message retention"
    )
    visibility_timeout: int | None = Field(
        default=None, ge=0, le=43200, description="Visibility timeout"
    )
    # SNS-specific fields
    topic_name: str | None = Field(
        default=None,
        description="SNS topic name. Batch creates suffix it before any .fifo suffix when "
        "count > 1.",
    )
    fifo_topic: bool | None = Field(default=None, description="FIFO topic flag")
    monthly_notifications: int | None = Field(
        default=None, ge=0, description="Monthly notification estimate"
    )
    # NAT Gateway-specific fields
    subnet_id: str | None = Field(default=None, description="NAT Gateway subnet ID")
    allocation_id: str | None = Field(default=None, description="Elastic IP allocation ID")
    connectivity_type: str | None = Field(default=None, description="NAT Gateway connectivity type")
    # Amazon VPC-specific fields
    address_status: PublicIPv4Status | None = Field(
        default=None, description="Public IPv4 address status (in_use, idle)"
    )
    vpc_id: str | None = Field(
        default=None, description="VPC of an interface endpoint or Transit Gateway attachment"
    )
    endpoint_service: str | None = Field(
        default=None,
        description="Service an interface endpoint reaches: a short AWS name such as ecr.dkr, or "
        "a full one that starts with com.",
    )
    availability_zone_count: int | None = Field(
        default=None,
        ge=1,
        le=6,
        description="Availability Zones an interface endpoint is in, each billed hourly",
    )
    gb_per_hour: float | None = Field(
        default=None,
        ge=0,
        description="GB an interface endpoint processes, or an attached VPC sends into its "
        "Transit Gateway, each hour",
    )
    transit_gateway_name: str | None = Field(
        default=None,
        description="Transit Gateway name: the one to create, or the one to attach a VPC to. "
        "Batch creates suffix it per Transit Gateway when count > 1.",
    )
    # CloudWatch Logs-specific fields
    log_group_name: str | None = Field(
        default=None,
        description="CloudWatch log group name. Batch creates suffix it per group when count > 1.",
    )
    retention_days: int | None = Field(
        default=None,
        ge=1,
        description="Log retention in days (must be at least 1; omit for never expire)",
    )
    stored_bytes: int | None = Field(
        default=None, ge=0, description="CloudWatch Logs stored bytes for cost calculation"
    )
    ingested_bytes_per_month: int | None = Field(
        default=None, ge=0, description="CloudWatch Logs estimated monthly ingestion in bytes"
    )
    # CloudWatch metric, alarm and dashboard fields
    metric_namespace: str | None = Field(
        default=None,
        description="Namespace a group of custom metrics is published to. Batch creates suffix "
        "it per group when count > 1.",
    )
    metric_count: int | None = Field(
        default=None,
        ge=0,
        description="Custom metrics in a group (each unique set of dimensions counts), metrics a "
        "standard or high-resolution alarm evaluates, or metrics a dashboard shows",
    )
    monthly_metrics_requested: int | None = Field(
        default=None, ge=0, description="Metrics requested through GetMetricData per month"
    )
    alarm_name: str | None = Field(
        default=None,
        description="CloudWatch alarm name. Batch creates suffix it per alarm when count > 1.",
    )
    alarm_type: CloudWatchAlarmType | None = Field(
        default=None, description="CloudWatch alarm type (standard, high_resolution, composite)"
    )
    dashboard_name: str | None = Field(
        default=None,
        description="CloudWatch dashboard name. Batch creates suffix it per dashboard when "
        "count > 1.",
    )
    # API Gateway-specific fields
    api_name: str | None = Field(default=None, description="API Gateway name")
    api_type: str | None = Field(default=None, description="API type (REST, HTTP, WEBSOCKET)")
    endpoint_type: str | None = Field(
        default=None, description="Endpoint type (REGIONAL, EDGE, PRIVATE)"
    )
    monthly_requests: int | None = Field(default=None, ge=0, description="Monthly request estimate")
    # CloudFront-specific fields
    origin_domain: str | None = Field(default=None, description="CloudFront origin domain")
    price_class: str | None = Field(default=None, description="CloudFront price class")
    data_transfer_gb: float | None = Field(
        default=None,
        ge=0,
        description="Monthly data transfer in GB (S3 out to the internet, CloudFront or NAT)",
    )
    # Secrets Manager-specific fields
    secret_name: str | None = Field(default=None, description="Secret name")
    rotation_enabled: bool | None = Field(default=None, description="Enable secret rotation")
    monthly_api_calls: int | None = Field(
        default=None, ge=0, description="Monthly API calls estimate"
    )
    # KMS-specific fields
    key_spec: str | None = Field(default=None, description="KMS key spec")
    key_usage: str | None = Field(default=None, description="KMS key usage type")
    key_manager: Literal["CUSTOMER", "AWS"] | None = Field(
        default=None, description="KMS key manager: CUSTOMER (default) or AWS"
    )
    pending_window_days: int | None = Field(
        default=None, ge=7, le=30, description="KMS deletion window"
    )
    # Redshift-specific fields
    number_of_nodes: int | None = Field(default=None, ge=1, description="Redshift node count")
    # Fields the dispatcher reads via getattr(). Declared so they validate,
    # type-check, and do not trip the unknown-field warning below.
    # ELB
    lb_type: str | None = Field(
        default=None, description="Load balancer type (application, network, gateway)"
    )
    scheme: str | None = Field(default=None, description="LB scheme (internet-facing, internal)")
    lcu_hours: float | None = Field(
        default=None, ge=0, description="Load Balancer Capacity Units consumed per hour"
    )
    # DynamoDB
    billing_mode: str | None = Field(
        default=None, description="DynamoDB billing mode (PROVISIONED, PAY_PER_REQUEST)"
    )
    rcu: int | None = Field(default=None, ge=1, description="DynamoDB read capacity units")
    wcu: int | None = Field(default=None, ge=1, description="DynamoDB write capacity units")
    table_class: str | None = Field(default=None, description="DynamoDB table class")
    # RDS
    db_instance_class: str | None = Field(default=None, description="RDS instance class")
    allocated_storage: int | None = Field(
        default=None,
        ge=1,
        description="RDS allocated storage in GB. AWS minimums vary by engine, so this "
        "is a sanity bound only -- engine-specific validation is not modeled.",
    )
    storage_type: str | None = Field(default=None, description="RDS storage type")
    multi_az: bool | None = Field(default=None, description="RDS Multi-AZ deployment")
    extended_support: bool | None = Field(
        default=None,
        description=(
            "RDS/EKS extended-support billing flag: RDS Extended Support for a "
            "mysql/postgres major version past end of standard support, or the "
            "EKS cluster extended-support surcharge"
        ),
    )
    extended_support_tier: Literal["yr1_yr2", "yr3"] | None = Field(
        default=None,
        description="RDS Extended Support pricing year (yr1_yr2 for Year 1-2, yr3 for Year 3)",
    )
    # Aurora
    db_cluster_identifier: str | None = Field(
        default=None,
        description="Aurora cluster identifier. Batch creates suffix it when count > 1.",
    )
    reader_count: int | None = Field(
        default=None,
        ge=0,
        le=AURORA_MAX_READERS,
        description="Aurora readers to create, add or remove per cluster",
    )
    average_acu: float | None = Field(
        default=None,
        ge=0,
        le=256,
        description="Average Aurora capacity units of a Serverless v2 instance",
    )
    monthly_io_requests: int | None = Field(
        default=None, ge=0, description="Aurora cluster I/O requests per month"
    )
    backup_storage_gb: int | None = Field(
        default=None,
        ge=0,
        description="Aurora backup storage in GB beyond the free allocation",
    )
    # Amazon Bedrock-specific fields
    endpoint_name: str | None = Field(
        default=None,
        description="Bedrock or SageMaker endpoint name. Batch creates suffix it per endpoint "
        "when count > 1.",
    )
    provider: str | None = Field(default=None, description="Bedrock model provider")
    model_id: str | None = Field(default=None, description="Bedrock model ID")
    model: str | None = Field(default=None, description="Alias for model_id")
    tier: str | None = Field(default=None, description="Bedrock pricing tier")
    hourly_input_tokens: int | None = Field(
        default=None, ge=0, description="Bedrock hourly input tokens"
    )
    hourly_output_tokens: int | None = Field(
        default=None, ge=0, description="Bedrock hourly output tokens"
    )
    hourly_cache_read_tokens: int | None = Field(
        default=None, ge=0, description="Bedrock hourly cache read tokens"
    )
    hourly_cache_write_tokens: int | None = Field(
        default=None, ge=0, description="Bedrock hourly cache write tokens"
    )
    iam_principal: str | None = Field(
        default=None,
        pattern=IAM_PRINCIPAL_PATTERN,
        description=(
            "ARN of the IAM user, role or assumed-role session that calls the Bedrock endpoint"
        ),
    )
    # Amazon SageMaker-specific fields
    notebook_name: str | None = Field(
        default=None,
        description="SageMaker notebook instance name. Batch creates suffix it per notebook "
        "when count > 1.",
    )
    job_name: str | None = Field(
        default=None,
        min_length=1,
        max_length=255,
        description="SageMaker or Glue job name. Every SageMaker job gets a suffix, because AWS "
        "never lets its name be used twice. Batch creates suffix a Glue job's when count > 1.",
    )
    job_type: SageMakerJobType | None = Field(
        default=None, description="SageMaker job type: training (default), processing or transform"
    )
    # Amazon Athena-specific fields
    workgroup_name: str | None = Field(
        default=None,
        pattern=ATHENA_NAME_PATTERN,
        description="Athena workgroup name. Batch creates suffix it per workgroup when count > 1.",
    )
    monthly_tb_scanned: float | None = Field(
        default=None,
        ge=0,
        allow_inf_nan=False,
        description="Terabytes the workgroup's SQL queries scan in a 730-hour month",
    )
    reservation_name: str | None = Field(
        default=None,
        pattern=ATHENA_NAME_PATTERN,
        description="Athena capacity reservation name. Batch creates suffix it per reservation "
        "when count > 1.",
    )
    dpus: int | None = Field(
        default=None,
        ge=1,
        description="Data processing units (DPUs) an Athena capacity reservation holds, or a "
        "Glue job or crawler uses while it runs",
    )
    # AWS Glue-specific fields
    crawler_name: str | None = Field(
        default=None,
        min_length=1,
        max_length=255,
        description="Glue crawler name. Batch creates suffix it per crawler when count > 1.",
    )
    execution_class: Literal["STANDARD", "FLEX"] | None = Field(
        default=None, description="Glue job execution class: STANDARD (default) or FLEX"
    )
    start_hour_utc: int | None = Field(
        default=None, ge=0, le=23, description="UTC hour at which a Glue job or crawler first runs"
    )
    run_every_hours: Literal[1, 2, 3, 4, 6, 8, 12, 24] | None = Field(
        default=None, description="Hours from one Glue run's start to the next"
    )
    run_minutes: int | None = Field(
        default=None, ge=1, le=1440, description="Length of each Glue run in minutes"
    )
    stored_objects: int | None = Field(
        default=None, ge=0, description="Objects stored in the Glue Data Catalog"
    )
    # Commitment-specific fields
    service: str | None = Field(default=None, description="Covered AWS service for a commitment")
    region: str | None = Field(default=None, description="Region a commitment applies to")
    scope: RIScope | None = Field(default=None, description="Regional or zonal RI scope")
    availability_zone: str | None = Field(
        default=None,
        description="Availability Zone for zonal Reserved Instances, and the zone the "
        "resources this event creates are placed in. Must be a zone of the "
        "resource's region. Omit to spread created resources across the "
        "region's zones deterministically from the seed.",
    )
    operating_system: str | None = Field(default=None, description="EC2 operating system")
    tenancy: str | None = Field(default=None, description="EC2 tenancy")
    purchase_option: PurchaseOption = Field(
        default="on_demand",
        description="EC2 purchase option: on_demand (default) or spot",
    )
    deployment_option: str | None = Field(default=None, description="RDS Single-AZ or Multi-AZ")
    offering_class: RIOfferingClass | None = Field(
        default=None, description="RI standard or convertible"
    )
    term: CommitmentTerm | None = Field(default=None, description="Commitment term")
    payment_option: PaymentOption | None = Field(
        default=None, description="Commitment payment option"
    )
    duration_hours: int | None = Field(
        default=None,
        gt=0,
        description="Commitment length in hours; defaults to the term. For a SageMaker job, the "
        "hours it runs (required)",
    )
    hourly_commitment: Decimal | None = Field(
        default=None, gt=0, description="Hourly Savings Plan commitment in USD"
    )
    offering_type: SavingsPlanOfferingType | None = Field(
        default=None, description="Savings Plan offering type"
    )
    instance_type_family: str | None = Field(
        default=None, description="Instance family covered by an EC2 Instance Savings Plan"
    )
    sharing_enabled: bool | None = Field(default=None, description="Commitment sharing enabled")
    discount_rate: Decimal | None = Field(
        default=None, gt=0, lt=1, description="Rate override as a fraction off on-demand"
    )
    effective_rate: Decimal | None = Field(
        default=None, gt=0, description="Rate override as an absolute hourly rate"
    )
    commitment_id: str | None = Field(default=None, description="Commitment to expire")
    source_commitments: list[str] | None = Field(
        default=None,
        min_length=1,
        description="Names or IDs of the convertible reservations an exchange gives up",
    )
    name: str | None = Field(default=None, description="Commitment name")

    @model_validator(mode="after")
    def warn_on_unknown_fields(self) -> ScriptedEvent:
        """Warn about fields this model does not recognize.

        ScriptedEvent stays ``extra="allow"`` so that scenarios can carry
        annotations alongside real parameters, but an unrecognized key is far
        more often a typo. Those keys are silently ignored by the director, so
        a misspelled ``account_id`` or ``instance_type`` would otherwise change
        nothing and report nothing.
        """
        if not _suppress_unknown_field_warnings:
            for key in self.model_extra or {}:
                logger.warning(
                    "Scripted event at hour %d (action=%s) has unrecognized field %r. "
                    "It will be ignored. Check the spelling against the ScriptedEvent fields.",
                    self.hour,
                    self.action,
                    key,
                )
        return self

    @field_validator("selector")
    @classmethod
    def validate_selector(cls, v: str | None) -> str | None:
        """Validate that the selector only uses recognized selector keys."""
        return _validate_selector_field(v)

    @field_validator("operating_system")
    @classmethod
    def validate_operating_system(cls, v: str | None) -> str | None:
        """Validate an EC2 operating system when one is supplied."""
        return _validate_ec2_operating_system(v)

    @field_validator("tenancy")
    @classmethod
    def validate_tenancy(cls, v: str | None) -> str | None:
        """Validate an EC2 tenancy when one is supplied."""
        return _validate_ec2_tenancy(v)

    @field_validator("action")
    @classmethod
    def validate_action(cls, v: str) -> str:
        """Validate that the action is a supported action type."""
        return _validate_action(v)

    @model_validator(mode="after")
    def validate_spot_tenancy(self) -> ScriptedEvent:
        """Reject Spot usage paired with a non-Shared tenancy."""
        _validate_spot_launch(
            self.purchase_option,
            self.tenancy,
            self.action,
            f"scripted event at hour {self.hour} (action={self.action})",
        )
        return self

    @model_validator(mode="after")
    def validate_reserved_instance(self) -> ScriptedEvent:
        """Reject a reservation that AWS does not sell.

        A commitment event that leaves out what it needs is not an error here: the
        director skips it and reports an event warning.
        """
        if self.action == "purchase_reserved_instance" and self.instance_type is not None:
            service = self.service or "ec2"
            problem = aurora_reservation_error(service, self.engine) or reserved_capacity_error(
                service=service,
                instance_type=self.instance_type,
                count=self.count or 1,
                offering_class=self.offering_class or RIOfferingClass.STANDARD,
                payment_option=self.payment_option or default_payment_option(service),
                zonal=self.scope is RIScope.AVAILABILITY_ZONE,
            )
            if problem is not None:
                raise ValueError(problem)
        return self

    @model_validator(mode="after")
    def validate_capacity_reservation(self) -> ScriptedEvent:
        """Require what AWS needs to create an On-Demand Capacity Reservation."""
        if self.action == "create_capacity_reservations":
            _validate_capacity_reservation(
                self.instance_type, self.availability_zone, self.tenancy, self.action
            )
        return self

    @model_validator(mode="after")
    def validate_cloudwatch_alarm(self) -> ScriptedEvent:
        """Reject metric counts AWS could not bill an alarm for, and composite conversions."""
        if self.action not in ("create_cloudwatch_alarms", "update_cloudwatch_alarms"):
            return self
        if self.metric_count == 0:
            raise ValueError(f"{self.action}: metric_count must be at least 1")
        if self.alarm_type == "composite":
            if self.action == "update_cloudwatch_alarms":
                raise ValueError(
                    "update_cloudwatch_alarms: a metric alarm cannot become a composite alarm; "
                    "delete it and create a composite one"
                )
            if self.metric_count is not None:
                raise ValueError(
                    "create_cloudwatch_alarms: metric_count does not apply to a composite alarm, "
                    "which is billed once however many alarms it combines"
                )
        return self

    @model_validator(mode="after")
    def validate_snapshot_sizes(self) -> ScriptedEvent:
        """Reject EBS snapshot sizes that contradict each other."""
        _validate_snapshot_sizes(
            self.stored_size_gb, self.changed_percent, self.full_size_gb, self.action
        )
        return self

    @model_validator(mode="after")
    def validate_s3_access(self) -> ScriptedEvent:
        """Reject S3 retrieval or access tiers the bucket's storage class does not have."""
        _validate_s3_access(
            self.action,
            self.storage_class or "STANDARD" if self.action == "create_s3_buckets" else None,
            self,
        )
        if self.action == "transition_s3_buckets" and (
            self.storage_class not in LIFECYCLE_TRANSITIONS["STANDARD"]
        ):
            raise ValueError(
                "transition_s3_buckets requires storage_class, the class to move objects into: "
                f"one of {', '.join(sorted(LIFECYCLE_TRANSITIONS['STANDARD']))}"
            )
        return self

    @model_validator(mode="after")
    def validate_sagemaker_job(self) -> ScriptedEvent:
        """Require how long a SageMaker job runs, which is what its cost depends on."""
        if self.action == "create_sagemaker_jobs" and self.duration_hours is None:
            raise ValueError("create_sagemaker_jobs requires duration_hours")
        return self

    @model_validator(mode="after")
    def validate_dpus(self) -> ScriptedEvent:
        """Reject a DPU count AWS does not offer for the action."""
        if self.dpus is not None and self.action in _ATHENA_DPU_ACTIONS:
            _validate_athena_dpus(self.dpus, self.action)
        return self

    @model_validator(mode="after")
    def validate_glue_run(self) -> ScriptedEvent:
        """Reject a Glue run AWS would not start, or that outlasts its own schedule."""
        minimums = _GLUE_RUN_MINIMUMS.get(self.action)
        if minimums is None:
            return self
        min_dpus, min_minutes = minimums
        if self.dpus is not None and self.dpus < min_dpus:
            raise ValueError(f"{self.action}: dpus must be at least {min_dpus}, got {self.dpus}")
        if self.run_minutes is not None:
            if self.run_minutes < min_minutes:
                raise ValueError(
                    f"{self.action}: run_minutes must be at least {min_minutes}, the shortest "
                    f"run AWS bills, got {self.run_minutes}"
                )
            every = self.run_every_hours
            if every is None and self.action.startswith("create_"):
                every = 24
            if every is not None and self.run_minutes > every * 60:
                raise ValueError(
                    f"{self.action}: run_minutes {self.run_minutes} is longer than the "
                    f"{every}-hour gap between runs, so runs would overlap"
                )
        return self

    @model_validator(mode="after")
    def validate_aurora(self) -> ScriptedEvent:
        """Reject Aurora settings AWS does not have, and Aurora on the RDS actions."""
        if self.action == "create_rds_instances":
            _reject_aurora_engine(self.engine)
        if self.action not in _AURORA_ACTIONS:
            return self
        if self.action == "create_aurora_clusters" and self.engine is not None:
            _require_choice("engine", self.engine, AURORA_ENGINES, self.action)
        if self.storage_type is not None:
            _require_choice(
                "storage_type",
                self.storage_type,
                (AURORA_STANDARD, AURORA_IO_OPTIMIZED),
                self.action,
            )
        serverless = self.db_instance_class == AURORA_SERVERLESS_CLASS
        if serverless and self.average_acu is None:
            raise ValueError(f"{self.action}: {AURORA_SERVERLESS_CLASS} requires average_acu")
        if self.db_instance_class is not None and not serverless and self.average_acu is not None:
            raise ValueError(
                f"{self.action}: average_acu is only valid for {AURORA_SERVERLESS_CLASS}, "
                f"not {self.db_instance_class!r}"
            )
        return self


#: Actions whose fields :meth:`ScriptedEvent.validate_aurora` checks.
_AURORA_ACTIONS: frozenset[str] = frozenset(
    {"create_aurora_clusters", "update_aurora_clusters", "add_aurora_readers"}
)


def _require_choice(field: str, value: str, choices: Sequence[str], action: str) -> None:
    """Reject ``value`` when it is not one of ``choices``."""
    if value not in choices:
        raise ValueError(f"{action}: {field} must be one of {list(choices)}, got {value!r}")


def _reject_aurora_engine(engine: str | None) -> None:
    """Reject an Aurora engine on a plain RDS instance, which would bill the wrong meters."""
    if engine is not None and engine.strip().lower().startswith("aurora"):
        raise ValueError(
            f"engine {engine!r} is an Aurora engine, which runs in a cluster. "
            "Use the create_aurora_clusters action"
        )


def _validate_action(v: str) -> str:
    """Reject an action name that is not in ``VALID_ACTIONS``."""
    if v not in VALID_ACTIONS:
        raise ValueError(
            f"Invalid action '{v}'. Must be one of: {', '.join(sorted(VALID_ACTIONS))}"
        )
    return v


def _validate_account_id_format(v: str) -> str:
    """Validate that an AWS account ID is a 12-digit string."""
    if not v.isdigit() or len(v) != 12:
        raise ValueError(f"Account ID must be a 12-digit string, got: '{v}'")
    return v


class AccountConfig(BaseModel):
    """Configuration for a simulated AWS account.

    Attributes:
        id: AWS account ID (12-digit string).
        name: Human-readable account name.
        regions: List of AWS regions this account operates in.
        payer_account_id: AWS account ID of this account's payer/management
            account, for AWS Organizations consolidated billing.
    """

    model_config = ConfigDict(extra="forbid")

    id: str = Field(..., description="AWS account ID")
    name: str = Field(..., description="Account name")
    regions: list[str] = Field(..., min_length=1, description="List of AWS regions")
    payer_account_id: str | None = Field(
        default=None,
        description="AWS account ID of this account's payer/management account, "
        "for AWS Organizations consolidated billing. Omit when this account "
        "pays for itself (the default -- matches today's behavior).",
    )

    @field_validator("id")
    @classmethod
    def validate_account_id(cls, v: str) -> str:
        """Validate that account ID is a 12-digit string."""
        return _validate_account_id_format(v)

    @field_validator("payer_account_id")
    @classmethod
    def validate_payer_account_id(cls, v: str | None) -> str | None:
        """Validate that payer_account_id, if set, is a 12-digit string."""
        if v is None:
            return v
        return _validate_account_id_format(v)

    @field_validator("regions")
    @classmethod
    def validate_regions(cls, v: list[str]) -> list[str]:
        """Validate that regions are valid AWS region names."""
        valid_region_prefixes = {
            "af-",
            "ap-",
            "ca-",
            "eu-",
            "il-",
            "me-",
            "mx-",
            "sa-",
            "us-",
            "us-gov-",
        }
        for region in v:
            if not any(region.startswith(prefix) for prefix in valid_region_prefixes):
                raise ValueError(
                    f"Invalid region '{region}'. Must start with one of: "
                    f"{', '.join(sorted(valid_region_prefixes))}"
                )
        return v


class SimulationConfig(BaseModel):
    """Configuration for the simulation period and scope.

    Attributes:
        start_date: ISO 8601 datetime when simulation begins.
        duration_hours: Total duration of simulation in hours.
        accounts: List of AWS accounts to simulate.
    """

    model_config = ConfigDict(extra="forbid")

    start_date: datetime = Field(
        ..., description="Simulation start date (ISO 8601). UTC; an offset is converted to UTC."
    )
    duration_hours: int = Field(..., gt=0, le=8760, description="Duration in hours (max 1 year)")
    accounts: list[AccountConfig] = Field(
        ..., min_length=1, description="List of AWS accounts to simulate"
    )

    @field_validator("start_date")
    @classmethod
    def convert_start_to_utc(cls, v: datetime) -> datetime:
        """Convert an offset to UTC; a time with no zone is already UTC.

        The simulation clock runs on this value, so its calendar days, and the
        schedules counted from them, are UTC days.
        """
        return v if v.tzinfo is None else as_utc(v)

    @model_validator(mode="after")
    def validate_payer_account_hierarchy(self) -> SimulationConfig:
        """Validate payer_account_id references across the accounts list.

        AccountConfig's own field validators can't see sibling accounts, so
        cross-account checks (payer exists, no self-payer, no chained
        hierarchies) live here instead.
        """
        by_id = {account.id: account for account in self.accounts}
        for account in self.accounts:
            payer_id = account.payer_account_id
            if payer_id is None:
                continue
            if payer_id == account.id:
                raise ValueError(
                    f"Account '{account.id}' names itself as its own payer_account_id. "
                    "Omit payer_account_id instead of self-referencing."
                )
            payer = by_id.get(payer_id)
            if payer is None:
                raise ValueError(
                    f"Account '{account.id}' has payer_account_id '{payer_id}', which does "
                    "not match any account 'id' in this scenario's accounts list."
                )
            if payer.payer_account_id is not None:
                raise ValueError(
                    f"Account '{account.id}' has payer_account_id '{payer_id}', but that "
                    f"account itself has payer_account_id '{payer.payer_account_id}' set. "
                    "Chained payer hierarchies are not supported -- AWS Organizations "
                    "consolidated billing is a single-level payer/member relationship."
                )
        return self


def resolve_payer_account_ids(accounts: list[AccountConfig]) -> dict[str, str]:
    """Map every account's id to its effective payer account id.

    An account's effective payer is its own ``payer_account_id`` if set,
    otherwise the account's own id (self-payer -- today's implicit default
    behavior, preserved unchanged).
    """
    return {account.id: (account.payer_account_id or account.id) for account in accounts}


#: Readable account types emitted by :func:`resolve_accounts`. FOCUS leaves
#: ``BillingAccountType``/``SubAccountType`` as free display strings, so these
#: are display labels rather than an enum the simulator enforces elsewhere.
ACCOUNT_TYPE_STANDALONE = "Standalone"
ACCOUNT_TYPE_MANAGEMENT = "Management Account"
ACCOUNT_TYPE_MEMBER = "Member Account"


@dataclass(frozen=True)
class ResolvedAccount:
    """A scenario account with its effective payer and readable account type.

    Attributes:
        id: The account's own 12-digit AWS account ID.
        name: The account's display name (``AccountConfig.name``).
        payer_id: The effective payer account ID -- the account's
            ``payer_account_id`` when set, otherwise its own id.
        payer_name: Display name of the effective payer account.
        account_type: Readable role in the hierarchy: ``"Standalone"`` when the
            account neither has a payer nor is referenced as one,
            ``"Management Account"`` when another account names it as payer,
            and ``"Member Account"`` when it carries a ``payer_account_id``.
    """

    id: str
    name: str
    payer_id: str
    payer_name: str
    account_type: str


def resolve_accounts(accounts: list[AccountConfig]) -> dict[str, ResolvedAccount]:
    """Resolve every scenario account's identity and place in the payer hierarchy.

    Mirrors :func:`resolve_payer_account_ids` for the effective payer ID (the
    account's own id when it pays for itself) and adds the display names and
    account type that FOCUS ``BillingAccount*``/``SubAccount*`` columns need.

    The hierarchy is the single-level one enforced by
    :meth:`SimulationConfig.validate_payer_account_hierarchy`: an account that
    another account references as payer is a management account, an account
    with a ``payer_account_id`` is a member, and everything else is standalone.

    Args:
        accounts: The scenario's declared accounts.

    Returns:
        ``ResolvedAccount`` keyed by account ID, in the input order.
    """
    payer_ids = resolve_payer_account_ids(accounts)
    by_id = {account.id: account for account in accounts}
    referenced_as_payer = {
        account.payer_account_id for account in accounts if account.payer_account_id is not None
    }

    resolved: dict[str, ResolvedAccount] = {}
    for account in accounts:
        payer_id = payer_ids[account.id]
        if account.payer_account_id is not None:
            account_type = ACCOUNT_TYPE_MEMBER
        elif account.id in referenced_as_payer:
            account_type = ACCOUNT_TYPE_MANAGEMENT
        else:
            account_type = ACCOUNT_TYPE_STANDALONE
        # Scenarios are validated, so the payer is always a declared account.
        # Fall back to the account itself so a hand-built list still resolves.
        payer = by_id.get(payer_id, account)
        resolved[account.id] = ResolvedAccount(
            id=account.id,
            name=account.name,
            payer_id=payer_id,
            payer_name=payer.name,
            account_type=account_type,
        )
    return resolved


class GrowthCurve(BaseModel):
    """Configuration for resource growth patterns.

    Attributes:
        type: Growth curve type (linear, exponential, migration_spike, steady_state).
        baseline_resources: Starting number of resources.
        growth_rate: Growth rate for linear/exponential curves.
        spike_multiplier: Multiplier for migration_spike type.
        spike_start_date: When the spike begins (ISO 8601).
        spike_duration_days: How long the spike lasts.
        churn_rate: Daily resource turnover rate for steady_state.
    """

    model_config = ConfigDict(extra="forbid")

    type: str = Field(..., description="Growth curve type")
    baseline_resources: int | None = Field(default=None, ge=0, description="Starting resources")
    growth_rate: float | None = Field(default=None, description="Growth rate")
    spike_multiplier: float | None = Field(default=None, gt=0, description="Spike multiplier")
    spike_start_date: datetime | None = Field(default=None, description="Spike start date")

    @field_validator("spike_start_date")
    @classmethod
    def convert_spike_start_to_utc(cls, v: datetime | None) -> datetime | None:
        """Convert an offset to UTC; a time with no zone is already UTC."""
        return v if v is None or v.tzinfo is None else as_utc(v)

    spike_duration_days: int | None = Field(default=None, gt=0, description="Spike duration")
    churn_rate: float | None = Field(default=None, ge=0, le=1, description="Churn rate")

    @field_validator("type")
    @classmethod
    def validate_type(cls, v: str) -> str:
        """Validate that the growth curve type is supported."""
        valid_types = {"linear", "exponential", "migration_spike", "steady_state"}
        if v not in valid_types:
            raise ValueError(
                f"Invalid growth curve type '{v}'. Must be one of: {', '.join(sorted(valid_types))}"
            )
        return v


class TechMix(BaseModel):
    """Configuration for service distribution ratios.

    Service ratios should sum to 1.0.

    Attributes:
        ec2: Ratio of EC2 resources (0.0 to 1.0).
        s3: Ratio of S3 resources (0.0 to 1.0).
        rds: Ratio of RDS resources (0.0 to 1.0).
    """

    model_config = ConfigDict(extra="allow")

    ec2: float = Field(default=1.0, ge=0, le=1, description="EC2 ratio")
    s3: float = Field(default=0.0, ge=0, le=1, description="S3 ratio")
    rds: float = Field(default=0.0, ge=0, le=1, description="RDS ratio")


class RestatedBillConfig(BaseModel):
    """Configuration for opt-in restated-bill CUR 2.0 output.

    A restated bill writes dated restatement executions of each billing period
    in the AWS "create new" export layout, instead of one final data file per
    month under ``cur2/data/BILLING_PERIOD=YYYY-MM/``. Off by default, so a run
    that does not enable it writes exactly the files and bytes it did before.

    Attributes:
        enabled: Whether to write restated snapshots for each billing period.
            Off by default; ``--restated-bill`` / ``--no-restated-bill`` on
            ``curgen run`` overrides it.
        snapshot_interval_hours: Spacing between intra-period snapshots, in
            hours counted from ``max(period_start, sim_start)`` (1-744). The
            snapshot at that boundary itself is omitted, so no snapshot is
            emitted before the simulation starts. Each snapshot includes only
            usage rows visible by that time.
        late_arrival_lag_hours: Hours after a usage row's end before it appears
            in a snapshot, the default for every product code (0-8760).
        service_lag_hours: Per-product-code overrides of
            ``late_arrival_lag_hours``, keyed by ``line_item_product_code``.
            Every value must be between 0 and 8760 inclusive.
        post_close_days: Days after the billing period closes before the final,
            invoiced snapshot is written (0-14). Tail rows such as credits,
            refunds, tax and support fees appear from the close snapshot
            onward.
    """

    model_config = ConfigDict(extra="forbid")

    enabled: bool = Field(default=False)
    snapshot_interval_hours: int = Field(default=24, ge=1, le=744)
    late_arrival_lag_hours: int = Field(default=6, ge=0, le=8760)
    service_lag_hours: dict[str, int] = Field(default_factory=dict)
    post_close_days: int = Field(default=3, ge=0, le=14)

    @field_validator("service_lag_hours")
    @classmethod
    def validate_service_lag_hours(cls, v: dict[str, int]) -> dict[str, int]:
        """Reject ``service_lag_hours`` values outside the 0-8760 hour bound."""
        for product_code, lag in v.items():
            if not 0 <= lag <= 8760:
                raise ValueError(
                    "service_lag_hours values must be between 0 and 8760 (inclusive); "
                    f"got {lag} for {product_code!r}"
                )
        return v


class CUROutputConfig(BaseModel):
    """Configuration for CUR output.

    Attributes:
        compression: Codec for the CUR 2.0 Parquet files, whose name appears in
            the data-file name. zstd (level 7) is the benchmark-chosen default.
        aggregation_enabled: Whether to roll usage before the last
            ``hourly_window_days`` days up to daily rows. Off by default;
            ``--fidelity`` overrides it.
        hourly_window_days: Days of hourly detail to keep before the
            simulation end when aggregating (1-30).
        granularity: Time granularity of the CUR 2.0 rows: ``"hourly"`` (the
            default) writes one row per hour; ``"daily"`` rolls every hourly
            row up to its UTC day in every period, including commitment-covered
            usage and split cost allocation rows. ``"daily"`` wins over
            ``aggregation_enabled``: the whole run is rolled up and
            ``hourly_window_days`` has no effect. Rows that are not hourly --
            ``Fee``, ``SavingsPlanUpfrontFee``, ``RIFee``, credits, refunds,
            tax, support and monthly Marketplace fees -- pass through
            unchanged. ``--cur-granularity`` on ``curgen run`` overrides it.
        restated_bill: Opt-in restated-bill output settings (see
            :class:`RestatedBillConfig`). Off by default; it does not change
            the default one-file-per-month layout unless enabled.
    """

    model_config = ConfigDict(extra="forbid")

    compression: ParquetCompression = Field(default="zstd")
    aggregation_enabled: bool = Field(default=False)
    hourly_window_days: int = Field(default=7, ge=1, le=30)
    granularity: Literal["hourly", "daily"] = Field(
        default="hourly",
        description="Time granularity of CUR 2.0 rows: hourly, or daily for one row per UTC day",
    )
    restated_bill: RestatedBillConfig = Field(default_factory=RestatedBillConfig)


class FocusOutputConfig(BaseModel):
    """Configuration for the FOCUS data files.

    Attributes:
        compression: Codec for the FOCUS Parquet files, whose name appears in
            the data-file name. zstd (level 7) is the benchmark-chosen default.
            Independent of ``cur.compression``.
    """

    model_config = ConfigDict(extra="forbid")

    compression: ParquetCompression = Field(default="zstd")


def normalize_focus_versions(versions: Sequence[str]) -> list[str]:
    """Validate and canonicalise FOCUS spec versions.

    Duplicates are removed and the result is returned in canonical order
    (oldest first), so a caller can assign the result straight to
    :attr:`OutputConfig.focus_versions` without repeating the rules. Pydantic
    runs the same rules on construction; this helper exists for the CLI, whose
    attribute assignments bypass validation.

    Args:
        versions: Requested FOCUS spec versions.

    Returns:
        The requested versions, deduplicated and in canonical order.

    Raises:
        ValueError: If the list is empty or names an unsupported version.
    """
    requested = list(versions)
    supported = ", ".join(SUPPORTED_FOCUS_VERSIONS)
    if not requested:
        raise ValueError(
            f"output.focus_versions must name at least one FOCUS version; supported: {supported}"
        )
    unknown = [version for version in requested if version not in SUPPORTED_FOCUS_VERSIONS]
    if unknown:
        raise ValueError(
            f"Unknown FOCUS version(s) {', '.join(repr(version) for version in unknown)}; "
            f"supported: {supported}"
        )
    return [version for version in SUPPORTED_FOCUS_VERSIONS if version in requested]


class OutputConfig(BaseModel):
    """Configuration for all output formats.

    Attributes:
        cur: Configuration for CUR output.
        ground_truth_enabled: Whether to emit the ground-truth JSONL answer key.
            Defaults to True. Set False (or pass ``--no-ground-truth``) for a
            CUR-only run: this skips the GroundTruthObserver entirely, including
            the per-hour full re-pricing of every resource, measured at 9.60s
            vs 7.00s (~27% of runtime) on scenarios/scale/10k_resources.yaml.
            CUR output is unaffected -- it is rendered from the interval
            ledger, not from ground truth.
        focus: Configuration for the FOCUS data files. Has no effect unless
            ``focus_enabled`` is true.
        focus_enabled: Whether to also emit FOCUS Parquet under ``focus/``. Off
            by default; ``--focus`` / ``--no-focus`` override it. Rendered from
            the same interval ledger as CUR, so it never changes CUR output.
        focus_versions: FOCUS spec versions to write, deduplicated and in
            canonical order (oldest first). Defaults to
            ``["1.5"]`` (the latest supported version); name more than one to
            emit several files from a single run. Has no effect unless
            ``focus_enabled`` is true. ``--focus-version`` on ``curgen run``
            sets this list after loading the scenario.
        focus_granularity: Time granularity of the FOCUS rows, ``"hourly"``
            (the default) or ``"daily"``. ``"daily"`` rolls every one-hour
            charge period up to its UTC day, including commitment usage,
            unused-commitment and hourly recurring rows; one-off and longer
            rows pass through unchanged. Independent of
            ``cur.aggregation_enabled``/``--fidelity``: CUR output never changes.
            Has no effect unless ``focus_enabled`` is true.
            ``--focus-granularity`` on ``curgen run`` overrides it.
        split_cost_allocation: Whether CUR 2.0 and FOCUS output carry split cost
            allocation data for container hosts. Off by default. When on, an
            EKS node group's EC2 line items gain zero-cost ``AmazonEKS`` split
            rows (one per synthesized pod per vCPU and GB hour) and EC2
            instances tagged ``ecs-cluster`` gain zero-cost ``AmazonECS`` split
            rows for the tasks packed onto them, so the eleven
            ``split_line_item_*`` columns are populated and each host hour still
            bills exactly what it billed before. FOCUS instead replaces each host
            charge with its allocated charges and fills the ``Allocated*``
            columns; its totals do not change either. Without it every
            ``split_line_item_*`` column stays null and the run writes exactly
            the rows, values and Parquet bytes it wrote before the feature: the
            eleven columns are always present in the pinned schema, and only
            their scope metadata (``in_scope`` in ``schemas/cur2_columns.json``,
            and the schema reference generated from it) changed.
            ``--split-cost-allocation`` / ``--no-split-cost-allocation`` on
            ``curgen run`` overrides it.
    """

    model_config = ConfigDict(extra="forbid")

    cur: CUROutputConfig = Field(default_factory=CUROutputConfig)
    ground_truth_enabled: bool = True
    focus: FocusOutputConfig = Field(default_factory=FocusOutputConfig)
    focus_enabled: bool = False
    focus_versions: list[str] = Field(
        default_factory=lambda: [LATEST_FOCUS_VERSION],
        description="FOCUS spec versions to write when FOCUS output is enabled",
    )
    focus_granularity: Literal["hourly", "daily"] = Field(
        default="hourly",
        description="Time granularity of FOCUS rows when FOCUS output is enabled",
    )
    split_cost_allocation: bool = Field(
        default=False,
        description="Split EKS and ECS container host costs per pod and task in CUR 2.0 and FOCUS",
    )

    @field_validator("focus_versions")
    @classmethod
    def validate_focus_versions(cls, v: list[str]) -> list[str]:
        """Reject empty/unknown versions, deduplicate, and return canonical order."""
        return normalize_focus_versions(v)


class StochasticInstanceTypeWeight(BaseModel):
    """Weight for a stochastic instance type selection.

    Attributes:
        type: EC2 instance type string (e.g., 't3.micro').
        weight: Selection weight between 0 and 1.
    """

    model_config = ConfigDict(extra="forbid")

    type: str = Field(..., description="EC2 instance type")
    weight: float = Field(..., gt=0, le=1, description="Selection weight (0-1)")


class StochasticEC2LaunchConfig(BaseModel):
    """Configuration for stochastic EC2 instance launches.

    Attributes:
        rate_per_day: Tuple of (min, max) launches per day. A uniform random
            count is chosen from this range each day.
        instance_types: Weighted list of instance types to launch.
        region: Optional region override (defaults to scenario default).
        tags: Optional default tags for launched instances.
    """

    model_config = ConfigDict(extra="forbid")

    rate_per_day: tuple[int, int] = Field(..., description="[min, max] launches per day")
    instance_types: list[StochasticInstanceTypeWeight] = Field(
        ..., min_length=1, description="Weighted instance type selections"
    )
    region: str | None = Field(default=None, description="Region override")
    tags: dict[str, str] | None = Field(
        default=None, description="Default tags for launched instances"
    )

    @field_validator("rate_per_day")
    @classmethod
    def validate_rate_per_day(cls, v: tuple[int, int]) -> tuple[int, int]:
        """Validate rate_per_day: min <= max, both >= 0."""
        if v[0] < 0 or v[1] < 0:
            raise ValueError(f"rate_per_day values must be >= 0, got {v}")
        if v[0] > v[1]:
            raise ValueError(f"rate_per_day min ({v[0]}) must be <= max ({v[1]})")
        return v

    @model_validator(mode="after")
    def validate_weights_sum(self) -> StochasticEC2LaunchConfig:
        """Validate that instance type weights sum to approximately 1.0."""
        total = sum(w.weight for w in self.instance_types)
        if not (0.99 <= total <= 1.01):
            raise ValueError(f"Instance type weights must sum to ~1.0, got {total:.4f}")
        return self


class StochasticEC2LifecycleConfig(BaseModel):
    """Configuration for stochastic EC2 lifecycle events (terminate, stop, start).

    Attributes:
        rate_per_day: Tuple of (min, max) events per day.
        selector: Optional selector to filter eligible resources.
        min_lifetime_hours: Minimum instance age before it can be targeted.
    """

    model_config = ConfigDict(extra="forbid")

    rate_per_day: tuple[int, int] = Field(..., description="[min, max] events per day")
    selector: str | None = Field(default=None, description="Resource selector filter")
    min_lifetime_hours: int = Field(default=0, ge=0, description="Minimum instance age in hours")

    @field_validator("rate_per_day")
    @classmethod
    def validate_rate_per_day(cls, v: tuple[int, int]) -> tuple[int, int]:
        """Validate rate_per_day: min <= max, both >= 0."""
        if v[0] < 0 or v[1] < 0:
            raise ValueError(f"rate_per_day values must be >= 0, got {v}")
        if v[0] > v[1]:
            raise ValueError(f"rate_per_day min ({v[0]}) must be <= max ({v[1]})")
        return v

    @field_validator("selector")
    @classmethod
    def validate_selector(cls, v: str | None) -> str | None:
        """Validate that the selector only uses recognized selector keys."""
        return _validate_selector_field(v)


class StochasticEC2Config(BaseModel):
    """Configuration for stochastic EC2 events.

    Attributes:
        launch: Optional launch configuration.
        terminate: Optional terminate configuration.
        stop: Optional stop configuration.
        start: Optional start configuration.
    """

    model_config = ConfigDict(extra="forbid")

    launch: StochasticEC2LaunchConfig | None = Field(default=None, description="Launch config")
    terminate: StochasticEC2LifecycleConfig | None = Field(
        default=None, description="Terminate config"
    )
    stop: StochasticEC2LifecycleConfig | None = Field(default=None, description="Stop config")
    start: StochasticEC2LifecycleConfig | None = Field(default=None, description="Start config")


class StochasticLambdaCreateConfig(BaseModel):
    """Configuration for stochastic Lambda function creation.

    Attributes:
        rate_per_day: Tuple of (min, max) creations per day.
        runtimes: List of runtime environments to randomly choose from.
        memory_range: Tuple of (min, max) memory in MB.
        tags: Optional default tags for created functions.
    """

    model_config = ConfigDict(extra="forbid")

    rate_per_day: tuple[int, int] = Field(..., description="(min, max) creations per day")
    runtimes: list[str] = Field(default=["python3.12"], description="Runtimes to choose from")
    memory_range: tuple[int, int] = Field(
        default=(128, 1024), description="(min, max) memory in MB"
    )
    tags: dict[str, str] = Field(default_factory=dict)

    @field_validator("rate_per_day")
    @classmethod
    def validate_rate_per_day(cls, v: tuple[int, int]) -> tuple[int, int]:
        """Validate rate_per_day: min <= max, both >= 0."""
        if v[0] < 0 or v[1] < 0:
            raise ValueError(f"rate_per_day values must be >= 0, got {v}")
        if v[0] > v[1]:
            raise ValueError(f"rate_per_day min ({v[0]}) must be <= max ({v[1]})")
        return v

    @field_validator("memory_range")
    @classmethod
    def validate_memory_range(cls, v: tuple[int, int]) -> tuple[int, int]:
        """Validate memory_range: min <= max and within Lambda's 128-10240 MB bounds."""
        if v[0] < 128 or v[1] > 10240:
            raise ValueError(f"memory_range values must be between 128 and 10240 MB, got {v}")
        if v[0] > v[1]:
            raise ValueError(f"memory_range min ({v[0]}) must be <= max ({v[1]})")
        return v


class StochasticLambdaDeleteConfig(BaseModel):
    """Configuration for stochastic Lambda function deletion.

    Attributes:
        rate_per_day: Tuple of (min, max) deletions per day.
        selector: Optional resource selector string.
        min_lifetime_hours: Minimum function age before it can be targeted.
    """

    model_config = ConfigDict(extra="forbid")

    rate_per_day: tuple[int, int] = Field(..., description="(min, max) deletions per day")
    selector: str | None = Field(default=None, description="Optional resource selector")
    min_lifetime_hours: int = Field(default=0, ge=0, description="Minimum function age")

    @field_validator("rate_per_day")
    @classmethod
    def validate_rate_per_day(cls, v: tuple[int, int]) -> tuple[int, int]:
        """Validate rate_per_day: min <= max, both >= 0."""
        if v[0] < 0 or v[1] < 0:
            raise ValueError(f"rate_per_day values must be >= 0, got {v}")
        if v[0] > v[1]:
            raise ValueError(f"rate_per_day min ({v[0]}) must be <= max ({v[1]})")
        return v

    @field_validator("selector")
    @classmethod
    def validate_selector(cls, v: str | None) -> str | None:
        """Validate that the selector only uses recognized selector keys."""
        return _validate_selector_field(v)


class StochasticLambdaConfig(BaseModel):
    """Stochastic event configuration for Lambda.

    Attributes:
        create: Optional creation configuration.
        delete: Optional deletion configuration.
    """

    model_config = ConfigDict(extra="forbid")

    create: StochasticLambdaCreateConfig | None = None
    delete: StochasticLambdaDeleteConfig | None = None


class StochasticEBSCreateConfig(BaseModel):
    """Configuration for stochastic EBS volume creation.

    Attributes:
        rate_per_day: Tuple of (min, max) creations per day.
        volume_types: List of EBS volume types to randomly choose from.
        size_range: Tuple of (min, max) volume size in GB.
        tags: Optional default tags for created volumes.
    """

    model_config = ConfigDict(extra="forbid")

    rate_per_day: tuple[int, int] = Field(..., description="(min, max) creations per day")
    volume_types: list[str] = Field(default=["gp3"], description="Volume types to choose from")
    size_range: tuple[int, int] = Field(default=(50, 500), description="(min, max) size in GB")
    tags: dict[str, str] = Field(default_factory=dict)

    @field_validator("rate_per_day")
    @classmethod
    def validate_rate_per_day(cls, v: tuple[int, int]) -> tuple[int, int]:
        """Validate rate_per_day: min <= max, both >= 0."""
        if v[0] < 0 or v[1] < 0:
            raise ValueError(f"rate_per_day values must be >= 0, got {v}")
        if v[0] > v[1]:
            raise ValueError(f"rate_per_day min ({v[0]}) must be <= max ({v[1]})")
        return v

    @field_validator("size_range")
    @classmethod
    def validate_size_range(cls, v: tuple[int, int]) -> tuple[int, int]:
        """Validate size_range: min <= max and within EBS's 1-16384 GB bounds."""
        if v[0] < 1 or v[1] > 16384:
            raise ValueError(f"size_range values must be between 1 and 16384 GB, got {v}")
        if v[0] > v[1]:
            raise ValueError(f"size_range min ({v[0]}) must be <= max ({v[1]})")
        return v


class StochasticEBSDeleteConfig(BaseModel):
    """Configuration for stochastic EBS volume deletion.

    Attributes:
        rate_per_day: Tuple of (min, max) deletions per day.
        selector: Optional resource selector string.
        min_lifetime_hours: Minimum volume age before it can be targeted.
    """

    model_config = ConfigDict(extra="forbid")

    rate_per_day: tuple[int, int] = Field(..., description="(min, max) deletions per day")
    selector: str | None = Field(default=None, description="Optional resource selector")
    min_lifetime_hours: int = Field(default=0, ge=0, description="Minimum volume age")

    @field_validator("rate_per_day")
    @classmethod
    def validate_rate_per_day(cls, v: tuple[int, int]) -> tuple[int, int]:
        """Validate rate_per_day: min <= max, both >= 0."""
        if v[0] < 0 or v[1] < 0:
            raise ValueError(f"rate_per_day values must be >= 0, got {v}")
        if v[0] > v[1]:
            raise ValueError(f"rate_per_day min ({v[0]}) must be <= max ({v[1]})")
        return v

    @field_validator("selector")
    @classmethod
    def validate_selector(cls, v: str | None) -> str | None:
        """Validate that the selector only uses recognized selector keys."""
        return _validate_selector_field(v)


class StochasticEBSConfig(BaseModel):
    """Stochastic event configuration for EBS.

    Attributes:
        create: Optional creation configuration.
        delete: Optional deletion configuration.
    """

    model_config = ConfigDict(extra="forbid")

    create: StochasticEBSCreateConfig | None = None
    delete: StochasticEBSDeleteConfig | None = None


class StochasticDynamoDBCreateConfig(BaseModel):
    """Configuration for stochastic DynamoDB table creation.

    Attributes:
        rate_per_day: Tuple of (min, max) creations per day.
        billing_modes: List of billing modes to randomly choose from.
        rcu_range: Tuple of (min, max) read capacity units.
        wcu_range: Tuple of (min, max) write capacity units.
        tags: Optional default tags for created tables.
    """

    model_config = ConfigDict(extra="forbid")

    rate_per_day: tuple[int, int] = Field(..., description="(min, max) creations per day")
    billing_modes: list[str] = Field(default=["PROVISIONED"], description="Billing modes")
    rcu_range: tuple[int, int] = Field(default=(5, 100), description="(min, max) RCU")
    wcu_range: tuple[int, int] = Field(default=(5, 50), description="(min, max) WCU")
    tags: dict[str, str] = Field(default_factory=dict)

    @field_validator("rate_per_day")
    @classmethod
    def validate_rate_per_day(cls, v: tuple[int, int]) -> tuple[int, int]:
        """Validate rate_per_day: min <= max, both >= 0."""
        if v[0] < 0 or v[1] < 0:
            raise ValueError(f"rate_per_day values must be >= 0, got {v}")
        if v[0] > v[1]:
            raise ValueError(f"rate_per_day min ({v[0]}) must be <= max ({v[1]})")
        return v

    @field_validator("rcu_range")
    @classmethod
    def validate_rcu_range(cls, v: tuple[int, int]) -> tuple[int, int]:
        """Validate rcu_range: min <= max, both >= 1 (DynamoDB capacity minimum)."""
        if v[0] < 1 or v[1] < 1:
            raise ValueError(f"rcu_range values must be >= 1, got {v}")
        if v[0] > v[1]:
            raise ValueError(f"rcu_range min ({v[0]}) must be <= max ({v[1]})")
        return v

    @field_validator("wcu_range")
    @classmethod
    def validate_wcu_range(cls, v: tuple[int, int]) -> tuple[int, int]:
        """Validate wcu_range: min <= max, both >= 1 (DynamoDB capacity minimum)."""
        if v[0] < 1 or v[1] < 1:
            raise ValueError(f"wcu_range values must be >= 1, got {v}")
        if v[0] > v[1]:
            raise ValueError(f"wcu_range min ({v[0]}) must be <= max ({v[1]})")
        return v


class StochasticDynamoDBDeleteConfig(BaseModel):
    """Configuration for stochastic DynamoDB table deletion.

    Attributes:
        rate_per_day: Tuple of (min, max) deletions per day.
        selector: Optional resource selector string.
        min_lifetime_hours: Minimum table age before it can be targeted.
    """

    model_config = ConfigDict(extra="forbid")

    rate_per_day: tuple[int, int] = Field(..., description="(min, max) deletions per day")
    selector: str | None = Field(default=None, description="Optional resource selector")
    min_lifetime_hours: int = Field(default=0, ge=0, description="Minimum table age")

    @field_validator("rate_per_day")
    @classmethod
    def validate_rate_per_day(cls, v: tuple[int, int]) -> tuple[int, int]:
        """Validate rate_per_day: min <= max, both >= 0."""
        if v[0] < 0 or v[1] < 0:
            raise ValueError(f"rate_per_day values must be >= 0, got {v}")
        if v[0] > v[1]:
            raise ValueError(f"rate_per_day min ({v[0]}) must be <= max ({v[1]})")
        return v

    @field_validator("selector")
    @classmethod
    def validate_selector(cls, v: str | None) -> str | None:
        """Validate that the selector only uses recognized selector keys."""
        return _validate_selector_field(v)


class StochasticDynamoDBConfig(BaseModel):
    """Stochastic event configuration for DynamoDB.

    Attributes:
        create: Optional creation configuration.
        delete: Optional deletion configuration.
    """

    model_config = ConfigDict(extra="forbid")

    create: StochasticDynamoDBCreateConfig | None = None
    delete: StochasticDynamoDBDeleteConfig | None = None


class StochasticRDSCreateConfig(BaseModel):
    """Configuration for stochastic RDS instance creation.

    Attributes:
        rate_per_day: Tuple of (min, max) creations per day.
        db_instance_classes: List of RDS instance classes to randomly choose from.
        engines: List of database engines to randomly choose from.
        allocated_storage_range: Tuple of (min, max) storage in GB.
        tags: Optional default tags for created instances.
    """

    model_config = ConfigDict(extra="forbid")

    rate_per_day: tuple[int, int] = Field(..., description="(min, max) creations per day")
    db_instance_classes: list[str] = Field(
        default=["db.t3.micro"], description="RDS instance classes to choose from"
    )
    engines: list[str] = Field(default=["mysql"], description="Database engines to choose from")
    allocated_storage_range: tuple[int, int] = Field(
        default=(20, 100), description="(min, max) allocated storage in GB"
    )
    tags: dict[str, str] = Field(default_factory=dict)

    @field_validator("engines")
    @classmethod
    def validate_engines(cls, v: list[str]) -> list[str]:
        """Reject Aurora engines; churn creates plain RDS instances."""
        for engine in v:
            _reject_aurora_engine(engine)
        return v

    @field_validator("rate_per_day")
    @classmethod
    def validate_rate_per_day(cls, v: tuple[int, int]) -> tuple[int, int]:
        """Validate rate_per_day: min <= max, both >= 0."""
        if v[0] < 0 or v[1] < 0:
            raise ValueError(f"rate_per_day values must be >= 0, got {v}")
        if v[0] > v[1]:
            raise ValueError(f"rate_per_day min ({v[0]}) must be <= max ({v[1]})")
        return v

    @field_validator("allocated_storage_range")
    @classmethod
    def validate_allocated_storage_range(cls, v: tuple[int, int]) -> tuple[int, int]:
        """Validate allocated_storage_range: min <= max and both >= 20 GB."""
        if v[0] < 20 or v[1] < 20:
            raise ValueError(f"allocated_storage_range values must be >= 20 GB, got {v}")
        if v[0] > v[1]:
            raise ValueError(f"allocated_storage_range min ({v[0]}) must be <= max ({v[1]})")
        return v


class StochasticRDSDeleteConfig(BaseModel):
    """Configuration for stochastic RDS instance deletion.

    Attributes:
        rate_per_day: Tuple of (min, max) deletions per day.
        selector: Optional resource selector string.
        min_lifetime_hours: Minimum instance age before it can be targeted.
    """

    model_config = ConfigDict(extra="forbid")

    rate_per_day: tuple[int, int] = Field(..., description="(min, max) deletions per day")
    selector: str | None = Field(default=None, description="Optional resource selector")
    min_lifetime_hours: int = Field(default=0, ge=0, description="Minimum instance age")

    @field_validator("rate_per_day")
    @classmethod
    def validate_rate_per_day(cls, v: tuple[int, int]) -> tuple[int, int]:
        """Validate rate_per_day: min <= max, both >= 0."""
        if v[0] < 0 or v[1] < 0:
            raise ValueError(f"rate_per_day values must be >= 0, got {v}")
        if v[0] > v[1]:
            raise ValueError(f"rate_per_day min ({v[0]}) must be <= max ({v[1]})")
        return v

    @field_validator("selector")
    @classmethod
    def validate_selector(cls, v: str | None) -> str | None:
        """Validate that the selector only uses recognized selector keys."""
        return _validate_selector_field(v)


class StochasticRDSConfig(BaseModel):
    """Stochastic event configuration for RDS.

    Attributes:
        create: Optional creation configuration.
        delete: Optional deletion configuration.
    """

    model_config = ConfigDict(extra="forbid")

    create: StochasticRDSCreateConfig | None = None
    delete: StochasticRDSDeleteConfig | None = None


class StochasticEventsConfig(BaseModel):
    """Top-level configuration for stochastic events.

    Attributes:
        ec2: Optional EC2 stochastic event configuration.
        lambda_: Optional Lambda stochastic event configuration (YAML key: "lambda").
        ebs: Optional EBS stochastic event configuration.
        dynamodb: Optional DynamoDB stochastic event configuration.
        rds: Optional RDS stochastic event configuration.
    """

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    ec2: StochasticEC2Config | None = Field(default=None, description="EC2 stochastic config")
    lambda_: StochasticLambdaConfig | None = Field(
        default=None, alias="lambda", description="Lambda stochastic config"
    )
    ebs: StochasticEBSConfig | None = Field(default=None, description="EBS stochastic config")
    dynamodb: StochasticDynamoDBConfig | None = Field(
        default=None, description="DynamoDB stochastic config"
    )
    rds: StochasticRDSConfig | None = Field(default=None, description="RDS stochastic config")


class PatternAction(BaseModel):
    """An action to execute as part of a pattern.

    PatternActions are used within SchedulePattern and AnomalyDefinition
    to specify what should happen when a pattern triggers. They mirror
    ScriptedEvent fields but without the hour (which is calculated by
    the pattern compiler).

    Attributes:
        action: The action to perform (e.g., 'launch_instances').
        count: Number of resources affected (optional).
        selector: Query string to select target instances (optional).
        instance_type: EC2 instance type (optional).
        desired_size: Desired node/task count (optional).
        tags: Tags to apply or modify (optional).
    """

    model_config = ConfigDict(extra="allow")

    action: str = Field(..., description="Action to perform")
    count: int | None = Field(
        default=None,
        ge=1,
        description="Number of resources affected; batch creates suffix an explicit name "
        "per resource when count > 1.",
    )
    selector: str | None = None
    instance_type: str | None = None
    desired_size: int | None = None
    tags: dict[str, str] | None = None
    operating_system: str | None = None
    tenancy: str | None = None
    purchase_option: PurchaseOption = Field(
        default="on_demand",
        description="EC2 purchase option: on_demand (default) or spot",
    )
    # Allow any additional fields for service-specific params

    @field_validator("selector")
    @classmethod
    def validate_selector(cls, v: str | None) -> str | None:
        """Validate that the selector only uses recognized selector keys."""
        return _validate_selector_field(v)

    @field_validator("action")
    @classmethod
    def validate_action(cls, v: str) -> str:
        """Validate that the action is a supported action type."""
        return _validate_action(v)

    @field_validator("operating_system")
    @classmethod
    def validate_operating_system(cls, v: str | None) -> str | None:
        """Validate an EC2 operating system when one is supplied."""
        return _validate_ec2_operating_system(v)

    @field_validator("tenancy")
    @classmethod
    def validate_tenancy(cls, v: str | None) -> str | None:
        """Validate an EC2 tenancy when one is supplied."""
        return _validate_ec2_tenancy(v)

    @model_validator(mode="after")
    def validate_spot_tenancy(self) -> PatternAction:
        """Reject Spot usage paired with a non-Shared tenancy."""
        _validate_spot_launch(
            self.purchase_option,
            self.tenancy,
            self.action,
            f"pattern action (action={self.action})",
        )
        return self


#: Schedule day selectors mapped to Python weekday numbers (Monday=0).
_SCHEDULE_DAY_SETS: dict[str, frozenset[int]] = {
    "daily": frozenset(range(7)),
    "weekdays": frozenset(range(5)),
    "weekends": frozenset({5, 6}),
}
for _dow_index, _dow_name in enumerate(
    ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
):
    _SCHEDULE_DAY_SETS[_dow_name] = frozenset({_dow_index})
    _SCHEDULE_DAY_SETS[f"{_dow_name}s"] = frozenset({_dow_index})

_SCHEDULE_RE = re.compile(
    r"(?P<days>weekdays|weekends|daily|"
    r"(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)s?)"
    r"\s+(?P<start>[0-9]{2}:[0-9]{2})"
    r"(?:-(?P<end>[0-9]{2}:[0-9]{2}))?"
)

_SCHEDULE_FORMS = (
    "'daily|weekdays|weekends|<day>[s] HH:MM' or '... HH:MM-HH:MM' "
    "(for example 'weekdays 09:00-17:00', 'mondays 09:00'); "
    "hours 00-23, minutes 00-59, and 24:00 only as the end of a range. "
    "The whole string must match, with no trailing text; an end earlier than the "
    "start is overnight and closes on the next day."
)


@dataclass(frozen=True)
class ScheduleSpec:
    """A parsed schedule pattern.

    Attributes:
        weekdays: Python weekday numbers (Monday=0) on which a window starts or fires.
        start_hour: Start hour (00-23).
        start_minute: Start minute (00-59).
        end_hour: Range end hour (00-24), or None for a one-shot schedule.
        end_minute: Range end minute (00-59), or None for a one-shot schedule.
    """

    weekdays: frozenset[int]
    start_hour: int
    start_minute: int
    end_hour: int | None = None
    end_minute: int | None = None

    @property
    def is_overnight(self) -> bool:
        """Whether the range ends on the day after its start."""
        if self.end_hour is None or self.end_minute is None:
            return False
        start = self.start_hour * 60 + self.start_minute
        end = self.end_hour * 60 + self.end_minute
        return end < start


def _schedule_time(value: str, schedule: str, *, is_end: bool) -> tuple[int, int]:
    """Parse and range-check a zero-padded ``HH:MM`` time."""
    hour = int(value[:2])
    minute = int(value[3:])
    if hour == 24:
        if not is_end:
            raise ValueError(
                f"Invalid schedule '{schedule}': 24:00 is only allowed as the end of a range. "
                f"Expected {_SCHEDULE_FORMS}"
            )
        if minute != 0:
            raise ValueError(
                f"Invalid schedule '{schedule}': 24:{minute:02d} is out of range; "
                f"only 24:00 is allowed as the end of a range. Expected {_SCHEDULE_FORMS}"
            )
    elif hour > 23:
        raise ValueError(
            f"Invalid schedule '{schedule}': hour {hour:02d} in '{value}' is out of range "
            f"(hours 00-23, or 24:00 as the end of a range). Expected {_SCHEDULE_FORMS}"
        )
    if minute > 59:
        raise ValueError(
            f"Invalid schedule '{schedule}': minutes {minute:02d} in '{value}' are out of range "
            f"(00-59). Expected {_SCHEDULE_FORMS}"
        )
    return hour, minute


def parse_schedule(schedule: str) -> ScheduleSpec:
    """Parse a schedule string or raise ``ValueError`` naming what is wrong.

    Accepted forms are ``<days> HH:MM`` and ``<days> HH:MM-HH:MM`` where ``<days>`` is
    ``daily``, ``weekdays``, ``weekends`` or a singular/plural weekday name. The whole
    string must match after stripping whitespace. ``24:00`` is accepted only as a range end.
    """
    s = schedule.strip()
    match = _SCHEDULE_RE.fullmatch(s)
    if match is None:
        raise ValueError(
            f"Unrecognized schedule '{schedule}'. It must match the whole string with no "
            f"trailing text. Expected {_SCHEDULE_FORMS}"
        )

    start_hour, start_minute = _schedule_time(match.group("start"), schedule, is_end=False)
    end_value = match.group("end")
    end_hour: int | None = None
    end_minute: int | None = None
    if end_value is not None:
        end_hour, end_minute = _schedule_time(end_value, schedule, is_end=True)
        if (end_hour * 60 + end_minute) == (start_hour * 60 + start_minute):
            raise ValueError(
                f"Invalid schedule '{schedule}': start and end are the same time "
                f"'{match.group('start')}'. Start and end must differ. Expected {_SCHEDULE_FORMS}"
            )

    return ScheduleSpec(
        weekdays=_SCHEDULE_DAY_SETS[match.group("days")],
        start_hour=start_hour,
        start_minute=start_minute,
        end_hour=end_hour,
        end_minute=end_minute,
    )


class SchedulePattern(BaseModel):
    """A recurring pattern that expands into scripted events.

    Patterns define recurring operations on a schedule. During scenario
    loading, patterns are compiled into concrete ScriptedEvent instances
    and merged with the scripted_events list.

    Schedule formats:
      - "weekdays HH:MM-HH:MM"  (Mon-Fri between times)
      - "daily HH:MM-HH:MM"     (every day between times)
      - "weekends HH:MM-HH:MM"  (Sat-Sun between times)
      - "mondays HH:MM-HH:MM"   (each Monday between times; any singular/plural day name)
      - "weekdays HH:MM"         (one-shot each weekday at time)
      - "daily HH:MM"            (one-shot every day at time)
      - "mondays HH:MM"          (one-shot each Monday at time)

    An end earlier than the start closes on the next day. ``24:00`` is accepted only as a
    range end and means midnight at the end of that day.

    Attributes:
        name: Pattern name for documentation.
        schedule: Schedule expression string.
        actions_on_start: Actions when pattern activates.
        actions_on_end: Actions when pattern deactivates.
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., description="Pattern name for documentation")
    schedule: str = Field(..., description="Schedule expression")
    actions_on_start: list[PatternAction] = Field(
        default_factory=list, description="Actions when pattern activates"
    )
    actions_on_end: list[PatternAction] = Field(
        default_factory=list, description="Actions when pattern deactivates"
    )

    @field_validator("schedule")
    @classmethod
    def validate_schedule(cls, v: str) -> str:
        """Reject a schedule that does not parse; it would otherwise compile to nothing."""
        parse_schedule(v)
        return v


class ExpectedDetection(BaseModel):
    """Expected detection metadata for agent evaluation.

    This metadata describes what an automated agent should detect
    when analyzing cost data that includes the associated anomaly.

    Attributes:
        cost_delta_per_hour: Expected hourly cost change in USD.
        explanation: Expected explanation of the anomaly.
        affected_service: Primary affected AWS service.
        affected_team: Primary affected team.
    """

    model_config = ConfigDict(extra="forbid")

    cost_delta_per_hour: float = Field(..., description="Expected hourly cost change")
    explanation: str = Field(..., description="Expected explanation")
    affected_service: str | None = Field(default=None, description="Primary affected service")
    affected_team: str | None = Field(default=None, description="Primary affected team")


class AnomalyDefinition(BaseModel):
    """A labeled cost anomaly for agent evaluation.

    Anomalies are compiled into scripted events, and their metadata
    is written to ground_truth/anomalies.json for evaluation.

    Attributes:
        name: Anomaly name.
        day: Day of simulation (0-indexed).
        hour: Hour of day (0-23).
        description: Human-readable description.
        severity: Severity level (low, medium, high, or critical).
        events: Events that constitute the anomaly.
        expected_detection: Expected agent detection metadata.
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., description="Anomaly name")
    day: int = Field(..., ge=0, description="Day of simulation (0-indexed)")
    hour: int = Field(default=0, ge=0, le=23, description="Hour of day (0-23)")
    description: str = Field(..., description="Human-readable description")
    severity: str = Field(..., description="low, medium, high, or critical")
    events: list[PatternAction] = Field(..., description="Events that constitute the anomaly")
    expected_detection: ExpectedDetection | None = Field(
        default=None, description="Expected agent detection"
    )

    @field_validator("severity")
    @classmethod
    def validate_severity(cls, v: str) -> str:
        """Validate that severity is one of the allowed values."""
        valid = {"low", "medium", "high", "critical"}
        if v not in valid:
            raise ValueError(f"severity must be one of {valid}")
        return v


class BaselineResource(BaseModel):
    """A pre-existing resource that exists at simulation start.

    Baseline resources are created with backdated timestamps and appear
    in the world state from hour 0. They represent resources that existed
    before the simulation window.
    """

    model_config = ConfigDict(extra="forbid")

    service: str = Field(..., description="AWS service type (ec2, ebs, rds, lambda, etc.)")
    account_id: str | None = Field(
        default=None,
        description="Account to create resources in. Defaults to the first declared account.",
    )
    count: int = Field(default=1, ge=1, description="Number of resources to create")
    age_days: int = Field(
        default=0, ge=0, description="Days before simulation start when resource was created"
    )
    state: str = Field(
        default="running",
        description="Target state after creation (running, stopped, active, available)",
    )
    tags: dict[str, str] = Field(default_factory=dict, description="Resource tags")
    availability_zone: str | None = Field(
        default=None,
        description="Availability Zone to place the created resources in. Must be a "
        "zone of the resource's region. Omit to spread resources across the "
        "region's zones deterministically from the seed.",
    )
    # EC2-specific
    instance_type: str | None = Field(default=None, description="EC2 or SageMaker ML instance type")
    operating_system: str | None = Field(default=None, description="EC2 operating system")
    tenancy: str | None = Field(default=None, description="EC2 tenancy")
    purchase_option: PurchaseOption = Field(
        default="on_demand",
        description="EC2 purchase option: on_demand (default) or spot",
    )
    # Capacity-reservation-specific
    instance_count: int | None = Field(
        default=None,
        ge=1,
        description="Number of instances an EC2 capacity reservation holds or a SageMaker "
        "endpoint runs on",
    )
    # EBS-specific
    volume_type: str | None = Field(default=None, description="EBS volume type")
    size_gb: int | None = Field(default=None, ge=1, description="Volume/storage size in GB")
    iops: int | None = Field(default=None, ge=100, description="Provisioned IOPS")
    throughput: int | None = Field(default=None, ge=125, description="Throughput in MB/s")
    # RDS-specific
    db_instance_class: str | None = Field(default=None, description="RDS instance class")
    engine: str | None = Field(default=None, description="Database/cache engine")
    engine_version: str | None = Field(default=None, description="Engine version")
    allocated_storage: int | None = Field(
        default=None, ge=20, description="RDS allocated storage in GB"
    )
    storage_type: str | None = Field(default=None, description="RDS storage type")
    multi_az: bool | None = Field(default=None, description="Multi-AZ deployment")
    extended_support: bool | None = Field(
        default=None,
        description=(
            "Whether the instance bills RDS Extended Support for a mysql/postgres "
            "major version past end of standard support"
        ),
    )
    extended_support_tier: Literal["yr1_yr2", "yr3"] | None = Field(
        default=None,
        description="Extended Support pricing year (yr1_yr2 for Year 1-2, yr3 for Year 3)",
    )
    # EBS snapshots
    stored_size_gb: float | None = Field(
        default=None,
        ge=0,
        description="GB an EBS snapshot stores. The first snapshot of a volume stores the "
        "whole volume by default",
    )
    changed_percent: float | None = Field(
        default=None,
        ge=0,
        le=100,
        description="Size of an EBS snapshot as the percentage of its volume that changed "
        "since the previous one. Ignored for the first snapshot of a volume, which is full",
    )
    full_size_gb: float | None = Field(
        default=None,
        ge=0,
        description="GB written to the volume, which an EBS snapshot stores once archived. "
        "Defaults to the full size of the previous snapshot, or the whole volume",
    )
    source_volume_name: str | None = Field(
        default=None,
        description="Name tag of the baseline EBS volume the snapshots are of. Defaults to "
        "every volume of the account",
    )
    storage_tier: Literal["standard", "archive"] | None = Field(
        default=None, description="EBS snapshot storage tier (standard, archive)"
    )
    # Lambda-specific
    runtime: str | None = Field(default=None, description="Lambda runtime")
    memory_mb: int | None = Field(default=None, ge=128, le=10240, description="Lambda memory in MB")
    timeout_seconds: int | None = Field(default=None, ge=1, le=900, description="Lambda timeout")
    handler: str | None = Field(default=None, description="Lambda handler")
    invocations_per_hour: int | None = Field(
        default=None, ge=0, description="Lambda invocations per hour"
    )
    avg_duration_ms: int | None = Field(
        default=None, ge=1, description="Average Lambda invocation duration in milliseconds"
    )
    # DynamoDB-specific
    billing_mode: str | None = Field(default=None, description="DynamoDB billing mode")
    read_capacity_units: int | None = Field(default=None, ge=1, description="Read capacity units")
    write_capacity_units: int | None = Field(default=None, ge=1, description="Write capacity units")
    table_class: str | None = Field(default=None, description="DynamoDB table class")
    storage_gb_ddb: float | None = Field(default=None, ge=0, description="DynamoDB storage in GB")
    # S3 / DynamoDB
    storage_gb: float | None = Field(
        default=None,
        ge=0,
        description=(
            "Storage size in GB. Initial stored data on an S3 bucket; on a DynamoDB table, "
            "a synonym for storage_gb_ddb"
        ),
    )
    # S3-specific
    bucket_name: str | None = Field(
        default=None, description="S3 bucket name (only valid when count is 1)"
    )
    storage_class: str | None = Field(default=None, description="S3 storage class")
    data_transfer_gb: float | None = Field(
        default=None, ge=0, description="S3 monthly data transfer out to the internet in GB"
    )
    object_count: int | None = Field(
        default=None, ge=0, description="Number of objects in an S3 bucket"
    )
    retrieval_gb: float | None = Field(
        default=None, ge=0, description="GB read from a cold S3 storage class per month"
    )
    retrieval_speed: Literal["standard", "bulk"] | None = Field(
        default=None, description="S3 GLACIER retrieval speed (default standard)"
    )
    access_tiers: dict[str, float] | None = Field(
        default=None,
        description="Share of an S3 INTELLIGENT_TIERING bucket's data in each access tier "
        "(frequent, infrequent, archive_instant, archive, deep_archive), adding up to 1",
    )
    # ELB-specific
    lb_type: str | None = Field(
        default=None, description="Load balancer type (application, network, gateway)"
    )
    scheme: str | None = Field(default=None, description="LB scheme (internet-facing, internal)")
    lcu_hours: float | None = Field(
        default=None, ge=0, description="Load Balancer Capacity Units consumed per hour"
    )
    # EKS-specific
    cluster_name: str | None = Field(default=None, description="EKS/ECS cluster name")
    kubernetes_version: str | None = Field(default=None, description="Kubernetes version")
    # ElastiCache-specific
    node_type: str | None = Field(default=None, description="Cache node type")
    num_cache_nodes: int | None = Field(default=None, ge=1, description="Number of cache nodes")

    @field_validator("service")
    @classmethod
    def validate_service(cls, v: str) -> str:
        # Only services with a real implementation in
        # `_create_single_baseline_resource` (director/core.py) are
        # accepted as baseline-able.
        valid_services = {
            "ec2",
            "capacity_reservation",
            "ebs",
            "ebs_snapshot",
            "elb",
            "lambda",
            "dynamodb",
            "rds",
            "elasticache",
            "s3",
            "sagemaker_endpoint",
            "sagemaker_notebook",
        }
        # Implemented AWS services that just don't have a baseline
        # implementation yet (they previously fell into the director's
        # unsupported-service branch and silently produced nothing). Get a
        # more specific error than a bare "invalid service".
        not_yet_baseline_services = {
            "eks",
            "ecs",
            "opensearch",
            "redshift",
            "sqs",
            "sns",
            "nat_gateway",
            "cloudwatch",
            "cloudwatch_logs",
            "api_gateway",
            "cloudfront",
            "secrets_manager",
            "kms",
            "bedrock",
            "athena",
            "glue",
            "vpc",
            "aurora",
        }
        if v == "sagemaker_job":
            raise ValueError(
                "A SageMaker job cannot be a baseline resource: it ends on its own, and a job "
                "that started before the simulation has no stated time left to run. Use "
                "create_sagemaker_jobs in scripted_events instead."
            )
        if v in not_yet_baseline_services:
            raise ValueError(
                f"Service '{v}' is not yet supported as a baseline resource. "
                "Use scripted_events to create it instead, or use one of: "
                f"{', '.join(sorted(valid_services))}"
            )
        if v not in valid_services:
            raise ValueError(
                f"Invalid service '{v}'. Must be one of: {', '.join(sorted(valid_services))}"
            )
        return v

    @field_validator("state")
    @classmethod
    def validate_state(cls, v: str) -> str:
        """Reject a state outside the baseline annotation vocabulary."""
        if v not in BASELINE_RESOURCE_STATES:
            raise ValueError(
                f"Invalid state {v!r}. Must be one of: "
                f"{', '.join(sorted(BASELINE_RESOURCE_STATES))}"
            )
        return v

    @field_validator("operating_system")
    @classmethod
    def validate_operating_system(cls, v: str | None) -> str | None:
        """Validate an EC2 operating system when one is supplied."""
        return _validate_ec2_operating_system(v)

    @field_validator("tenancy")
    @classmethod
    def validate_tenancy(cls, v: str | None) -> str | None:
        """Validate an EC2 tenancy when one is supplied."""
        return _validate_ec2_tenancy(v)

    @model_validator(mode="after")
    def validate_spot_tenancy(self) -> BaselineResource:
        """Reject Spot baseline resources paired with a non-Shared tenancy."""
        if self.service == "ec2":
            _validate_spot_launch(
                self.purchase_option,
                self.tenancy,
                None,
                "baseline ec2 resource",
            )
        elif self.purchase_option == "spot":
            raise ValueError("purchase_option: spot is only valid for ec2 baseline resources")
        return self

    @model_validator(mode="after")
    def validate_capacity_reservation(self) -> BaselineResource:
        """Require what AWS needs to create an On-Demand Capacity Reservation."""
        if self.service == "capacity_reservation":
            _validate_capacity_reservation(
                self.instance_type,
                self.availability_zone,
                self.tenancy,
                "baseline service capacity_reservation",
            )
        return self

    @model_validator(mode="after")
    def validate_rds_engine(self) -> BaselineResource:
        """Reject an Aurora engine on a baseline RDS instance."""
        if self.service == "rds":
            _reject_aurora_engine(self.engine)
        return self

    @model_validator(mode="after")
    def validate_snapshot_sizes(self) -> BaselineResource:
        """Reject EBS snapshot sizes that contradict each other."""
        _validate_snapshot_sizes(
            self.stored_size_gb,
            self.changed_percent,
            self.full_size_gb,
            f"baseline service {self.service}",
        )
        return self

    @model_validator(mode="after")
    def validate_dynamodb_storage_aliases(self) -> BaselineResource:
        """Reject conflicting DynamoDB storage synonyms, and colliding S3 bucket names."""
        if (
            self.service == "dynamodb"
            and self.storage_gb is not None
            and self.storage_gb_ddb is not None
            and self.storage_gb != self.storage_gb_ddb
        ):
            raise ValueError(
                "storage_gb and storage_gb_ddb are synonyms for DynamoDB; "
                f"got storage_gb={self.storage_gb} and storage_gb_ddb={self.storage_gb_ddb}. "
                "Set only one or give them the same value."
            )
        if self.service == "s3" and self.bucket_name is not None and self.count > 1:
            raise ValueError(
                "bucket_name is only valid when count is 1: S3 bucket names must be "
                f"unique, so count={self.count} with bucket_name={self.bucket_name!r} "
                "would collide. Set count to 1 or omit bucket_name."
            )
        return self

    @model_validator(mode="after")
    def validate_s3_access(self) -> BaselineResource:
        """Reject S3 retrieval or access tiers the bucket's storage class does not have."""
        if self.service == "s3":
            _validate_s3_access("baseline s3 resource", self.storage_class or "STANDARD", self)
        return self


class WastePattern(BaseModel):
    """A waste pattern representing resources in suboptimal states.

    Waste patterns create resources that an agent should detect as
    optimization opportunities (stopped instances, unattached volumes, etc.).
    """

    model_config = ConfigDict(extra="forbid")

    type: str = Field(..., description="Waste pattern type")
    account_id: str | None = Field(
        default=None,
        description="Account to create resources in. Defaults to the first declared account.",
    )
    count: int = Field(default=1, ge=1, description="Number of waste resources")
    age_days: int = Field(default=30, ge=0, description="Days since creation")
    tags: dict[str, str] = Field(
        default_factory=dict, description="Resource tags (often empty for waste)"
    )
    # Service-specific fields
    instance_type: str | None = Field(default=None, description="EC2 or SageMaker ML instance type")
    volume_type: str | None = Field(default=None, description="EBS volume type")
    size_gb: int | None = Field(default=None, ge=1, description="Volume or snapshot size in GB")
    lb_type: str | None = Field(default=None, description="Load balancer type")
    db_instance_class: str | None = Field(default=None, description="RDS instance class")
    engine: str | None = Field(default=None, description="Database engine")
    node_type: str | None = Field(default=None, description="Cache/Redshift node type")

    @field_validator("engine")
    @classmethod
    def validate_engine(cls, v: str | None) -> str | None:
        """Reject an Aurora engine; ``idle_rds`` creates a plain RDS instance."""
        _reject_aurora_engine(v)
        return v

    @field_validator("type")
    @classmethod
    def validate_type(cls, v: str) -> str:
        # Only waste types with a real implementation in
        # `_create_single_waste_resource` (director/core.py) are accepted.
        # `untagged_resources` was previously accepted here but silently skipped
        # there -- removed until implemented.
        valid_types = {
            "stopped_instances",
            "unattached_ebs",
            "orphaned_snapshots",
            "unused_alb",
            "idle_rds",
            "idle_sagemaker_endpoint",
            "forgotten_sagemaker_notebook",
            "idle_public_ipv4",
        }
        if v not in valid_types:
            raise ValueError(
                f"Invalid waste type '{v}'. Must be one of: {', '.join(sorted(valid_types))}"
            )
        return v


class ReservedInstanceConfig(BaseModel):
    """A Reserved Instance the scenario holds from simulation start or mid-run.

    Attributes:
        type: Discriminator; always ``reserved_instance``.
        name: Optional human-readable name, also usable to expire the commitment.
        owner_account_id: Account that owns the commitment. Defaults to the
            first declared account.
        service: The covered AWS service.
        region: The region the commitment applies to.
        scope: Regional or single Availability Zone.
        availability_zone: Required for, and only valid with, zonal scope.
        instance_type: The exact instance type or database class. DynamoDB
            reserved capacity uses ``dynamodb.read`` or ``dynamodb.write``.
        operating_system: EC2 operating system; must be unset for other services.
        tenancy: EC2 tenancy; must be unset for other services.
        engine: Database or cache engine, where applicable.
        deployment_option: RDS ``Single-AZ`` or ``Multi-AZ``.
        offering_class: Standard or convertible.
        term: The lease length.
        payment_option: The payment schedule. Defaults to No Upfront, or to
            Heavy Utilization for DynamoDB, which is sold no other way.
        count: Number of reservations held. For DynamoDB, the number of
            capacity units, in multiples of 100.
        start_hour: Simulation hour the commitment starts. ``None`` means it
            predates the simulation; a negative hour also predates the start.
        duration_hours: Explicit length in hours. Defaults to the term's hours.
        sharing_enabled: Whether the commitment is shared across accounts.
        discount_rate: Rate override as a fraction off on-demand pricing.
        effective_rate: Rate override as an absolute hourly rate.
        tags: Customer tags attached to the commitment.
    """

    model_config = ConfigDict(extra="forbid")

    type: Literal["reserved_instance"]
    name: str | None = None
    owner_account_id: str | None = None
    service: str = "ec2"
    region: str
    scope: RIScope = RIScope.REGION
    availability_zone: str | None = None
    instance_type: str
    operating_system: str | None = None
    tenancy: str | None = None
    engine: str | None = None
    deployment_option: str | None = None
    offering_class: RIOfferingClass = RIOfferingClass.STANDARD
    term: CommitmentTerm = CommitmentTerm.ONE_YEAR
    payment_option: PaymentOption = PaymentOption.NO_UPFRONT
    count: int = Field(default=1, ge=1)
    start_hour: int | None = None
    duration_hours: int | None = Field(default=None, gt=0)
    sharing_enabled: bool = True
    discount_rate: Decimal | None = Field(default=None, gt=0, lt=1)
    effective_rate: Decimal | None = Field(default=None, gt=0)
    tags: dict[str, str] = Field(default_factory=dict)

    @field_validator("service")
    @classmethod
    def validate_service(cls, v: str) -> str:
        """Validate that the service can be covered by a Reserved Instance."""
        if v not in RI_SERVICES:
            raise ValueError(
                f"service {v!r} cannot carry Reserved Instances; "
                f"expected one of {sorted(RI_SERVICES)}"
            )
        return v

    @field_validator("instance_type")
    @classmethod
    def validate_instance_type(cls, v: str) -> str:
        """Reject an instance type that is not ``<family>.<size>`` at load time."""
        parse_instance_family_and_size(v)
        return v

    @field_validator("operating_system")
    @classmethod
    def validate_operating_system(cls, v: str | None) -> str | None:
        """Validate an EC2 operating system when one is supplied."""
        return _validate_ec2_operating_system(v)

    @field_validator("tenancy")
    @classmethod
    def validate_tenancy(cls, v: str | None) -> str | None:
        """Validate an EC2 tenancy when one is supplied."""
        return _validate_ec2_tenancy(v)

    @model_validator(mode="before")
    @classmethod
    def fill_service_defaults(cls, data: Any) -> Any:
        """Fill the defaults AWS implies per service, mirroring the commitment model."""
        if not isinstance(data, dict):
            return data
        values = dict(data)
        if values.get("service", "ec2") == "ec2":
            if values.get("operating_system") is None:
                values["operating_system"] = "Linux"
            if values.get("tenancy") is None:
                values["tenancy"] = "Shared"
        elif values.get("payment_option") is None:
            values["payment_option"] = default_payment_option(str(values["service"]))
        return values

    @model_validator(mode="after")
    def validate_platform_and_scope(self) -> ReservedInstanceConfig:
        """Validate scope/zone pairing, platform fields and rate overrides."""
        if self.scope is RIScope.AVAILABILITY_ZONE and not (self.availability_zone or "").strip():
            raise ValueError("availability_zone is required when scope is Availability Zone")
        if self.scope is RIScope.REGION and self.availability_zone is not None:
            raise ValueError("availability_zone is only valid when scope is Availability Zone")
        if self.service == "ec2":
            if not (self.operating_system or "").strip():
                raise ValueError("operating_system is required for ec2 commitments")
            if not (self.tenancy or "").strip():
                raise ValueError("tenancy is required for ec2 commitments")
        elif self.operating_system is not None or self.tenancy is not None:
            raise ValueError("operating_system and tenancy are only valid for ec2 commitments")
        problem = aurora_reservation_error(self.service, self.engine) or reserved_capacity_error(
            service=self.service,
            instance_type=self.instance_type,
            count=self.count,
            offering_class=self.offering_class,
            payment_option=self.payment_option,
            zonal=self.scope is RIScope.AVAILABILITY_ZONE,
        )
        if problem is not None:
            raise ValueError(problem)
        if self.discount_rate is not None and self.effective_rate is not None:
            raise ValueError("discount_rate and effective_rate are mutually exclusive")
        return self


class SavingsPlanConfig(BaseModel):
    """A Savings Plan the scenario holds from simulation start or mid-run.

    Attributes:
        type: Discriminator; always ``savings_plan``.
        name: Optional human-readable name, also usable to expire the plan.
        owner_account_id: Account that owns the plan. Defaults to the first
            declared account.
        offering_type: Compute or EC2 Instance Savings Plan.
        hourly_commitment: The hourly spend the plan commits to, in USD.
        term: The lease length.
        payment_option: The payment schedule.
        region: Covered region; required for, and only valid with, an
            EC2 Instance Savings Plan.
        instance_type_family: Covered family; required for, and only valid
            with, an EC2 Instance Savings Plan.
        start_hour: Simulation hour the plan starts. ``None`` means it predates
            the simulation; a negative hour also predates the start.
        duration_hours: Explicit length in hours. Defaults to the term's hours.
        sharing_enabled: Whether the plan is shared across accounts.
        discount_rate: Rate override as a fraction off on-demand pricing.
        effective_rate: Rate override as an absolute hourly rate.
        tags: Customer tags attached to the plan.
    """

    model_config = ConfigDict(extra="forbid")

    type: Literal["savings_plan"]
    name: str | None = None
    owner_account_id: str | None = None
    offering_type: SavingsPlanOfferingType = SavingsPlanOfferingType.COMPUTE
    hourly_commitment: Decimal = Field(..., gt=0)
    term: CommitmentTerm = CommitmentTerm.ONE_YEAR
    payment_option: PaymentOption = PaymentOption.NO_UPFRONT
    region: str | None = None
    instance_type_family: str | None = None
    start_hour: int | None = None
    duration_hours: int | None = Field(default=None, gt=0)
    sharing_enabled: bool = True
    discount_rate: Decimal | None = Field(default=None, gt=0, lt=1)
    effective_rate: Decimal | None = Field(default=None, gt=0)
    tags: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_offering_scope(self) -> SavingsPlanConfig:
        """Validate the offering type's scope fields and rate overrides."""
        if self.offering_type is SavingsPlanOfferingType.EC2_INSTANCE:
            if not (self.region or "").strip():
                raise ValueError("region is required for an EC2InstanceSavingsPlans commitment")
            if not (self.instance_type_family or "").strip():
                raise ValueError(
                    "instance_type_family is required for an EC2InstanceSavingsPlans commitment"
                )
        else:
            if self.region is not None:
                raise ValueError("region is only valid for an EC2InstanceSavingsPlans commitment")
            if self.instance_type_family is not None:
                raise ValueError(
                    "instance_type_family is only valid for an EC2InstanceSavingsPlans commitment"
                )
        if self.discount_rate is not None and self.effective_rate is not None:
            raise ValueError("discount_rate and effective_rate are mutually exclusive")
        return self


type CommitmentConfig = Annotated[
    ReservedInstanceConfig | SavingsPlanConfig, Field(discriminator="type")
]


class BaselineConfig(BaseModel):
    """Configuration for pre-existing resources at simulation start."""

    model_config = ConfigDict(extra="forbid")

    resources: list[BaselineResource] = Field(
        default_factory=list, description="Pre-existing resources"
    )
    waste: list[WastePattern] = Field(default_factory=list, description="Waste patterns to detect")


class TrafficPatternConfig(BaseModel):
    """Curve describing how a traffic flow's GB/hour varies over time.

    The fields mirror :class:`curgen.expansion.UsageGeneratorSpec`, so a
    scenario author sets the same names the vectorized usage-expansion path
    uses. ``gb_per_hour`` on the flow is the curve's base value.

    Attributes:
        type: Curve shape (constant, linear, step, seasonal, seeded_random).
        amplitude: Peak amplitude for seasonal variation, in GB/hour.
        period_hours: Period of seasonal variation, in hours.
        growth_rate: Linear growth per hour, or the step's height.
        step_hour: Hour (from the flow's start) where a step curve changes.
        noise_scale: Magnitude of seeded-random fluctuation, in GB/hour.
        seed: Seed for the deterministic noise stream.
        min_gb_per_hour: Optional lower clamp, in GB/hour.
        max_gb_per_hour: Optional upper clamp, in GB/hour.
    """

    model_config = ConfigDict(extra="forbid")

    type: str = Field(default="constant", description="Curve shape")
    amplitude: float = Field(default=0.0, description="Seasonal amplitude in GB/hour")
    period_hours: float = Field(default=24.0, gt=0, description="Seasonal period in hours")
    growth_rate: float = Field(default=0.0, description="Linear growth per hour, or step height")
    step_hour: float = Field(default=12.0, ge=0, description="Step threshold in flow hours")
    noise_scale: float = Field(default=0.0, ge=0, description="Seeded noise magnitude")
    seed: int | None = Field(default=None, description="Seed for seeded_random noise")
    min_gb_per_hour: float | None = Field(default=None, ge=0, description="Lower clamp")
    max_gb_per_hour: float | None = Field(default=None, ge=0, description="Upper clamp")

    @field_validator("type")
    @classmethod
    def validate_type(cls, v: str) -> str:
        """Validate that the pattern type is one the evaluator understands."""
        valid_types = {"constant", "linear", "step", "seasonal", "seeded_random"}
        if v not in valid_types:
            raise ValueError(
                f"Invalid traffic pattern type '{v}'. Must be one of: {', '.join(sorted(valid_types))}"
            )
        return v

    @model_validator(mode="after")
    def validate_bounds(self) -> TrafficPatternConfig:
        """Reject a lower clamp above the upper clamp, which can never be met."""
        if (
            self.min_gb_per_hour is not None
            and self.max_gb_per_hour is not None
            and self.min_gb_per_hour > self.max_gb_per_hour
        ):
            raise ValueError(
                "min_gb_per_hour must be less than or equal to max_gb_per_hour "
                f"({self.min_gb_per_hour} > {self.max_gb_per_hour})"
            )
        return self


class TrafficFlowConfig(BaseModel):
    """What every declared traffic flow has: two groups, a volume and a window.

    Attributes:
        name: Optional unique flow name, used in diagnostic messages.
        from_selector: Selector for the source resource group.
        to_selector: Selector for the destination resource group.
        gb_per_hour: Base one-way GB per hour between the groups.
        start_hour: Simulation hour the flow begins.
        end_hour: Simulation hour the flow ends, or ``None`` for the run's end.
        pattern: Optional curve for ``gb_per_hour`` over time.
    """

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, description="Optional unique flow name")
    from_selector: str = Field(..., description="Selector selecting the source group")
    to_selector: str = Field(..., description="Selector selecting the destination group")
    gb_per_hour: float = Field(..., gt=0, description="Base one-way GB per hour")
    start_hour: int = Field(default=0, ge=0, description="Hour the flow starts")
    end_hour: int | None = Field(default=None, description="Hour the flow ends")
    pattern: TrafficPatternConfig = Field(
        default_factory=TrafficPatternConfig, description="Curve for the GB/hour value"
    )

    @field_validator("from_selector", "to_selector")
    @classmethod
    def validate_selector(cls, v: str) -> str:
        """Validate that each selector only uses recognized selector keys."""
        validated = _validate_selector_field(v)
        assert validated is not None
        return validated


class InterAZTransferConfig(TrafficFlowConfig):
    """One declared inter-Availability-Zone traffic flow.

    Attributes:
        account_id: Optional account filter applied to both groups.
    """

    account_id: str | None = Field(default=None, description="Account both groups must belong to")

    @field_validator("account_id")
    @classmethod
    def validate_account_id(cls, v: str | None) -> str | None:
        """Validate an account filter when one is supplied."""
        if v is None:
            return v
        return _validate_account_id_format(v)


class InterRegionTransferConfig(TrafficFlowConfig):
    """One declared traffic flow from one region to another.

    An account's resources all sit in one region, so the two groups normally
    belong to different accounts and each side has its own account filter.

    Attributes:
        from_region: Region the traffic leaves, which pays for it.
        to_region: Region the traffic arrives in.
        from_account_id: Optional account filter for the source group.
        to_account_id: Optional account filter for the destination group.
    """

    from_region: str = Field(..., description="Region the traffic leaves; this side pays")
    to_region: str = Field(..., description="Region the traffic arrives in")
    from_account_id: str | None = Field(default=None, description="Source group's account")
    to_account_id: str | None = Field(default=None, description="Destination group's account")

    @field_validator("from_region", "to_region")
    @classmethod
    def validate_region(cls, v: str) -> str:
        """Reject a region whose usage-type code, and so rate, is unknown."""
        if v not in REGION_PREFIX:
            raise ValueError(
                f"Unknown region '{v}'. Must be one of: {', '.join(sorted(REGION_PREFIX))}"
            )
        return v

    @field_validator("from_account_id", "to_account_id")
    @classmethod
    def validate_account_ids(cls, v: str | None) -> str | None:
        """Validate an account filter when one is supplied."""
        if v is None:
            return v
        return _validate_account_id_format(v)

    @model_validator(mode="after")
    def validate_regions_differ(self) -> InterRegionTransferConfig:
        """Reject traffic within one region, which AWS bills per zone instead."""
        if self.from_region == self.to_region:
            raise ValueError(
                f"from_region and to_region are both {self.from_region!r}. Declare traffic "
                "within one region under traffic.inter_az."
            )
        return self


class TrafficConfig(BaseModel):
    """Scenario-declared network traffic blocks.

    Attributes:
        inter_az: Inter-Availability-Zone flows, priced at AWS's regional
            data-transfer rate in both directions.
        inter_region: Flows between two regions, priced at AWS's rate for the
            pair on the sending side only.
    """

    model_config = ConfigDict(extra="forbid")

    inter_az: list[InterAZTransferConfig] = Field(
        default_factory=list, description="Inter-AZ transfer flows"
    )
    inter_region: list[InterRegionTransferConfig] = Field(
        default_factory=list, description="Inter-region transfer flows"
    )


def _validate_business_hours_window(
    value: tuple[int, int] | None,
) -> tuple[int, int] | None:
    """Reject a business-hours window that is empty, reversed or out of range.

    ``0 <= start < end <= 24`` is what makes the three-block day (off hours, business hours,
    off hours) always well defined. ``24`` is a legal end, so business hours may run to the end
    of the UTC day.

    Args:
        value: The ``(start, end)`` UTC hour pair as declared, or ``None``.

    Returns:
        ``value`` unchanged.

    Raises:
        ValueError: If the window is empty, reversed or out of range. The message names the
            offending value; Pydantic's location prefix already names the field.
    """
    if value is None:
        return value
    start, end = value
    if not 0 <= start < end <= 24:
        raise ValueError(
            f"business_hours_utc is {value}, but it must satisfy 0 <= start < end <= 24 "
            "(start inclusive, end exclusive)"
        )
    return value


class CadenceConfig(BaseModel):
    """Shape and time zone of the demand curve's working day.

    The default ``profile: business`` uses a smooth, hourly-resolution curve evaluated in
    :attr:`timezone` (``America/New_York`` by default), with the working day running from
    :attr:`hours` (``09:00-18:00``) and :attr:`ramp_hours` (``2.0``) easing between
    ``off_hours_factor`` and ``1.0`` on both sides. The weekend is the local Saturday/Sunday
    and the noise draw is keyed by the local date. ``profile: none`` keeps the coarse
    three-block UTC curve and reproduces pre-change output byte for byte. Ramps may not cross
    local midnight.

    Attributes:
        profile: ``"business"`` (default) or ``"none"``.
        timezone: IANA time-zone name, e.g. ``"America/New_York"``. Only read under ``business``.
        hours: Local working day as ``"HH:MM-HH:MM"``, start before end.
        ramp_hours: Hours of smooth ramp before open and after close, ``>= 0``; ``0`` is a step.
    """

    model_config = ConfigDict(extra="forbid")

    profile: Literal["none", "business"] = Field(
        default="business",
        description=(
            "Cadence profile: 'business' (default, smooth hourly time-zone-aware curve) or "
            "'none' (three-block UTC curve)"
        ),
    )
    timezone: str = Field(
        default="America/New_York",
        description="IANA time-zone name, read only by the 'business' profile",
    )
    hours: str = Field(
        default="09:00-18:00",
        description="Local working day as 'HH:MM-HH:MM', start before end",
    )
    ramp_hours: float = Field(
        default=2.0,
        ge=0,
        description="Hours of smooth ramp before open and after close (0 is a step)",
    )

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, v: str) -> str:
        """Reject a time-zone name the standard zoneinfo database cannot load."""
        try:
            ZoneInfo(v)
        except (ZoneInfoNotFoundError, ValueError) as e:
            raise ValueError(f"cadence.timezone {v!r} is not a valid IANA time-zone name") from e
        return v

    @field_validator("hours")
    @classmethod
    def validate_hours(cls, v: str) -> str:
        """Reject a working-day window that is malformed, reversed or empty."""
        parse_cadence_hours(v)
        return v

    @model_validator(mode="after")
    def validate_ramps_within_local_day(self) -> CadenceConfig:
        """Reject a ramp that would run past local midnight on either side."""
        start, end = parse_cadence_hours(self.hours)
        if start - self.ramp_hours < 0 or end + self.ramp_hours > 24:
            raise ValueError(
                f"cadence hours {self.hours!r} with ramp_hours={self.ramp_hours} crosses local "
                "midnight; widen the gap between hours and the day bounds or lower ramp_hours"
            )
        return self

    def to_policy(self) -> CadencePolicy:
        """Convert this block into the frozen policy dataclass the curve reads."""
        return CadencePolicy(
            profile=self.profile,
            timezone=self.timezone,
            hours=self.hours,
            ramp_hours=self.ramp_hours,
        )


class SeasonalityConfig(BaseModel):
    """Yearly seasonality of the demand curve: a named profile or twelve custom months.

    Attributes:
        profile: ``none`` (no seasonality), ``retail`` or ``b2b``.
        amplitude: Scales the profile's deviation from ``1.0``, ``0 <= x <= 3``; the
            effective monthly value is ``1 + amplitude * (raw - 1)``.
        monthly: Optional twelve positive floats, January through December; overrides the
            profile entirely.
    """

    model_config = ConfigDict(extra="forbid")

    profile: Literal["none", "retail", "b2b"] = Field(
        default="none",
        description="Seasonality profile: 'none', 'retail' or 'b2b'",
    )
    amplitude: float = Field(
        default=1.0,
        ge=0,
        le=3,
        description="Scales each month's deviation from 1.0: effective = 1 + amplitude * (raw - 1)",
    )
    monthly: list[float] | None = Field(
        default=None,
        description="Twelve positive floats (January..December) overriding the named profile",
    )

    @field_validator("monthly")
    @classmethod
    def validate_monthly(cls, v: list[float] | None) -> list[float] | None:
        """Reject a monthly list that is not twelve positive values."""
        if v is None:
            return None
        if len(v) != 12:
            raise ValueError(
                "seasonality.monthly must contain exactly 12 values (January..December), "
                f"got {len(v)}"
            )
        for index, value in enumerate(v):
            if value <= 0:
                raise ValueError(
                    f"seasonality.monthly[{index}] (month {index + 1}) must be greater than 0, "
                    f"got {value}"
                )
        return v

    def to_policy(self) -> SeasonalityPolicy:
        """Convert this block into the frozen policy dataclass the curve reads."""
        return SeasonalityPolicy(
            profile=self.profile,
            amplitude=self.amplitude,
            monthly=tuple(self.monthly) if self.monthly is not None else None,
        )


class DemandOverrideConfig(BaseModel):
    """Per-resource-type overrides of the ``demand:`` block.

    Every knob is optional and ``None`` inherits the block's default, so an override restates
    only what one service family does differently.

    Attributes:
        weekend_factor: Multiplier on Saturday and Sunday instead of ``1.0``, ``0 <= x <= 1``.
        business_hours_utc: ``(start, end)`` UTC hours, start inclusive and end exclusive.
        off_hours_factor: Multiplier outside business hours, ``0 <= x <= 1``.
        noise: Half-width of the per-resource, per-day noise, ``0 <= x <= 1``.
        storage_growth_pct_per_month: Monthly compound growth of storage, ``0 <= x <= 100``.
        cadence: Optional cadence profile for this resource type: ``"none"`` opts out of a
            ``"business"`` account cadence and falls back to the three-block curve.
        trend_pct_per_month: Optional compound monthly growth of elastic demand,
            ``-50 <= x <= 100``.
        month_end_factor: Optional multiplier on the last three UTC calendar days of a month,
            ``0.1 <= x <= 5``.
        seasonality: Optional seasonality block that replaces the account's block for this type.
    """

    model_config = ConfigDict(extra="forbid")

    weekend_factor: float | None = Field(
        default=None, ge=0, le=1, description="Multiplier applied on Saturday and Sunday"
    )
    business_hours_utc: tuple[int, int] | None = Field(
        default=None,
        description="Business hours as (start, end) UTC, start inclusive and end exclusive",
    )
    off_hours_factor: float | None = Field(
        default=None, ge=0, le=1, description="Multiplier applied outside business hours"
    )
    noise: float | None = Field(
        default=None,
        ge=0,
        le=1,
        description="Half-width of the uniform per-resource, per-day noise",
    )
    storage_growth_pct_per_month: float | None = Field(
        default=None,
        ge=0,
        le=100,
        description="Monthly compound growth of storage attributes",
    )
    cadence: Literal["none", "business"] | None = Field(
        default=None,
        description="Cadence profile for this resource type: 'none' uses the three-block curve",
    )
    trend_pct_per_month: float | None = Field(
        default=None,
        ge=-50,
        le=100,
        description="Compound monthly growth (negative for decline) of elastic demand",
    )
    month_end_factor: float | None = Field(
        default=None,
        ge=0.1,
        le=5,
        description="Multiplier on the last three UTC calendar days of each month",
    )
    seasonality: SeasonalityConfig | None = Field(
        default=None,
        description="Seasonality block for this resource type, replacing the account's",
    )

    @field_validator("business_hours_utc")
    @classmethod
    def validate_override_business_hours(cls, v: tuple[int, int] | None) -> tuple[int, int] | None:
        """Reject an override's business-hours window that is empty or out of range."""
        return _validate_business_hours_window(v)


class DemandConfig(BaseModel):
    """Demand curve applied to the metered attributes of every non-EC2 resource.

    A real bill is not flat. Weekday traffic beats weekend traffic, business hours beat the
    night, every resource carries its own day-to-day noise, and the capacity behind a managed
    service autoscales with load. This block is on by default, so a scenario that says nothing
    still gets a realistic curve using the default ``business`` cadence; ``demand: {enabled:
    false}`` restores flat quantities whatever the cadence profile, where every metered
    attribute keeps whatever its create or update path gave it.

    See :mod:`curgen.demand` for the pure curve and the services it varies.

    Attributes:
        enabled: Whether the demand process runs at all. ``false`` makes demand flat
            whatever the cadence profile.
        weekend_factor: Multiplier on Saturday and Sunday, against ``1.0`` on weekdays.
        business_hours_utc: ``(start, end)`` UTC hours, start inclusive and end exclusive.
            Defaults to a US business day, ``(13, 23)``. Ignored under the default
            ``business`` cadence; set ``cadence.profile: none`` to use it.
        off_hours_factor: Multiplier outside business hours.
        noise: Half-width of the uniform per-resource, per-day noise.
        storage_growth_pct_per_month: Monthly compound growth of storage attributes.
        cadence: Shape and time zone of the working day. The default ``profile: business``
            uses the smooth, hourly, time-zone-aware working week in ``America/New_York``
            (``09:00-18:00``, two-hour ramps); ``profile: none`` keeps the three-block UTC
            curve and reproduces pre-change output.
        trend_pct_per_month: Compound monthly growth (negative for decline) of elastic
            demand, ``-50 <= x <= 100``; applied from the simulation start date.
        month_end_factor: Multiplier on the last three UTC calendar days of each month,
            ``0.1 <= x <= 5``.
        seasonality: Yearly seasonality profile or custom twelve-month values.
        overrides: Per-resource-type overrides, keyed by the ``resource_type`` CURGen models
            (``lambda``, ``s3``, ...). Only the resource types the demand process can vary are
            accepted.
    """

    model_config = ConfigDict(extra="forbid")

    enabled: bool = Field(default=True, description="Enable the demand process")
    weekend_factor: float = Field(
        default=0.55, ge=0, le=1, description="Multiplier on Saturday and Sunday"
    )
    business_hours_utc: tuple[int, int] = Field(
        default=(13, 23),
        description=(
            "Business hours as (start, end) UTC, start inclusive and end exclusive; ignored "
            "under the default 'business' cadence (set cadence.profile: none to use it)"
        ),
    )
    off_hours_factor: float = Field(
        default=0.6, ge=0, le=1, description="Multiplier outside business hours"
    )
    noise: float = Field(
        default=0.12,
        ge=0,
        le=1,
        description="Half-width of the uniform per-resource, per-day noise",
    )
    storage_growth_pct_per_month: float = Field(
        default=3.0, ge=0, le=100, description="Monthly compound growth of storage attributes"
    )
    cadence: CadenceConfig = Field(
        default_factory=CadenceConfig,
        description="Working-day shape and time zone used by the demand curve",
    )
    trend_pct_per_month: float = Field(
        default=0.0,
        ge=-50,
        le=100,
        description="Compound monthly growth (negative for decline) of elastic demand",
    )
    month_end_factor: float = Field(
        default=1.0,
        ge=0.1,
        le=5,
        description="Multiplier on the last three UTC calendar days of each month",
    )
    seasonality: SeasonalityConfig = Field(
        default_factory=SeasonalityConfig,
        description="Yearly seasonality profile or custom twelve-month values",
    )
    overrides: dict[str, DemandOverrideConfig] = Field(
        default_factory=dict,
        description="Per-resource-type overrides, keyed by resource type",
    )

    @field_validator("business_hours_utc")
    @classmethod
    def validate_business_hours(cls, v: tuple[int, int]) -> tuple[int, int]:
        """Reject a business-hours window that is empty or out of range."""
        validated = _validate_business_hours_window(v)
        assert validated is not None  # a required field cannot be None here
        return validated

    def to_policy(self) -> DemandPolicy:
        """Convert this block into the frozen dataclass the simulation and renderers use.

        Returns:
            The equivalent :class:`curgen.demand.DemandPolicy`, with every override converted
            too.
        """
        return DemandPolicy(
            enabled=self.enabled,
            weekend_factor=self.weekend_factor,
            business_hours_utc=self.business_hours_utc,
            off_hours_factor=self.off_hours_factor,
            noise=self.noise,
            storage_growth_pct_per_month=self.storage_growth_pct_per_month,
            cadence=self.cadence.to_policy(),
            trend_pct_per_month=self.trend_pct_per_month,
            month_end_factor=self.month_end_factor,
            seasonality=self.seasonality.to_policy(),
            overrides={
                resource_type: DemandOverride(
                    weekend_factor=override.weekend_factor,
                    business_hours_utc=override.business_hours_utc,
                    off_hours_factor=override.off_hours_factor,
                    noise=override.noise,
                    storage_growth_pct_per_month=override.storage_growth_pct_per_month,
                    cadence=override.cadence,
                    trend_pct_per_month=override.trend_pct_per_month,
                    month_end_factor=override.month_end_factor,
                    seasonality=(
                        override.seasonality.to_policy()
                        if override.seasonality is not None
                        else None
                    ),
                )
                for resource_type, override in self.overrides.items()
            },
        )


class ScenarioConfig(BaseModel):
    """Root configuration for a CURGen simulation scenario.

    This is the top-level model that represents a complete scenario YAML file.
    It contains all configuration needed to run a deterministic simulation
    with known cost change events for validating cost-change-detection tooling.

    Attributes:
        scenario_name: Human-readable name for this scenario.
        version: Schema version of this scenario file.
        company: Company identifier string.
        simulation: Simulation period and account configuration.
        growth_curve: Optional resource growth pattern configuration.
        tech_mix: Optional service distribution ratios.
        seed: Random seed for deterministic generation.
        scripted_events: List of scripted infrastructure events.
        stochastic_events: Optional stochastic event configuration.
        commitments: Reserved Instances and Savings Plans the simulation holds.
        marketplace_subscriptions: AWS Marketplace subscriptions (see
            :mod:`curgen.marketplace`).
        credits: Credits applied to eligible AWS charges (see
            :mod:`curgen.adjustments`).
        refunds: Refunds billed back against an account and product code (see
            :mod:`curgen.adjustments`).
        tax: Tax entries applied to the net charge base (see
            :mod:`curgen.adjustments`).
        discount: EDP or private-pricing discount off every service's public rate (see
            :mod:`curgen.discounts`).
        spot: Scenario-declared EC2 Spot pricing (discount off on-demand and optional
            daily variation). Required whenever a scenario launches Spot EC2 instances.
        demand: Demand curve applied to the metered attributes of every non-EC2 resource (see
            :mod:`curgen.demand`). On by default; ``demand: {enabled: false}`` restores flat
            quantities.
        support: AWS Support plan billed monthly on AWS charges (see
            :mod:`curgen.support`).
        baseline: Optional pre-existing resources at simulation start.
        tagging_policy: Optional tagging compliance configuration.
        cost_categories: AWS Cost Categories that label every CUR 2.0 line item (see
            :mod:`curgen.cost_categories`).
        output: Output format configuration.
    """

    model_config = ConfigDict(extra="forbid")

    scenario_name: str | None = Field(default=None, description="Scenario name")
    version: str | None = Field(default=None, description="Schema version")
    company: str = Field(..., description="Company identifier")
    simulation: SimulationConfig = Field(..., description="Simulation configuration")
    growth_curve: GrowthCurve | None = Field(default=None, description="Growth curve configuration")
    tech_mix: TechMix | None = Field(default=None, description="Service distribution ratios")
    seed: int = Field(..., description="Random seed for deterministic generation")
    scripted_events: list[ScriptedEvent] = Field(
        default_factory=list, description="List of scripted events"
    )
    stochastic_events: StochasticEventsConfig | None = Field(
        default=None, description="Stochastic event configuration"
    )
    commitments: list[CommitmentConfig] = Field(
        default_factory=list,
        description="Reserved Instances and Savings Plans the simulation holds",
    )
    marketplace_subscriptions: list[MarketplaceSubscriptionConfig] = Field(
        default_factory=list,
        description="AWS Marketplace subscriptions billed under the AWS Marketplace entity",
    )
    credits: list[CreditConfig] = Field(
        default_factory=list,
        description="Credits applied to eligible AWS usage and recurring-fee charges",
    )
    refunds: list[RefundConfig] = Field(
        default_factory=list,
        description="Refunds billed back against an account and product code",
    )
    tax: list[TaxConfig] = Field(
        default_factory=list,
        description="Tax entries applied to the net charge base per billing entity",
    )
    discount: DiscountConfig | None = Field(
        default=None,
        description="EDP or private-pricing discount applied to every service's public rate",
    )
    spot: SpotConfig | None = Field(
        default=None,
        description=(
            "Scenario-declared EC2 Spot pricing: discount off on-demand and optional daily "
            "price variation. Required for any Spot EC2 usage."
        ),
    )
    demand: DemandConfig = Field(
        default_factory=DemandConfig,
        description=(
            "Demand curve applied to the metered attributes of every non-EC2 resource: "
            "weekday/weekend, business hours, per-resource noise and autoscaling. On by "
            "default; set demand.enabled to false for flat quantities."
        ),
    )
    support: SupportConfig | None = Field(
        default=None,
        description="AWS Support plan billed monthly on the account's AWS charges",
    )
    baseline: BaselineConfig | None = Field(
        default=None, description="Pre-existing resources at simulation start"
    )
    traffic: TrafficConfig | None = Field(
        default=None, description="Declared inter-AZ and inter-region data transfer flows"
    )
    patterns: list[SchedulePattern] = Field(
        default_factory=list, description="Recurring schedule patterns"
    )
    anomalies: list[AnomalyDefinition] = Field(
        default_factory=list, description="Labeled cost anomalies for evaluation"
    )
    tagging_policy: TaggingPolicyConfig | None = Field(
        default=None, description="Tag-based allocation realism policy"
    )
    cost_categories: list[CostCategoryConfig] = Field(
        default_factory=list,
        description="AWS Cost Categories: ordered rules that label every CUR 2.0 line item",
    )
    output: OutputConfig = Field(
        default_factory=OutputConfig, description="Output format configuration"
    )

    @field_validator("scripted_events")
    @classmethod
    def validate_scripted_events_order(cls, v: list[ScriptedEvent]) -> list[ScriptedEvent]:
        """Validate that scripted events are in chronological order."""
        if len(v) > 1:
            for i in range(1, len(v)):
                if v[i].hour < v[i - 1].hour:
                    raise ValueError(
                        f"Scripted events must be in chronological order. "
                        f"Event at index {i} (hour={v[i].hour}) comes before "
                        f"event at index {i - 1} (hour={v[i - 1].hour})"
                    )
        return v

    @model_validator(mode="after")
    def validate_spot_pricing_declared(self) -> ScenarioConfig:
        """Require a ``spot:`` block whenever the scenario uses Spot EC2.

        CURGen has no published Spot price source, so a scenario that launches
        Spot without declaring its discount would otherwise have to invent a
        rate. Fail at load time with a message that names the Spot usage.
        """
        if self.spot is not None:
            return self
        uses: list[str] = []
        for event in self.scripted_events:
            if event.purchase_option == "spot":
                uses.append(f"scripted event at hour {event.hour} (action={event.action})")
        if self.baseline:
            for index, resource in enumerate(self.baseline.resources):
                if resource.purchase_option == "spot":
                    uses.append(f"baseline.resources[{index}]")
        for index, pattern in enumerate(self.patterns):
            for action in [*pattern.actions_on_start, *pattern.actions_on_end]:
                if action.purchase_option == "spot":
                    uses.append(f"patterns[{index}].{pattern.name}")
                    break
        for index, anomaly in enumerate(self.anomalies):
            for action in anomaly.events:
                if action.purchase_option == "spot":
                    uses.append(f"anomalies[{index}].{anomaly.name}")
                    break
        if uses:
            raise ValueError(
                "Scenario uses Spot EC2 without a top-level spot block. A scenario using "
                "Spot must declare its pricing, e.g. 'spot: {discount_percent: 65}', because "
                f"CURGen has no published Spot price source. Spot usage: {', '.join(uses)}."
            )
        return self

    @model_validator(mode="after")
    def validate_commitment_accounts(self) -> ScenarioConfig:
        """Reject a commitment that names an undeclared owner account.

        Fail at load time rather than when the director registers the
        commitment, so a typo points at the scenario file instead of surfacing
        mid-run.
        """
        declared = {account.id for account in self.simulation.accounts}
        for index, commitment in enumerate(self.commitments):
            owner = commitment.owner_account_id
            if owner is None or owner in declared:
                continue
            label = commitment.name or f"commitments[{index}]"
            raise ValueError(
                f"Commitment {label!r} (commitments[{index}]) has owner_account_id "
                f"{owner!r}, which is not a declared account id. Declared accounts: "
                f"{', '.join(sorted(declared))}."
            )
        return self

    @model_validator(mode="after")
    def validate_marketplace_subscriptions(self) -> ScenarioConfig:
        """Reject a Marketplace subscription that cannot bill as declared.

        Names must be unique (they identify the agreement), the account and region must be
        declared, and the subscription must start inside the run -- one that starts at or after
        the end would silently bill nothing.
        """
        regions_by_account = {account.id: account.regions for account in self.simulation.accounts}
        seen: set[str] = set()
        duration_hours = self.simulation.duration_hours
        for index, subscription in enumerate(self.marketplace_subscriptions):
            label = f"Marketplace subscription {subscription.name!r} (marketplace_subscriptions[{index}])"
            if subscription.name in seen:
                raise ValueError(f"{label} reuses a name; subscription names must be unique.")
            seen.add(subscription.name)
            account_id = subscription.account_id or self.simulation.accounts[0].id
            if account_id not in regions_by_account:
                raise ValueError(
                    f"{label} has account_id {account_id!r}, which is not a declared account id. "
                    f"Declared accounts: {', '.join(sorted(regions_by_account))}."
                )
            if subscription.region is not None and (
                subscription.region not in regions_by_account[account_id]
            ):
                raise ValueError(
                    f"{label} has region {subscription.region!r}, which account {account_id} "
                    f"does not declare. Its regions: {', '.join(regions_by_account[account_id])}."
                )
            if subscription.start_hour >= duration_hours:
                raise ValueError(
                    f"{label} starts at hour {subscription.start_hour}, at or after the "
                    f"simulation duration ({duration_hours} hours), so it would never bill."
                )
        return self

    @model_validator(mode="after")
    def validate_traffic(self) -> ScenarioConfig:
        """Reject a traffic flow that cannot bill as declared.

        Each flow selects two zonal groups, so its names must be unique, its
        account filters must be declared, and its start must fall inside the run.
        Both regions of an inter-region flow must be ones an account places
        resources in, which is each account's first region.
        An ``end_hour`` beyond the run is accepted and truncated by the run
        end, matching how recurring patterns may run off the end. The groups
        themselves are resolved at runtime, when the flow starts, because the
        estate can change before then.
        """
        if self.traffic is None:
            return self
        declared = {account.id for account in self.simulation.accounts}
        duration_hours = self.simulation.duration_hours
        seen: set[str] = set()
        flows: list[tuple[str, TrafficFlowConfig]] = [
            *((f"inter_az[{i}]", flow) for i, flow in enumerate(self.traffic.inter_az)),
            *((f"inter_region[{i}]", flow) for i, flow in enumerate(self.traffic.inter_region)),
        ]
        for path, flow in flows:
            label = f"Traffic flow {flow.name!r} (traffic.{path})"
            if flow.name is not None:
                if flow.name in seen:
                    raise ValueError(f"{label} reuses a name; flow names must be unique.")
                seen.add(flow.name)
            account_fields = (
                ("from_account_id", "to_account_id")
                if isinstance(flow, InterRegionTransferConfig)
                else ("account_id",)
            )
            for name in account_fields:
                account_id = getattr(flow, name)
                if account_id is not None and account_id not in declared:
                    raise ValueError(
                        f"{label} has {name} {account_id!r}, which is not a declared "
                        f"account id. Declared accounts: {', '.join(sorted(declared))}."
                    )
            if isinstance(flow, InterRegionTransferConfig):
                self._validate_flow_regions(label, flow)
            if flow.start_hour >= duration_hours:
                raise ValueError(
                    f"{label} starts at hour {flow.start_hour}, at or after the simulation "
                    f"duration ({duration_hours} hours), so it would never bill."
                )
            if flow.end_hour is not None and flow.end_hour <= flow.start_hour:
                raise ValueError(
                    f"{label} has end_hour {flow.end_hour}, which must be greater than "
                    f"start_hour {flow.start_hour}."
                )
        return self

    def _validate_flow_regions(self, label: str, flow: InterRegionTransferConfig) -> None:
        """Reject an inter-region flow with a side where nothing can be placed."""
        accounts = self.simulation.accounts
        for side, region, account_id in (
            ("from", flow.from_region, flow.from_account_id),
            ("to", flow.to_region, flow.to_account_id),
        ):
            placed = {a.regions[0] for a in accounts if account_id in (None, a.id)}
            if region not in placed:
                owner = "any account" if account_id is None else f"account {account_id}"
                raise ValueError(
                    f"{label} has {side}_region {region!r}, but {owner} places no resources "
                    "there: an account's resources sit in the first region it declares "
                    f"({', '.join(sorted(placed))})."
                )

    @model_validator(mode="after")
    def validate_adjustments(self) -> ScenarioConfig:
        """Reject a credit, refund or tax entry that cannot be billed as declared.

        Delegates to :func:`curgen.adjustments.resolve_adjustments`, the same
        resolver the renderers use, so a typo fails at load time with the same
        message the run would otherwise fail with.
        """
        resolve_adjustments(self)
        return self

    @model_validator(mode="after")
    def validate_support(self) -> ScenarioConfig:
        """Reject a support block that cannot bill as declared.

        Delegates to :func:`curgen.support.resolve_support`, the same resolver the
        renderers use, so an undeclared billing account fails at load time with the
        message the run would otherwise fail with.
        """
        resolve_support(self)
        return self

    @model_validator(mode="after")
    def validate_tagging_policy(self) -> ScenarioConfig:
        """Reject a tagging policy that cannot be applied as declared.

        Delegates to :func:`curgen.tagging.resolve_tagging_policy`, the same resolver
        the director and ground truth use, so a bad protected key, variant collision
        or activation gate fails at load time instead of mid-run.
        """
        resolve_tagging_policy(self)
        return self

    @model_validator(mode="after")
    def validate_cost_categories(self) -> ScenarioConfig:
        """Reject cost categories whose names or references do not resolve.

        Delegates to :func:`curgen.cost_categories.resolve_cost_categories`, the same
        resolver the CUR 2.0 renderer uses.
        """
        resolve_cost_categories(self)
        return self

    @model_validator(mode="after")
    def validate_discount(self) -> ScenarioConfig:
        """Reject a per-service discount keyed by something CURGen never bills for.

        ``discount.services`` overrides the default rate for one service, so its keys must be
        ``service`` values the generator actually emits. A typo would otherwise silently leave
        the service on the default rate. Marketplace is not a valid key: it is covered by
        ``include_marketplace``, because AWS's own discounts do not reach third-party spend.
        """
        if self.discount is None:
            return self
        valid = ", ".join(sorted(DISCOUNTABLE_SERVICES))
        for service in sorted(self.discount.services):
            if service in DISCOUNTABLE_SERVICES:
                continue
            raise ValueError(
                f"discount.services has key {service!r}, which is not a service CURGen bills "
                f"for. Valid services: {valid}. Marketplace charges are covered by "
                "include_marketplace, not by a services key."
            )
        return self

    @model_validator(mode="after")
    def validate_demand_overrides(self) -> ScenarioConfig:
        """Reject a demand override keyed by a resource type the demand process cannot vary.

        ``demand.overrides`` is keyed by ``Resource.resource_type``, and only the types with a
        metered attribute in their billing key have anything for a curve to move. A typo would
        otherwise silently do nothing, leaving the service on the default policy.
        """
        valid = ", ".join(sorted(DEMAND_VARIABLE_SERVICES))
        for resource_type in sorted(self.demand.overrides):
            if resource_type in DEMAND_VARIABLE_SERVICES:
                continue
            raise ValueError(
                f"demand.overrides has key {resource_type!r}, which is not a resource type the "
                f"demand process varies. Valid resource types: {valid}."
            )
        return self

    @model_validator(mode="after")
    def validate_scripted_events_within_duration(self) -> ScenarioConfig:
        """Reject hand-authored scripted events at or past the simulation end.

        An event at `hour >= duration_hours` is accepted by the per-field
        validators but the director's hour-tick loop never reaches that
        hour, so the event silently never fires. That's exactly the kind of
        misconfiguration this validator turns into a load-time error instead.

        Anomalies are checked here too. They are compiled into events only
        after this model is built (see `load_scenario`), and the compiler used
        to skip a past-the-end anomaly with a warning while
        `ground_truth/anomalies.json` still listed it -- an answer key pointing
        a detector at a cost change that never happens.
        `patterns` are still skipped rather than rejected: a recurring schedule
        is expected to run off the end.
        """
        duration_hours = self.simulation.duration_hours
        for i, event in enumerate(self.scripted_events):
            if event.hour >= duration_hours:
                raise ValueError(
                    f"Scripted event at index {i} (action={event.action!r}, "
                    f"hour={event.hour}) occurs at or after the simulation "
                    f"duration ({duration_hours} hours) and would never fire. "
                    "Reduce its hour or extend simulation.duration_hours."
                )
        for anomaly in self.anomalies:
            sim_hour = anomaly.day * 24 + anomaly.hour
            if sim_hour >= duration_hours:
                raise ValueError(
                    f"Anomaly {anomaly.name!r} (day={anomaly.day}, hour={anomaly.hour}, "
                    f"sim hour {sim_hour}) occurs at or after the simulation duration "
                    f"({duration_hours} hours) and would never fire, but would still be "
                    "listed in ground_truth/anomalies.json. Move it earlier or extend "
                    "simulation.duration_hours."
                )
        return self


def validation_messages(error: ValidationError) -> list[str]:
    """Return one ``field: problem`` line per problem in a Pydantic validation error."""
    messages: list[str] = []
    for problem in error.errors():
        location = ".".join(str(part) for part in problem.get("loc", []))
        message = problem.get("msg", str(problem))
        messages.append(f"{location}: {message}" if location else message)
    return messages


class ScenarioValidationError(Exception):
    """Raised when a scenario file fails validation.

    Attributes:
        path: Path to the scenario file that failed validation.
        errors: List of validation error messages.
    """

    def __init__(self, path: str, errors: list[str]) -> None:
        self.path = path
        self.errors = errors
        error_list = "\n  - ".join(errors)
        super().__init__(f"Scenario validation failed for '{path}':\n  - {error_list}")


def resolve_scenario_path(path: str) -> Path:
    """Resolve a scenario path to the YAML file to load.

    A relative ``scenarios/...`` path that does not exist in the working
    directory falls back to the example scenarios bundled with CURGen, so an
    installed CLI can run the documented examples from anywhere. An existing
    local file always wins over the bundled copy.

    Args:
        path: Path to the scenario YAML file.

    Returns:
        The path of the scenario file to load.

    Raises:
        ScenarioValidationError: If the path exists but is not a file.
        FileNotFoundError: If the scenario file does not exist.
    """
    file_path = Path(path)
    if not file_path.exists() and file_path.parts[:1] == ("scenarios",):
        bundled = data_root() / file_path
        if bundled.is_file():
            file_path = bundled
    if not file_path.exists():
        raise FileNotFoundError(f"Scenario file not found: {path}")
    if not file_path.is_file():
        raise ScenarioValidationError(path, [f"Path is not a file: {path}"])
    return file_path


def load_scenario(path: str) -> ScenarioConfig:
    """Load and validate a scenario YAML file.

    This function reads a YAML file from disk, parses it, and validates
    the contents against the ScenarioConfig Pydantic model. It provides
    clear, actionable error messages when validation fails.

    Args:
        path: Path to the scenario YAML file. A relative ``scenarios/...`` path
            that does not exist in the working directory falls back to the
            example scenarios bundled with CURGen, so an installed CLI can run
            the documented ``scenarios/...`` examples from anywhere.

    Returns:
        A validated ScenarioConfig instance.

    Raises:
        ScenarioValidationError: If the file cannot be read or fails validation.
        FileNotFoundError: If the scenario file does not exist.

    Example:
        >>> config = load_scenario("scenarios/teaching/cost_change_detection.yaml")
        >>> print(config.seed)
        42
    """
    file_path = resolve_scenario_path(path)

    try:
        with file_path.open("r", encoding="utf-8") as f:
            raw_data = yaml.safe_load(f)
    except yaml.YAMLError as e:
        raise ScenarioValidationError(path, [f"Invalid YAML syntax: {e}"]) from e

    if raw_data is None:
        raise ScenarioValidationError(path, ["Scenario file is empty"])

    if not isinstance(raw_data, dict):
        raise ScenarioValidationError(
            path, [f"Scenario must be a YAML mapping, got: {type(raw_data).__name__}"]
        )

    # Transform 'company' field if it's a dict with accounts/regions
    # to extract a company name string
    if "company" in raw_data and isinstance(raw_data["company"], dict):
        company_data = raw_data["company"]
        # Extract company name or use a default
        company_name = company_data.get("name", "Unknown Company")
        raw_data["company"] = company_name

        # If simulation doesn't have accounts, create them from company config
        if "simulation" in raw_data and isinstance(raw_data["simulation"], dict):
            sim = raw_data["simulation"]
            if "accounts" not in sim:
                # Get accounts from company config - can be int (count) or list (account objects)
                company_accounts = company_data.get("accounts", 1)
                regions = company_data.get("regions", ["us-east-1"])

                if isinstance(company_accounts, list):
                    # accounts is already a list of account objects - use directly
                    sim["accounts"] = company_accounts
                else:
                    # accounts is an int count - generate account objects
                    accounts = []
                    for i in range(company_accounts):
                        accounts.append(
                            {
                                "id": f"{100000000000 + i}",
                                "name": f"Account-{i + 1}",
                                "regions": regions,
                            }
                        )
                    sim["accounts"] = accounts

            # Convert duration_days to duration_hours if needed
            if "duration_days" in sim and "duration_hours" not in sim:
                sim["duration_hours"] = sim.pop("duration_days") * 24

    global _suppress_unknown_field_warnings
    previous_suppression = _suppress_unknown_field_warnings
    _suppress_unknown_field_warnings = True
    origins: dict[int, str] = {}
    try:
        try:
            config = ScenarioConfig.model_validate(raw_data)
        except ValidationError as e:
            raise ScenarioValidationError(path, validation_messages(e)) from e
        except Exception as e:
            raise ScenarioValidationError(path, [str(e)]) from e

        # Compile patterns and anomalies into scripted events
        if config.patterns or config.anomalies:
            from curgen.patterns import InvalidActionError, compile_anomalies, compile_patterns

            additional_events: list[ScriptedEvent] = []

            if config.patterns:
                for pattern in config.patterns:
                    try:
                        pattern_events = compile_patterns(
                            [pattern],
                            config.simulation.start_date,
                            config.simulation.duration_hours,
                        )
                    except InvalidActionError as e:
                        raise ScenarioValidationError(path, e.errors) from e
                    for event in pattern_events:
                        origins[id(event)] = f"pattern {pattern.name!r}"
                    additional_events.extend(pattern_events)

            if config.anomalies:
                try:
                    anomaly_events = compile_anomalies(
                        config.anomalies,
                        config.simulation.duration_hours,
                    )
                except InvalidActionError as e:
                    raise ScenarioValidationError(path, e.errors) from e
                for event in anomaly_events:
                    anomaly_index = event._anomaly_index
                    if anomaly_index is not None:
                        origins[id(event)] = f"anomaly {config.anomalies[anomaly_index].name!r}"
                additional_events.extend(anomaly_events)

            if additional_events:
                # Merge with existing scripted events and re-sort
                all_events = list(config.scripted_events) + additional_events
                all_events.sort(key=lambda e: e.hour)
                config.scripted_events = all_events
    finally:
        _suppress_unknown_field_warnings = previous_suppression

    from curgen.name_collisions import find_create_name_collisions

    collision_errors = find_create_name_collisions(config, origins)
    if collision_errors:
        raise ScenarioValidationError(path, collision_errors)

    return config
