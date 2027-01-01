"""Which scenario inputs each action, baseline service and waste type actually reads.

A scenario can carry input that the simulation never reads. Most of it is a
mistake (a misspelled key, or a field copied from another action) and a run that
silently drops it still exits 0 with a plausible but wrong bill. The tables in
this module are the single source of truth for what each path reads, so the
director can report every ignored field in the manifest and fail ``--strict``.

The tables are checked against the dispatcher source by
``tests/test_ignored_fields.py``; changing a read in
``director/core.py`` requires updating the matching table here.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from typing import Any

from curgen.scenario import (
    BASELINE_STATE_ANNOTATIONS,
    DemandConfig,
    ScenarioConfig,
    ScriptedEvent,
)

logger = logging.getLogger(__name__)

#: Fields the dispatcher reads for every scripted event before branching.
UNIVERSAL_EVENT_FIELDS: frozenset[str] = frozenset(
    {"hour", "action", "account_id", "availability_zone"}
)

#: Fields ``_initialize_baseline`` reads for every baseline resource.
BASELINE_COMMON_FIELDS: frozenset[str] = frozenset(
    {"service", "account_id", "count", "age_days", "tags", "availability_zone"}
)

#: Fields ``_initialize_baseline`` reads for every waste pattern.
WASTE_COMMON_FIELDS: frozenset[str] = frozenset({"type", "account_id", "count", "age_days", "tags"})

#: Fields each action reads, other than the universal fields above. Derived from
#: ``FluxDirector._execute_scripted_event`` and the selection helpers it calls.
ACTION_FIELDS: dict[str, frozenset[str]] = {
    "launch_instances": frozenset(
        ["count", "instance_type", "operating_system", "purchase_option", "tags", "tenancy"]
    ),
    "terminate_instances": frozenset(["count", "selector"]),
    "interrupt_spot_instances": frozenset(["count", "selector"]),
    "stop_instances": frozenset(["count", "selector"]),
    "start_instances": frozenset(["count", "selector"]),
    "modify_tags": frozenset(["count", "selector", "tags"]),
    "modify_instance_type": frozenset(["count", "new_instance_type", "selector"]),
    "create_capacity_reservations": frozenset(
        ["count", "instance_count", "instance_type", "operating_system", "tags", "tenancy"]
    ),
    "modify_capacity_reservations": frozenset(["count", "instance_count", "selector"]),
    "cancel_capacity_reservations": frozenset(["count", "selector"]),
    "create_load_balancers": frozenset(["count", "lb_type", "lcu_hours", "scheme", "tags"]),
    "delete_load_balancers": frozenset(["count", "selector"]),
    "update_load_balancers": frozenset(["count", "lcu_hours", "selector"]),
    "create_volumes": frozenset(["count", "iops", "size_gb", "tags", "throughput", "volume_type"]),
    "delete_volumes": frozenset(["count", "selector"]),
    "attach_volumes": frozenset(["count", "selector"]),
    "detach_volumes": frozenset(["count", "selector"]),
    "modify_volumes": frozenset(
        ["count", "iops", "new_size_gb", "selector", "size_gb", "throughput"]
    ),
    "create_snapshots": frozenset(
        ["changed_percent", "count", "full_size_gb", "selector", "stored_size_gb", "tags"]
    ),
    "archive_snapshots": frozenset(["count", "min_age_days", "selector"]),
    "restore_snapshots": frozenset(["count", "min_age_days", "restore_days", "selector"]),
    "delete_snapshots": frozenset(["count", "min_age_days", "selector"]),
    "create_functions": frozenset(
        [
            "avg_duration_ms",
            "count",
            "handler",
            "invocation_count",
            "invocations_per_hour",
            "memory_mb",
            "runtime",
            "tags",
            "timeout_seconds",
        ]
    ),
    "delete_functions": frozenset(["count", "selector"]),
    "invoke_functions": frozenset(
        [
            "avg_duration_ms",
            "count",
            "invocation_count",
            "invocations_per_hour",
            "selector",
        ]
    ),
    "create_tables": frozenset(
        ["billing_mode", "count", "rcu", "storage_gb", "table_class", "tags", "wcu"]
    ),
    "delete_tables": frozenset(["count", "selector"]),
    "update_table_capacity": frozenset(["count", "rcu", "selector", "wcu"]),
    "create_rds_instances": frozenset(
        [
            "allocated_storage",
            "count",
            "db_instance_class",
            "engine",
            "engine_version",
            "extended_support",
            "extended_support_tier",
            "iops",
            "multi_az",
            "storage_type",
            "tags",
        ]
    ),
    "delete_rds_instances": frozenset(["count", "selector"]),
    "stop_rds_instances": frozenset(["count", "selector"]),
    "start_rds_instances": frozenset(["count", "selector"]),
    "update_rds_extended_support": frozenset(
        ["count", "extended_support", "extended_support_tier", "selector"]
    ),
    "create_aurora_clusters": frozenset(
        [
            "average_acu",
            "backup_storage_gb",
            "count",
            "db_cluster_identifier",
            "db_instance_class",
            "engine",
            "monthly_io_requests",
            "reader_count",
            "storage_gb",
            "storage_type",
            "tags",
        ]
    ),
    "delete_aurora_clusters": frozenset(["count", "selector"]),
    "stop_aurora_clusters": frozenset(["count", "selector"]),
    "start_aurora_clusters": frozenset(["count", "selector"]),
    "update_aurora_clusters": frozenset(
        [
            "backup_storage_gb",
            "count",
            "monthly_io_requests",
            "selector",
            "storage_gb",
            "storage_type",
        ]
    ),
    "add_aurora_readers": frozenset(
        ["average_acu", "count", "db_instance_class", "reader_count", "selector", "tags"]
    ),
    "remove_aurora_readers": frozenset(["count", "reader_count", "selector"]),
    "update_aurora_instances": frozenset(["average_acu", "count", "selector"]),
    "create_eks_clusters": frozenset(
        ["cluster_name", "count", "extended_support", "kubernetes_version", "tags"]
    ),
    "delete_eks_clusters": frozenset(["count", "selector"]),
    "update_eks_cluster_extended_support": frozenset(["count", "extended_support", "selector"]),
    "create_eks_nodegroups": frozenset(
        [
            "ami_type",
            "cluster_name",
            "count",
            "desired_size",
            "disk_size",
            "instance_types",
            "max_size",
            "min_size",
            "nodegroup_name",
            "tags",
        ]
    ),
    "delete_eks_nodegroups": frozenset(["count", "selector"]),
    "scale_eks_nodegroups": frozenset(
        ["count", "desired_size", "max_size", "min_size", "selector"]
    ),
    "create_ecs_clusters": frozenset(["cluster_name", "count", "tags"]),
    "delete_ecs_clusters": frozenset(["count", "selector"]),
    "create_ecs_services": frozenset(
        [
            "cluster_name",
            "count",
            "cpu",
            "desired_size",
            "launch_type",
            "memory",
            "service_name",
            "tags",
            "task_definition",
        ]
    ),
    "delete_ecs_services": frozenset(["count", "selector"]),
    "update_ecs_services": frozenset(["count", "desired_size", "selector"]),
    "run_ecs_tasks": frozenset(
        [
            "cluster_name",
            "count",
            "cpu",
            "launch_type",
            "memory",
            "tags",
            "task_definition",
        ]
    ),
    "stop_ecs_tasks": frozenset(["count", "selector"]),
    "create_elasticache_clusters": frozenset(
        ["count", "engine", "engine_version", "node_type", "num_cache_nodes", "tags"]
    ),
    "delete_elasticache_clusters": frozenset(["count", "selector"]),
    "modify_elasticache_clusters": frozenset(["count", "node_type", "num_cache_nodes", "selector"]),
    "create_opensearch_domains": frozenset(
        [
            "count",
            "dedicated_master_count",
            "dedicated_master_enabled",
            "dedicated_master_type",
            "domain_name",
            "ebs_volume_size",
            "ebs_volume_type",
            "engine_version",
            "instance_count",
            "instance_type",
            "tags",
        ]
    ),
    "delete_opensearch_domains": frozenset(["count", "selector"]),
    "update_opensearch_domains": frozenset(
        [
            "count",
            "ebs_volume_size",
            "ebs_volume_type",
            "instance_count",
            "instance_type",
            "selector",
        ]
    ),
    "create_s3_buckets": frozenset(
        [
            "access_tiers",
            "bucket_name",
            "count",
            "data_transfer_gb",
            "encryption_enabled",
            "object_count",
            "retrieval_gb",
            "retrieval_speed",
            "storage_class",
            "storage_gb",
            "tags",
            "versioning_enabled",
        ]
    ),
    "delete_s3_buckets": frozenset(["count", "selector"]),
    "update_s3_bucket_storage": frozenset(
        ["count", "object_count", "selector", "storage_class", "storage_gb"]
    ),
    "update_s3_bucket_access": frozenset(
        ["access_tiers", "count", "retrieval_gb", "retrieval_speed", "selector"]
    ),
    "transition_s3_buckets": frozenset(["count", "selector", "storage_class"]),
    "create_sqs_queues": frozenset(
        [
            "count",
            "fifo_queue",
            "message_retention_seconds",
            "monthly_requests",
            "queue_name",
            "tags",
            "visibility_timeout",
        ]
    ),
    "delete_sqs_queues": frozenset(["count", "selector"]),
    "update_sqs_queues": frozenset(["count", "monthly_requests", "selector"]),
    "create_sns_topics": frozenset(
        ["count", "fifo_topic", "monthly_notifications", "tags", "topic_name"]
    ),
    "delete_sns_topics": frozenset(["count", "selector"]),
    "update_sns_topics": frozenset(["count", "monthly_notifications", "selector"]),
    "create_nat_gateways": frozenset(
        [
            "allocation_id",
            "connectivity_type",
            "count",
            "data_transfer_gb",
            "subnet_id",
            "tags",
        ]
    ),
    "delete_nat_gateways": frozenset(["count", "selector"]),
    "update_nat_gateways": frozenset(["count", "data_transfer_gb", "selector"]),
    "create_public_ipv4_addresses": frozenset(["address_status", "count", "tags"]),
    "delete_public_ipv4_addresses": frozenset(["count", "selector"]),
    "update_public_ipv4_addresses": frozenset(["address_status", "count", "selector"]),
    "create_vpc_endpoints": frozenset(
        ["availability_zone_count", "count", "endpoint_service", "gb_per_hour", "tags", "vpc_id"]
    ),
    "delete_vpc_endpoints": frozenset(["count", "selector"]),
    "update_vpc_endpoints": frozenset(
        ["availability_zone_count", "count", "gb_per_hour", "selector"]
    ),
    "create_transit_gateways": frozenset(["count", "tags", "transit_gateway_name"]),
    "delete_transit_gateways": frozenset(["count", "selector"]),
    "create_transit_gateway_attachments": frozenset(
        ["count", "gb_per_hour", "tags", "transit_gateway_name", "vpc_id"]
    ),
    "delete_transit_gateway_attachments": frozenset(["count", "selector"]),
    "update_transit_gateway_attachments": frozenset(["count", "gb_per_hour", "selector"]),
    "create_log_groups": frozenset(
        [
            "count",
            "ingested_bytes_per_month",
            "log_group_name",
            "retention_days",
            "stored_bytes",
            "tags",
        ]
    ),
    "delete_log_groups": frozenset(["count", "selector"]),
    "update_log_group_retention": frozenset(["count", "retention_days", "selector"]),
    "create_cloudwatch_metrics": frozenset(
        [
            "count",
            "metric_count",
            "metric_namespace",
            "monthly_metrics_requested",
            "monthly_requests",
            "tags",
        ]
    ),
    "update_cloudwatch_metrics": frozenset(
        ["count", "metric_count", "monthly_metrics_requested", "monthly_requests", "selector"]
    ),
    "delete_cloudwatch_metrics": frozenset(["count", "selector"]),
    "create_cloudwatch_alarms": frozenset(
        ["alarm_name", "alarm_type", "count", "metric_count", "tags"]
    ),
    "update_cloudwatch_alarms": frozenset(["alarm_type", "count", "metric_count", "selector"]),
    "delete_cloudwatch_alarms": frozenset(["count", "selector"]),
    "create_cloudwatch_dashboards": frozenset(["count", "dashboard_name", "metric_count", "tags"]),
    "update_cloudwatch_dashboards": frozenset(["count", "metric_count", "selector"]),
    "delete_cloudwatch_dashboards": frozenset(["count", "selector"]),
    "create_api_gateways": frozenset(
        [
            "api_name",
            "api_type",
            "count",
            "endpoint_type",
            "monthly_requests",
            "tags",
        ]
    ),
    "delete_api_gateways": frozenset(["count", "selector"]),
    "update_api_gateways": frozenset(["count", "monthly_requests", "selector"]),
    "create_cloudfront_distributions": frozenset(
        [
            "count",
            "data_transfer_gb",
            "monthly_requests",
            "origin_domain",
            "price_class",
            "tags",
        ]
    ),
    "delete_cloudfront_distributions": frozenset(["count", "selector"]),
    "disable_cloudfront_distributions": frozenset(["count", "selector"]),
    "create_secrets": frozenset(
        [
            "count",
            "monthly_api_calls",
            "rotation_enabled",
            "secret_name",
            "tags",
        ]
    ),
    "delete_secrets": frozenset(["count", "selector"]),
    "update_secrets": frozenset(["count", "monthly_api_calls", "rotation_enabled", "selector"]),
    "create_kms_keys": frozenset(
        ["count", "key_manager", "key_spec", "key_usage", "monthly_requests", "tags"]
    ),
    "delete_kms_keys": frozenset(["count", "pending_window_days", "selector"]),
    "cancel_kms_key_deletions": frozenset(["count", "selector"]),
    "create_bedrock_endpoints": frozenset(
        [
            "count",
            "endpoint_name",
            "hourly_cache_read_tokens",
            "hourly_cache_write_tokens",
            "hourly_input_tokens",
            "hourly_output_tokens",
            "iam_principal",
            "model",
            "model_id",
            "provider",
            "tags",
            "tier",
        ]
    ),
    "delete_bedrock_endpoints": frozenset(["count", "selector"]),
    "update_bedrock_endpoints": frozenset(
        [
            "count",
            "hourly_cache_read_tokens",
            "hourly_cache_write_tokens",
            "hourly_input_tokens",
            "hourly_output_tokens",
            "iam_principal",
            "model",
            "model_id",
            "provider",
            "selector",
            "tier",
        ]
    ),
    "create_redshift_clusters": frozenset(["count", "node_type", "number_of_nodes", "tags"]),
    "delete_redshift_clusters": frozenset(["count", "selector"]),
    "pause_redshift_clusters": frozenset(["count", "selector"]),
    "resume_redshift_clusters": frozenset(["count", "selector"]),
    "create_sagemaker_endpoints": frozenset(
        ["count", "endpoint_name", "instance_count", "instance_type", "tags"]
    ),
    "delete_sagemaker_endpoints": frozenset(["count", "selector"]),
    "update_sagemaker_endpoints": frozenset(
        ["count", "instance_count", "instance_type", "selector"]
    ),
    "create_sagemaker_notebooks": frozenset(["count", "instance_type", "notebook_name", "tags"]),
    "delete_sagemaker_notebooks": frozenset(["count", "selector"]),
    "stop_sagemaker_notebooks": frozenset(["count", "selector"]),
    "start_sagemaker_notebooks": frozenset(["count", "selector"]),
    "update_sagemaker_notebooks": frozenset(["count", "instance_type", "selector"]),
    "create_sagemaker_jobs": frozenset(
        [
            "count",
            "duration_hours",
            "instance_count",
            "instance_type",
            "job_name",
            "job_type",
            "tags",
        ]
    ),
    "stop_sagemaker_jobs": frozenset(["count", "selector"]),
    "create_athena_workgroups": frozenset(
        ["count", "monthly_tb_scanned", "tags", "workgroup_name"]
    ),
    "delete_athena_workgroups": frozenset(["count", "selector"]),
    "update_athena_workgroups": frozenset(["count", "monthly_tb_scanned", "selector"]),
    "create_athena_capacity_reservations": frozenset(["count", "dpus", "reservation_name", "tags"]),
    "delete_athena_capacity_reservations": frozenset(["count", "selector"]),
    "update_athena_capacity_reservations": frozenset(["count", "dpus", "selector"]),
    "create_glue_jobs": frozenset(
        [
            "count",
            "execution_class",
            "job_name",
            "tags",
            "dpus",
            "run_every_hours",
            "run_minutes",
            "start_hour_utc",
        ]
    ),
    "delete_glue_jobs": frozenset(["count", "selector"]),
    "update_glue_jobs": frozenset(
        [
            "count",
            "execution_class",
            "selector",
            "dpus",
            "run_every_hours",
            "run_minutes",
            "start_hour_utc",
        ]
    ),
    "create_glue_crawlers": frozenset(
        [
            "count",
            "crawler_name",
            "tags",
            "dpus",
            "run_every_hours",
            "run_minutes",
            "start_hour_utc",
        ]
    ),
    "delete_glue_crawlers": frozenset(["count", "selector"]),
    "update_glue_crawlers": frozenset(
        ["count", "selector", "dpus", "run_every_hours", "run_minutes", "start_hour_utc"]
    ),
    "create_glue_catalogs": frozenset(["monthly_requests", "stored_objects", "tags"]),
    "delete_glue_catalogs": frozenset(["count", "selector"]),
    "update_glue_catalogs": frozenset(["count", "monthly_requests", "selector", "stored_objects"]),
    "purchase_reserved_instance": frozenset(
        [
            "count",
            "deployment_option",
            "discount_rate",
            "duration_hours",
            "effective_rate",
            "engine",
            "instance_type",
            "name",
            "offering_class",
            "operating_system",
            "payment_option",
            "region",
            "scope",
            "service",
            "sharing_enabled",
            "tags",
            "tenancy",
            "term",
        ]
    ),
    "purchase_savings_plan": frozenset(
        [
            "discount_rate",
            "duration_hours",
            "effective_rate",
            "hourly_commitment",
            "instance_type_family",
            "name",
            "offering_type",
            "payment_option",
            "region",
            "sharing_enabled",
            "tags",
            "term",
        ]
    ),
    "exchange_reservation": frozenset(
        [
            "discount_rate",
            "effective_rate",
            "instance_type",
            "name",
            "operating_system",
            "payment_option",
            "scope",
            "source_commitments",
            "tags",
            "tenancy",
        ]
    ),
    "expire_commitment": frozenset(["commitment_id", "name"]),
}

#: Update actions that change only what the event sets, so an event that sets none of
#: its fields does nothing. Updates with a default (``update_s3_bucket_storage``,
#: ``update_log_group_retention``, ``invoke_functions``) are not listed, and
#: ``modify_instance_type`` reports its own missing field.
NO_DEFAULT_UPDATE_ACTIONS: frozenset[str] = frozenset(
    {
        "modify_capacity_reservations",
        "modify_elasticache_clusters",
        "modify_tags",
        "modify_volumes",
        "scale_eks_nodegroups",
        "update_api_gateways",
        "update_athena_capacity_reservations",
        "update_athena_workgroups",
        "update_aurora_clusters",
        "update_aurora_instances",
        "update_bedrock_endpoints",
        "update_cloudwatch_alarms",
        "update_cloudwatch_dashboards",
        "update_cloudwatch_metrics",
        "update_ecs_services",
        "update_eks_cluster_extended_support",
        "update_glue_catalogs",
        "update_glue_crawlers",
        "update_glue_jobs",
        "update_load_balancers",
        "update_nat_gateways",
        "update_opensearch_domains",
        "update_rds_extended_support",
        "update_s3_bucket_access",
        "update_sagemaker_endpoints",
        "update_sagemaker_notebooks",
        "update_secrets",
        "update_sns_topics",
        "update_sqs_queues",
        "update_table_capacity",
        "update_public_ipv4_addresses",
        "update_transit_gateway_attachments",
        "update_vpc_endpoints",
    }
)

#: Fields each baseline service reads, other than the common fields above.
BASELINE_SERVICE_FIELDS: dict[str, frozenset[str]] = {
    "ec2": frozenset(["instance_type", "operating_system", "purchase_option", "state", "tenancy"]),
    "capacity_reservation": frozenset(
        ["instance_count", "instance_type", "operating_system", "tenancy"]
    ),
    "ebs": frozenset(["iops", "size_gb", "throughput", "volume_type"]),
    "ebs_snapshot": frozenset(
        [
            "changed_percent",
            "full_size_gb",
            "source_volume_name",
            "storage_tier",
            "stored_size_gb",
        ]
    ),
    "elb": frozenset(["lb_type", "lcu_hours", "scheme"]),
    "lambda": frozenset(
        [
            "avg_duration_ms",
            "handler",
            "invocations_per_hour",
            "memory_mb",
            "runtime",
            "timeout_seconds",
        ]
    ),
    "dynamodb": frozenset(
        [
            "billing_mode",
            "read_capacity_units",
            "storage_gb",
            "storage_gb_ddb",
            "table_class",
            "write_capacity_units",
        ]
    ),
    "rds": frozenset(
        [
            "allocated_storage",
            "db_instance_class",
            "engine",
            "engine_version",
            "extended_support",
            "extended_support_tier",
            "iops",
            "multi_az",
            "state",
            "storage_type",
        ]
    ),
    "elasticache": frozenset(["engine", "node_type", "num_cache_nodes"]),
    "s3": frozenset(
        [
            "access_tiers",
            "bucket_name",
            "data_transfer_gb",
            "object_count",
            "retrieval_gb",
            "retrieval_speed",
            "storage_class",
            "storage_gb",
        ]
    ),
    "sagemaker_endpoint": frozenset(["instance_count", "instance_type"]),
    "sagemaker_notebook": frozenset(["instance_type", "state"]),
}

#: Fields each waste type reads, other than the common fields above.
WASTE_TYPE_FIELDS: dict[str, frozenset[str]] = {
    "stopped_instances": frozenset(["instance_type"]),
    "unattached_ebs": frozenset(["size_gb", "volume_type"]),
    "orphaned_snapshots": frozenset(["size_gb"]),
    "unused_alb": frozenset(["lb_type"]),
    "idle_rds": frozenset(["db_instance_class", "engine"]),
    "idle_sagemaker_endpoint": frozenset(["instance_type"]),
    "forgotten_sagemaker_notebook": frozenset(["instance_type"]),
    "idle_public_ipv4": frozenset(),
}


def missing_update_fields(event: ScriptedEvent) -> list[str]:
    """Fields an update event could set, when it sets none of them; otherwise empty."""
    if event.action not in NO_DEFAULT_UPDATE_ACTIONS:
        return []
    fields = sorted(ACTION_FIELDS[event.action] - {"count", "selector"})
    if any(getattr(event, field) not in (None, {}) for field in fields):
        return []
    return fields


def _ignored_business_hours(demand: DemandConfig) -> Iterator[tuple[str, str]]:
    """Yield ``(label, location)`` for each ``business_hours_utc`` the curve never reads.

    Only the ``none`` cadence reads the window. The account's window still counts as read
    under ``business`` when an override switches its type to ``none`` without setting a
    window of its own. A disabled block is off on purpose, so nothing in it is reported.
    """
    if not demand.enabled:
        return
    profile = demand.cadence.profile
    if "business_hours_utc" in demand.model_fields_set:
        inherited = any(
            override.cadence == "none" and override.business_hours_utc is None
            for override in demand.overrides.values()
        )
        if profile == "business" and not inherited:
            yield "demand", "demand"
    for resource_type, override in demand.overrides.items():
        if override.business_hours_utc is None:
            continue
        if (override.cadence or profile) == "business":
            yield f"demand.overrides.{resource_type}", f"demand.overrides.{resource_type}"


def _iter_ignored_fields(
    scenario: ScenarioConfig,
) -> Iterator[tuple[str, str, dict[str, str]]]:
    """Yield ``(kind, label, entry)`` for every ignored field, in scenario order.

    ``kind`` is a human-readable category (``"scripted event"``, ``"baseline
    service"``, ``"waste type"``, ``"scenario section"`` or ``"demand setting"``) and
    ``label`` is the action, service, waste type or section that ignores it. ``entry`` is the
    manifest shape, ``{"location": ..., "field": ...}``.
    """
    if scenario.growth_curve is not None:
        yield (
            "scenario section",
            "growth_curve",
            {"location": "scenario", "field": "growth_curve"},
        )
    if scenario.tech_mix is not None:
        yield (
            "scenario section",
            "tech_mix",
            {"location": "scenario", "field": "tech_mix"},
        )

    for label, location in _ignored_business_hours(scenario.demand):
        yield (
            "demand setting",
            label,
            {"location": location, "field": "business_hours_utc"},
        )

    # Patterns and anomalies are merged into this list, so an index would not match the
    # user's file; the hour and action do.
    for event in scenario.scripted_events:
        location = f"scripted event at hour {event.hour} ({event.action})"
        extras: dict[str, Any] = event.model_extra or {}
        for key in extras:
            yield (
                "scripted event",
                event.action,
                {"location": location, "field": key},
            )
        allowed = UNIVERSAL_EVENT_FIELDS | ACTION_FIELDS.get(event.action, frozenset())
        for field in type(event).model_fields:
            if field in extras or field not in event.model_fields_set or field in allowed:
                continue
            if getattr(event, field, None) is None:
                continue
            yield (
                "scripted event",
                event.action,
                {"location": location, "field": field},
            )

    if scenario.baseline is None:
        return

    for index, resource in enumerate(scenario.baseline.resources):
        location = f"baseline.resources[{index}]"
        allowed = BASELINE_COMMON_FIELDS | BASELINE_SERVICE_FIELDS.get(
            resource.service, frozenset()
        )
        for field in type(resource).model_fields:
            if field not in resource.model_fields_set:
                continue
            if field == "state":
                # running/active/available/in-use are harmless annotations on any
                # service; stopped is only real where the service reads it.
                if resource.state in BASELINE_STATE_ANNOTATIONS:
                    continue
                if resource.state == "stopped" and "state" in allowed:
                    continue
            elif field in allowed or getattr(resource, field, None) is None:
                continue
            yield (
                "baseline service",
                resource.service,
                {"location": location, "field": field},
            )

    for index, waste in enumerate(scenario.baseline.waste):
        location = f"baseline.waste[{index}]"
        allowed = WASTE_COMMON_FIELDS | WASTE_TYPE_FIELDS.get(waste.type, frozenset())
        for field in type(waste).model_fields:
            if field not in waste.model_fields_set or field in allowed:
                continue
            if getattr(waste, field, None) is None:
                continue
            yield (
                "waste type",
                waste.type,
                {"location": location, "field": field},
            )


def collect_ignored_fields(scenario: ScenarioConfig) -> list[dict[str, str]]:
    """Return the manifest's ``ignored_fields`` list for a scenario."""
    return [entry for _, _, entry in _iter_ignored_fields(scenario)]


def log_ignored_field_warnings(scenario: ScenarioConfig) -> None:
    """Log one warning per distinct ``(kind, action or service, field)``.

    A pattern can expand into hundreds of events carrying the same ignored
    field, so logging per event would flood stderr. The manifest still records
    every location.
    """
    seen: set[tuple[str, str, str]] = set()
    for kind, label, entry in _iter_ignored_fields(scenario):
        key = (kind, label, entry["field"])
        if key in seen:
            continue
        seen.add(key)
        if kind == "scenario section":
            logger.warning(
                "Scenario section %r is parsed but never used; its settings are ignored "
                "(location: %s)",
                entry["field"],
                entry["location"],
            )
        elif kind == "demand setting":
            logger.warning(
                "Ignored field %r (location: %s): the 'business' cadence does not read it. "
                "Set the cadence to 'none' to use it, or set demand.cadence.hours and "
                "demand.cadence.timezone instead",
                entry["field"],
                entry["location"],
            )
        else:
            logger.warning(
                "Ignored field %r on %s %s (location: %s): this field is never read",
                entry["field"],
                kind,
                label,
                entry["location"],
            )
