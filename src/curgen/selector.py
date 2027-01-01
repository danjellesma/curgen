"""Resource selector for CURGen simulation.

This module provides functionality for selecting resources from the WorldState
based on various selector patterns. Selectors are used in scenario files to
target specific resources for actions like terminate, stop, or modify.
"""

import difflib
from collections.abc import Callable
from enum import Enum
from typing import Any

from curgen.models import (
    ECSServiceResource,
    ECSTaskResource,
    EKSNodeGroupResource,
    Resource,
    ResourceState,
)
from curgen.world import WorldState

# The full vocabulary of non-tag selector keys understood by
# `_matches_selector`. This is the single source of truth: `scenario.py`
# imports it (rather than duplicating the list) to validate selector strings
# at scenario-load time. Tag selectors use the separate "tag:<key>" prefix
# form and are not part of this set -- tag keys/values are arbitrary user
# data, not part of the selector vocabulary.
VALID_SELECTOR_KEYS: frozenset[str] = frozenset(
    {
        "instance_type",
        "operating_system",
        "tenancy",
        "capacity_reservation_id",
        "purchase_option",
        "state",
        "resource_type",
        # ELB
        "lb_type",
        "scheme",
        # EBS
        "volume_type",
        "ebs_state",
        # EBS snapshots
        "snapshot_id",
        "source_volume_id",
        "source_volume_name",
        "source_volume_deleted",
        "storage_tier",
        # Lambda
        "runtime",
        "memory_mb",
        "function_name",
        # DynamoDB
        "billing_mode",
        "table_class",
        "table_name",
        # EKS / ECS
        "cluster_name",
        "kubernetes_version",
        "nodegroup_name",
        "ami_type",
        "service_name",
        "launch_type",
        "task_definition",
        "ecs_state",
        "eks_state",
        # OpenSearch
        "domain_name",
        "engine_version",
        "opensearch_state",
        # Redshift
        "cluster_identifier",
        "node_type",
        "redshift_state",
        # RDS
        "db_instance_identifier",
        "db_instance_class",
        "engine",
        "storage_type",
        "multi_az",
        "rds_state",
        # Aurora
        "db_cluster_identifier",
        "instance_role",
        "aurora_state",
        # SQS
        "queue_name",
        "fifo_queue",
        "sqs_state",
        # SNS
        "topic_name",
        "fifo_topic",
        "sns_state",
        # NAT Gateway
        "nat_gateway_id",
        "vpc_id",
        "subnet_id",
        "connectivity_type",
        "nat_state",
        # Amazon VPC
        "address_status",
        "endpoint_service",
        "transit_gateway_id",
        "transit_gateway_name",
        # S3
        "bucket_name",
        "storage_class",
        "versioning_enabled",
        "s3_state",
        # CloudWatch Logs
        "log_group_name",
        "retention_days",
        "logs_state",
        # CloudWatch metrics, alarms and dashboards
        "metric_namespace",
        "alarm_name",
        "alarm_type",
        "dashboard_name",
        "cloudwatch_state",
        # CloudFront
        "distribution_id",
        "origin_domain",
        "price_class",
        "enabled",
        "cloudfront_state",
        # KMS
        "key_id",
        "alias",
        "key_spec",
        "key_usage",
        "kms_state",
        # API Gateway
        "api_id",
        "api_name",
        "api_type",
        "endpoint_type",
        "api_state",
        # Shared between KMS, API Gateway and Glue Data Catalogs
        "monthly_requests",
        # Secrets Manager
        "secret_name",
        "rotation_enabled",
        "kms_key_id",
        "secrets_state",
        # Amazon Bedrock
        "endpoint_name",
        "model_id",
        "provider",
        "tier",
        "bedrock_state",
        # Amazon SageMaker (endpoints also match endpoint_name above)
        "notebook_name",
        "job_name",
        "job_type",
        "sagemaker_state",
        # Shared between Athena capacity reservations and Glue jobs and crawlers
        "dpus",
        # Amazon Athena
        "workgroup_name",
        "workgroup_state",
        "reservation_name",
        "reservation_state",
        # AWS Glue (jobs also match job_name above)
        "job_state",
        "execution_class",
        "crawler_name",
        "crawler_state",
        "catalog_state",
    }
)

# Selector keys that look plausible but map to a different, correct key.
# Kept small and hand-curated -- difflib alone can't know that "service"
# means "filter by resource type" rather than a near-miss of "service_name".
_SELECTOR_KEY_ALIAS_HINTS: dict[str, str] = {
    "service": "resource_type",
}


def _suggest_selector_key(key: str) -> str | None:
    """Suggest the closest valid selector key to an unrecognized one."""
    hint = _SELECTOR_KEY_ALIAS_HINTS.get(key)
    if hint is not None:
        return hint
    matches = difflib.get_close_matches(key, sorted(VALID_SELECTOR_KEYS), n=1)
    return matches[0] if matches else None


def validate_selector_key(key: str) -> None:
    """Raise ValueError if `key` is not a recognized selector key.

    Tag selectors (``tag:<anything>``) are always valid regardless of the
    tag key/value, since tags are arbitrary user data. Every other key must
    be a member of `VALID_SELECTOR_KEYS`.
    """
    if key.startswith("tag:"):
        return
    if key in VALID_SELECTOR_KEYS:
        return
    suggestion = _suggest_selector_key(key)
    hint = f" Did you mean '{suggestion}'?" if suggestion else ""
    raise ValueError(
        f"Unknown selector key: '{key}'.{hint} Valid selector keys are: "
        f"{', '.join(sorted(VALID_SELECTOR_KEYS))}, or 'tag:<key>' to match a tag."
    )


