"""Resource selector for CURGen simulation.

This module provides functionality for selecting resources from the WorldState
based on various selector patterns. Selectors are used in scenario files to
target specific resources for actions like terminate, stop, or modify.
"""

import difflib

from curgen.models import (
    APIGatewayResource,
    BedrockResource,
    CapacityReservationResource,
    CloudFrontDistributionResource,
    CloudWatchLogsResource,
    DynamoDBResource,
    EBSResource,
    EC2Resource,
    ECSClusterResource,
    ECSServiceResource,
    ECSTaskResource,
    EKSClusterResource,
    EKSNodeGroupResource,
    ELBResource,
    KMSKeyResource,
    LambdaResource,
    NATGatewayResource,
    OpenSearchResource,
    RDSResource,
    RedshiftResource,
    Resource,
    ResourceState,
    S3BucketResource,
    SecretsManagerResource,
    SNSTopicResource,
    SQSQueueResource,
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
        # S3
        "bucket_name",
        "storage_class",
        "versioning_enabled",
        "s3_state",
        # CloudWatch Logs
        "log_group_name",
        "retention_days",
        "logs_state",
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
        # Shared between KMS and API Gateway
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


def _matches_selector(resource: Resource, selector_key: str, selector_value: str) -> bool:
    """Check if a resource matches a selector key-value pair.

    Args:
        resource: The resource to check.
        selector_key: The selector key (e.g., "instance_type", "state", "tag:Name",
            "lb_type", "scheme", "resource_type").
        selector_value: The value to match against.

    Returns:
        True if the resource matches the selector, False otherwise.

    Raises:
        ValueError: If `selector_key` is not a recognized selector key (see
            `VALID_SELECTOR_KEYS`) and is not a "tag:" selector.
    """
    if selector_key == "instance_type":
        if isinstance(resource, (EC2Resource, CapacityReservationResource)):
            return resource.instance_type == selector_value
        return False

    if selector_key == "operating_system":
        if isinstance(resource, (EC2Resource, CapacityReservationResource)):
            return resource.operating_system == selector_value
        return False

    if selector_key == "tenancy":
        if isinstance(resource, EC2Resource):
            return resource.tenancy == selector_value
        return False

    if selector_key == "capacity_reservation_id":
        if isinstance(resource, CapacityReservationResource):
            return resource.capacity_reservation_id == selector_value
        return False

    if selector_key == "purchase_option":
        if isinstance(resource, EC2Resource):
            return resource.purchase_option == selector_value
        return False

    if selector_key == "state":
        return resource.state.value == selector_value

    if selector_key.startswith("tag:"):
        tag_key = selector_key[4:]  # Remove "tag:" prefix
        return resource.tags.get(tag_key) == selector_value

    if selector_key == "resource_type":
        return resource.resource_type == selector_value

    # ELB-specific selectors
    if selector_key == "lb_type":
        if isinstance(resource, ELBResource):
            return resource.lb_type == selector_value
        return False

    if selector_key == "scheme":
        if isinstance(resource, ELBResource):
            return resource.scheme == selector_value
        return False

    # EBS-specific selectors
    if selector_key == "volume_type":
        if isinstance(resource, EBSResource):
            return resource.volume_type == selector_value
        return False

    if selector_key == "ebs_state":
        if isinstance(resource, EBSResource):
            return resource.ebs_state.value == selector_value
        return False

    # Lambda-specific selectors
    if selector_key == "runtime":
        if isinstance(resource, LambdaResource):
            return resource.runtime == selector_value
        return False

    if selector_key == "memory_mb":
        if isinstance(resource, LambdaResource):
            return str(resource.memory_mb) == selector_value
        return False

    if selector_key == "function_name":
        if isinstance(resource, LambdaResource):
            return resource.function_name == selector_value
        return False

    # DynamoDB-specific selectors
    if selector_key == "billing_mode":
        if isinstance(resource, DynamoDBResource):
            return resource.billing_mode.value == selector_value
        return False

    if selector_key == "table_class":
        if isinstance(resource, DynamoDBResource):
            return resource.table_class.value == selector_value
        return False

    if selector_key == "table_name":
        if isinstance(resource, DynamoDBResource):
            return resource.table_name == selector_value
        return False

    # EKS-specific selectors
    if selector_key == "cluster_name":
        if isinstance(resource, EKSClusterResource):
            return resource.cluster_name == selector_value
        if isinstance(resource, EKSNodeGroupResource):
            return resource.cluster_name == selector_value
        if isinstance(resource, ECSClusterResource):
            return resource.cluster_name == selector_value
        if isinstance(resource, ECSServiceResource | ECSTaskResource):
            return _ecs_cluster_name(resource.cluster_arn) == selector_value
        return False

    if selector_key == "kubernetes_version":
        if isinstance(resource, EKSClusterResource):
            return resource.kubernetes_version == selector_value
        return False

    if selector_key == "nodegroup_name":
        if isinstance(resource, EKSNodeGroupResource):
            return resource.nodegroup_name == selector_value
        return False

    if selector_key == "ami_type":
        if isinstance(resource, EKSNodeGroupResource):
            return resource.ami_type == selector_value
        return False

    # ECS-specific selectors
    if selector_key == "service_name":
        if isinstance(resource, ECSServiceResource):
            return resource.service_name == selector_value
        return False

    if selector_key == "launch_type":
        if isinstance(resource, ECSServiceResource):
            return resource.launch_type.value == selector_value
        if isinstance(resource, ECSTaskResource):
            return resource.launch_type.value == selector_value
        return False

    if selector_key == "task_definition":
        if isinstance(resource, ECSServiceResource):
            return resource.task_definition == selector_value
        if isinstance(resource, ECSTaskResource):
            return resource.task_definition_arn == selector_value
        return False

    if selector_key == "ecs_state":
        if isinstance(resource, ECSClusterResource):
            return resource.ecs_state.value == selector_value
        if isinstance(resource, ECSServiceResource):
            return resource.ecs_service_state.value == selector_value
        if isinstance(resource, ECSTaskResource):
            return resource.ecs_task_state.value == selector_value
        return False

    if selector_key == "eks_state":
        if isinstance(resource, EKSClusterResource):
            return resource.eks_state.value == selector_value
        if isinstance(resource, EKSNodeGroupResource):
            return resource.nodegroup_state.value == selector_value
        return False

    # OpenSearch-specific selectors
    if selector_key == "domain_name":
        if isinstance(resource, OpenSearchResource):
            return resource.domain_name == selector_value
        return False

    if selector_key == "engine_version":
        if isinstance(resource, OpenSearchResource):
            return resource.engine_version == selector_value
        return False

    if selector_key == "opensearch_state":
        if isinstance(resource, OpenSearchResource):
            return resource.opensearch_state.value == selector_value
        return False

    # Redshift-specific selectors
    if selector_key == "cluster_identifier":
        if isinstance(resource, RedshiftResource):
            return resource.cluster_identifier == selector_value
        return False

    if selector_key == "node_type":
        if isinstance(resource, RedshiftResource):
            return resource.node_type == selector_value
        return False

    if selector_key == "redshift_state":
        if isinstance(resource, RedshiftResource):
            return resource.redshift_state.value == selector_value
        return False

    # RDS-specific selectors
    if selector_key == "db_instance_identifier":
        if isinstance(resource, RDSResource):
            return resource.db_instance_identifier == selector_value
        return False

    if selector_key == "db_instance_class":
        if isinstance(resource, RDSResource):
            return resource.db_instance_class == selector_value
        return False

    if selector_key == "engine":
        if isinstance(resource, RDSResource):
            return resource.engine == selector_value
        return False

    if selector_key == "storage_type":
        if isinstance(resource, RDSResource):
            return resource.storage_type == selector_value
        return False

    if selector_key == "multi_az":
        if isinstance(resource, RDSResource):
            return str(resource.multi_az).lower() == selector_value.lower()
        return False

    if selector_key == "rds_state":
        if isinstance(resource, RDSResource):
            return resource.rds_state.value == selector_value
        return False

    # SQS-specific selectors
    if selector_key == "queue_name":
        if isinstance(resource, SQSQueueResource):
            return resource.queue_name == selector_value
        return False

    if selector_key == "fifo_queue":
        if isinstance(resource, SQSQueueResource):
            return str(resource.fifo_queue).lower() == selector_value.lower()
        return False

    if selector_key == "sqs_state":
        if isinstance(resource, SQSQueueResource):
            return resource.sqs_state.value == selector_value
        return False

    # SNS-specific selectors
    if selector_key == "topic_name":
        if isinstance(resource, SNSTopicResource):
            return resource.topic_name == selector_value
        return False

    if selector_key == "fifo_topic":
        if isinstance(resource, SNSTopicResource):
            return str(resource.fifo_topic).lower() == selector_value.lower()
        return False

    if selector_key == "sns_state":
        if isinstance(resource, SNSTopicResource):
            return resource.sns_state.value == selector_value
        return False

    # NAT Gateway-specific selectors
    if selector_key == "nat_gateway_id":
        if isinstance(resource, NATGatewayResource):
            return resource.nat_gateway_id == selector_value
        return False

    if selector_key == "vpc_id":
        if isinstance(resource, NATGatewayResource):
            return resource.vpc_id == selector_value
        return False

    if selector_key == "subnet_id":
        if isinstance(resource, NATGatewayResource):
            return resource.subnet_id == selector_value
        return False

    if selector_key == "connectivity_type":
        if isinstance(resource, NATGatewayResource):
            return resource.connectivity_type == selector_value
        return False

    if selector_key == "nat_state":
        if isinstance(resource, NATGatewayResource):
            return resource.nat_state.value == selector_value
        return False

    # S3-specific selectors
    if selector_key == "bucket_name":
        if isinstance(resource, S3BucketResource):
            return resource.bucket_name == selector_value
        return False

    if selector_key == "storage_class":
        if isinstance(resource, S3BucketResource):
            return resource.storage_class.value == selector_value
        return False

    if selector_key == "versioning_enabled":
        if isinstance(resource, S3BucketResource):
            return str(resource.versioning_enabled).lower() == selector_value.lower()
        return False

    if selector_key == "s3_state":
        if isinstance(resource, S3BucketResource):
            return resource.s3_state.value == selector_value
        return False

    # CloudWatch Logs-specific selectors
    if selector_key == "log_group_name":
        if isinstance(resource, CloudWatchLogsResource):
            return resource.log_group_name == selector_value
        return False

    if selector_key == "retention_days":
        if isinstance(resource, CloudWatchLogsResource):
            if resource.retention_days is None:
                return selector_value.lower() == "none"
            return str(resource.retention_days) == selector_value
        return False

    if selector_key == "logs_state":
        if isinstance(resource, CloudWatchLogsResource):
            return resource.logs_state.value == selector_value
        return False

    # CloudFront-specific selectors
    if selector_key == "distribution_id":
        if isinstance(resource, CloudFrontDistributionResource):
            return resource.distribution_id == selector_value
        return False

    if selector_key == "origin_domain":
        if isinstance(resource, CloudFrontDistributionResource):
            return resource.origin_domain == selector_value
        return False

    if selector_key == "price_class":
        if isinstance(resource, CloudFrontDistributionResource):
            return resource.price_class == selector_value
        return False

    if selector_key == "enabled":
        if isinstance(resource, CloudFrontDistributionResource):
            return str(resource.enabled).lower() == selector_value.lower()
        return False

    if selector_key == "cloudfront_state":
        if isinstance(resource, CloudFrontDistributionResource):
            return resource.cloudfront_state.value == selector_value
        return False

    # KMS-specific selectors
    if selector_key == "key_id":
        if isinstance(resource, KMSKeyResource):
            return resource.key_id == selector_value
        return False

    if selector_key == "alias":
        if isinstance(resource, KMSKeyResource):
            if resource.alias is None:
                return selector_value.lower() == "none"
            return resource.alias == selector_value
        return False

    if selector_key == "key_spec":
        if isinstance(resource, KMSKeyResource):
            return resource.key_spec == selector_value
        return False

    if selector_key == "key_usage":
        if isinstance(resource, KMSKeyResource):
            return resource.key_usage == selector_value
        return False

    if selector_key == "kms_state":
        if isinstance(resource, KMSKeyResource):
            return resource.kms_state.value == selector_value
        return False

    # API Gateway-specific selectors
    if selector_key == "api_id":
        if isinstance(resource, APIGatewayResource):
            return resource.api_id == selector_value
        return False

    if selector_key == "api_name":
        if isinstance(resource, APIGatewayResource):
            return resource.api_name == selector_value
        return False

    if selector_key == "api_type":
        if isinstance(resource, APIGatewayResource):
            return resource.api_type == selector_value
        return False

    if selector_key == "endpoint_type":
        if isinstance(resource, APIGatewayResource):
            return resource.endpoint_type == selector_value
        return False

    if selector_key == "api_state":
        if isinstance(resource, APIGatewayResource):
            return resource.api_state.value == selector_value
        return False

    # Both KMS and API Gateway expose a request-volume metric used for cost
    # calculation; keep it selectable the same way Lambda's memory_mb is.
    if selector_key == "monthly_requests":
        if isinstance(resource, KMSKeyResource | APIGatewayResource):
            return str(resource.monthly_requests) == selector_value
        return False

    # Secrets Manager-specific selectors
    if selector_key == "secret_name":
        if isinstance(resource, SecretsManagerResource):
            return resource.secret_name == selector_value
        return False

    if selector_key == "rotation_enabled":
        if isinstance(resource, SecretsManagerResource):
            return str(resource.rotation_enabled).lower() == selector_value.lower()
        return False

    if selector_key == "kms_key_id":
        if isinstance(resource, SecretsManagerResource):
            if resource.kms_key_id is None:
                return selector_value.lower() == "none"
            return resource.kms_key_id == selector_value
        return False

    if selector_key == "secrets_state":
        if isinstance(resource, SecretsManagerResource):
            return resource.secrets_state.value == selector_value
        return False

    # Amazon Bedrock-specific selectors
    if selector_key == "endpoint_name":
        if isinstance(resource, BedrockResource):
            return resource.endpoint_name == selector_value
        return False

    if selector_key == "model_id":
        if isinstance(resource, BedrockResource):
            return resource.model_id == selector_value
        return False

    if selector_key == "provider":
        if isinstance(resource, BedrockResource):
            return resource.provider == selector_value
        return False

    if selector_key == "tier":
        if isinstance(resource, BedrockResource):
            return resource.tier == selector_value
        return False

    if selector_key == "bedrock_state":
        if isinstance(resource, BedrockResource):
            return resource.bedrock_state.value == selector_value
        return False

    # Unknown selector key: this should have been caught at scenario-load
    # time by `validate_selector_string`, but raise here too for callers
    # (e.g. direct API use) that bypass that validation.
    validate_selector_key(selector_key)
    return False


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