def validate_selector_string(selector: str) -> None:
    """Raise ValueError if any key in a (possibly compound) selector string
    is unrecognized.

    Accepts the same formats as `select_resources`: ``None``/``"all"``
    (skipped), a single ``key=value``, or a comma-separated compound
    selector (``key1=value1,key2=value2``).
    """
    if selector is None or selector.lower() == "all":
        return
    for part in selector.split(","):
        key, _value = _parse_selector(part.strip())
        validate_selector_key(key)


def _parse_selector(selector: str) -> tuple[str, str]:
    """Parse a selector string into key and value components.

    Args:
        selector: A selector string in format "key=value" or "tag:key=value".

    Returns:
        A tuple of (key, value) from the selector.

    Raises:
        ValueError: If the selector format is invalid.
    """
    if "=" not in selector:
        raise ValueError(f"Invalid selector format: {selector}. Expected 'key=value'.")

    key, value = selector.split("=", 1)
    return key.strip(), value.strip()


def _ecs_cluster_name(cluster_arn: str) -> str:
    """Return the exact cluster name embedded in an ECS cluster ARN."""
    _prefix, marker, name = cluster_arn.partition("cluster/")
    return name if marker else ""


#: Selector keys that read something other than the field of the same name, by model.
_SELECTOR_GETTERS: dict[str, dict[type[Resource], Callable[[Any], object]]] = {
    "cluster_name": {
        ECSServiceResource: lambda r: _ecs_cluster_name(r.cluster_arn),
        ECSTaskResource: lambda r: _ecs_cluster_name(r.cluster_arn),
    },
    "ecs_state": {
        ECSServiceResource: lambda r: r.ecs_service_state,
        ECSTaskResource: lambda r: r.ecs_task_state,
    },
    "eks_state": {EKSNodeGroupResource: lambda r: r.nodegroup_state},
    "task_definition": {ECSTaskResource: lambda r: r.task_definition_arn},
}


def selector_applies_to(selector_key: str, model: type[Resource]) -> bool:
    """Return whether a non-tag selector key can match resources of a model.

    A key applies to every model that has a field of that name, plus the few in
    :data:`_SELECTOR_GETTERS`. The generated selector reference uses this too, so it
    lists exactly what :func:`_matches_selector` matches.
    """
    return selector_key in model.model_fields or model in _SELECTOR_GETTERS.get(selector_key, {})


def _matches_selector(resource: Resource, selector_key: str, selector_value: str) -> bool:
    """Check if a resource matches a selector key-value pair.

    Values compare as the text a scenario author writes: an enum by its value, a number by
    its digits, a boolean as ``true`` or ``false`` in any case, and an unset field as ``none``.

    Args:
        resource: The resource to check.
        selector_key: The selector key (e.g., "instance_type", "state", "tag:Name",
            "lb_type", "scheme", "resource_type").
        selector_value: The value to match against.

    Returns:
        True if the resource matches the selector, False otherwise, including when the
        key does not apply to the resource's type.

    Raises:
        ValueError: If `selector_key` is not a recognized selector key (see
            `VALID_SELECTOR_KEYS`) and is not a "tag:" selector.
    """
    if selector_key.startswith("tag:"):
        return resource.tags.get(selector_key.removeprefix("tag:")) == selector_value

    # A scenario's selectors are checked when it loads; this is for direct API callers.
    validate_selector_key(selector_key)
    model = type(resource)
    if not selector_applies_to(selector_key, model):
        return False
    getter = _SELECTOR_GETTERS.get(selector_key, {}).get(model)
    value = getter(resource) if getter is not None else getattr(resource, selector_key)
    if value is None or isinstance(value, bool):
        return str(value).lower() == selector_value.lower()
    return str(value.value if isinstance(value, Enum) else value) == selector_value


def select_resources(
    world_state: WorldState,
    selector: str | None,
    count: int,
    resource_type: type[Resource] | None = None,
) -> list[Resource]:
    """Select resources from world state based on a selector pattern.

    Selects up to 'count' active (non-terminated) resources that match the
    given selector. Resources are returned in deterministic order (sorted by ID).

    Args:
        world_state: The current world state containing all resources.
        selector: A selector string. Supported formats:
            - None or "all": Match all active resources
            - "instance_type=t3.micro": Match EC2 instances by instance type
            - "tag:Name=web-server": Match resources by tag key=value
            - "state=running": Match resources by state
        count: Maximum number of resources to return.
        resource_type: If given, only resources of this class are candidates.
            Applied *before* truncating to ``count``, so ``count`` picks among
            resources the caller can act on rather than among every match.

    Returns:
        A list of up to 'count' matching active resources, sorted by ID.

    Raises:
        ValueError: If the selector format is invalid, or if it uses an
            unrecognized selector key.
    """
    # Get all active (non-terminated) resources
    active_resources = [
        r
        for r in world_state.resources.values()
        if r.state != ResourceState.TERMINATED
        and (resource_type is None or isinstance(r, resource_type))
    ]

    # Apply selector filter
    if selector is None or selector.lower() == "all":
        matching = active_resources
    else:
        # Support compound selectors separated by commas (AND logic)
        selector_parts = selector.split(",")
        parsed_parts = [_parse_selector(part.strip()) for part in selector_parts]
        for key, _value in parsed_parts:
            validate_selector_key(key)
        matching = [
            r
            for r in active_resources
            if all(_matches_selector(r, key, value) for key, value in parsed_parts)
        ]

    # Sort by ID for deterministic ordering
    matching.sort(key=lambda r: r.id)

    # Return up to 'count' resources
    return matching[:count]
