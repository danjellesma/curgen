"""Vendor-neutral resource names and charge descriptions for FOCUS output.

FOCUS v1.4 has two human-facing columns that CURGen previously left null:
``ResourceName`` (Conditional, but never allowed to duplicate ``ResourceId``)
and ``ChargeDescription`` (Mandatory and SHOULD NOT be null). Both are derived
here from the simulation's own models rather than from AWS line-item
vocabulary, so the FOCUS renderer keeps decision D0's separation from CUR's
``usage_type`` and ``operation`` fields.

The rules this module implements:

* A resource has a display name only when a human assigned one. Explicit model
  fields (``table_name``, ``function_name``, ``bucket_name``, ...) are user
  inputs; a system-generated identifier (``i-...``, ``vol-...``, a UUID, an
  ARN) is not a name.
* EC2 instances and EBS volumes have no name field. Their display name is the
  ``Name`` tag when set, and ``None`` otherwise -- never the instance or volume
  ID.
* ``None`` is returned whenever the candidate name is empty or equals the
  resource ID, satisfying FOCUS's ``ResourceName != ResourceId`` invariant.
* When the model object is unavailable (for example a billing interval whose
  resource was pruned), the resolver may recover a genuine user-assigned name
  from a well-understood ARN, such as an S3 bucket ARN. It never returns the
  ARN itself and never guesses from an opaque identifier.

``charge_description`` builds the short per-line-item summary FOCUS expects,
for example ``"Amazon Elastic Compute Cloud Compute Usage in US East
(N. Virginia)"``. It deliberately takes an already-vendor-neutral ``meter``
label; the caller is responsible for supplying one (Phase 1 item 5).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

    from curgen.models import Resource

#: Resource type -> model field holding its user-assigned display name.
#:
#: Only fields a human sets are listed. EC2 and EBS are absent on purpose:
#: their name comes from the ``Name`` tag, not a model field, and using
#: ``instance_type``/``volume_type`` as a name would be wrong.
_NAME_FIELD_BY_TYPE: dict[str, str] = {
    "apigateway": "api_name",
    "athena_capacity_reservation": "reservation_name",
    "athena_workgroup": "workgroup_name",
    "aurora_cluster": "db_cluster_identifier",
    "aurora_instance": "db_instance_identifier",
    "bedrock": "endpoint_name",
    "cloudfront": "domain_name",
    "cloudwatch_alarm": "alarm_name",
    "cloudwatch_dashboard": "dashboard_name",
    "cloudwatch_metrics": "metric_namespace",
    "cloudwatchlogs": "log_group_name",
    "dynamodb": "table_name",
    "eks_cluster": "cluster_name",
    "eks_nodegroup": "nodegroup_name",
    "elasticache": "cluster_id",
    "ecs_cluster": "cluster_name",
    "ecs_service": "service_name",
    "elb": "load_balancer_name",
    "glue_crawler": "crawler_name",
    "glue_job": "job_name",
    "lambda": "function_name",
    "opensearch": "domain_name",
    "rds": "db_instance_identifier",
    "redshift": "cluster_identifier",
    "s3": "bucket_name",
    "sagemaker_endpoint": "endpoint_name",
    "sagemaker_job": "job_name",
    "sagemaker_notebook": "notebook_name",
    "secretsmanager": "secret_name",
    "sns": "topic_name",
    "sqs": "queue_name",
    "transit_gateway": "transit_gateway_name",
}

#: Resource types whose display name is the ``Name`` tag rather than a field.
_NAME_TAG_TYPES: frozenset[str] = frozenset(
    {
        "ec2",
        "capacity_reservation",
        "ebs",
        "ebs_snapshot",
        "public_ipv4",
        "vpc_endpoint",
        "transit_gateway_attachment",
    }
)

#: Resource type -> the ARN service segment that can yield a name fallback.
#:
#: Deliberately conservative: only ARNs whose final resource component is a
#: user-assigned name are listed. ECS task ARNs, KMS key ARNs, CloudFront
#: distribution ARNs and API Gateway ARNs all carry system identifiers, so
#: they stay out of this map and resolve to ``None`` without the model.
_ARN_NAME_SERVICES: dict[str, str] = {
    "cloudwatchlogs": "logs",
    "dynamodb": "dynamodb",
    "lambda": "lambda",
    "s3": "s3",
    "sns": "sns",
    "sqs": "sqs",
}

_DEFAULT_SERVICE_NAME = "AWS"
_DEFAULT_METER = "Usage"


def resource_display_name(
    *,
    resource: Resource | None,
    resource_id: str,
    resource_type: str,
    tags: Mapping[str, str],
) -> str | None:
    """Return a human-readable FOCUS ``ResourceName``, or ``None``.

    A display name is returned only when the resource genuinely has one:

    * Explicit model fields are preferred (for example DynamoDB's
      ``table_name`` or Lambda's ``function_name``).
    * EC2 instances, capacity reservations, EBS volumes and the billed Amazon VPC
      resources use the ``Name`` tag. The ``tags`` argument is authoritative when it
      carries a non-empty ``Name``; the resource's own tags are used as a fallback.
    * When ``resource`` is ``None``, a well-understood ARN may yield the
      user-assigned name (S3 bucket, SQS queue, SNS topic, DynamoDB table,
      Lambda function, CloudWatch Logs log group).

    The returned value is never the resource ID, a full ARN, an empty string,
    or a system-generated identifier. Resource types with no display name
    (EC2/EBS without a ``Name`` tag, NAT Gateways, ECS tasks, KMS keys, and
    unknown types) return ``None`` rather than inventing a label.

    Args:
        resource: The live model instance, or ``None`` if it is unavailable.
        resource_id: The FOCUS ``ResourceId`` (used for the duplicate guard
            and for the ARN fallback).
        resource_type: The resource's service type (for example ``"ec2"``),
            used when ``resource`` is ``None`` or has no type of its own.
        tags: Tags in force for the line item, as a plain mapping.

    Returns:
        A non-empty display name that differs from ``resource_id``, or
        ``None`` when no genuine name exists.
    """
    effective_type = _resource_type_of(resource, resource_type)

    candidate = _model_display_name(
        resource=resource,
        resource_type=effective_type,
        tags=tags,
    )
    name = _usable_name(candidate, resource_id)
    if name is not None:
        return name

    return _usable_name(_arn_display_name(effective_type, resource_id), resource_id)


def charge_description(
    *,
    service_name: str,
    meter: str,
    region_name: str,
    resource_name: str | None = None,
) -> str:
    """Build a short, human-readable FOCUS ``ChargeDescription``.

    The summary names the service and the vendor-neutral meter, and adds the
    resource's display name and the region when they exist. It never includes
    AWS ``usage_type`` or ``operation`` vocabulary, per decision D0.

    Args:
        service_name: FOCUS ``ServiceName`` (for example ``"Amazon Elastic
            Compute Cloud"``).
        meter: Vendor-neutral meter label (for example ``"Compute Usage"``).
        region_name: Human-readable region name (for example ``"US East
            (N. Virginia)"``), not the region code. Blank for a charge that
            belongs to no region; the description then names none.
        resource_name: Optional FOCUS ``ResourceName`` for resource-specific
            descriptions.

    Returns:
        A non-empty description such as ``"Amazon Elastic Compute Cloud
        Compute Usage in US East (N. Virginia)"``.
    """
    service = service_name.strip() or _DEFAULT_SERVICE_NAME
    meter_label = meter.strip() or _DEFAULT_METER
    name = (resource_name or "").strip()
    region = region_name.strip()

    summary = f"{service} {meter_label}"
    if name:
        summary += f" for {name}"
    if region:
        summary += f" in {region}"
    return summary


def _resource_type_of(resource: Resource | None, resource_type: str) -> str:
    """Normalise the resource type used to select a name source."""
    raw_type = resource.resource_type if resource is not None else resource_type
    return raw_type.strip().lower().replace("-", "_")


def _model_display_name(
    *,
    resource: Resource | None,
    resource_type: str,
    tags: Mapping[str, str],
) -> str | None:
    """Read the model's name field, or the ``Name`` tag for EC2/EBS."""
    if resource is None:
        return None

    if resource_type in _NAME_TAG_TYPES:
        tag_name = tags.get("Name")
        if not tag_name:
            tag_name = resource.tags.get("Name")
        return tag_name

    field_name = _NAME_FIELD_BY_TYPE.get(resource_type)
    if field_name is None:
        return None
    value = getattr(resource, field_name, None)
    return value if isinstance(value, str) else None


def _usable_name(value: str | None, resource_id: str) -> str | None:
    """Return a trimmed name unless it is empty, an ARN, or the resource ID."""
    if value is None:
        return None
    candidate = value.strip()
    if not candidate:
        return None
    if candidate == resource_id.strip():
        return None
    if candidate.lower().startswith("arn:"):
        return None
    return candidate


def _arn_display_name(resource_type: str, resource_id: str) -> str | None:
    """Recover a user-assigned name from a supported ARN, else ``None``."""
    expected_service = _ARN_NAME_SERVICES.get(resource_type)
    if expected_service is None:
        return None

    parts = resource_id.split(":", 5)
    if len(parts) != 6 or parts[0] != "arn" or parts[2] != expected_service:
        return None
    resource_part = parts[5]

    if resource_type == "s3":
        # A bucket ARN is the bucket name; an object ARN appends the key.
        return resource_part.split("/", 1)[0] or None

    if resource_type in {"sqs", "sns"}:
        return resource_part or None

    if resource_type == "dynamodb":
        prefix = "table/"
        if not resource_part.startswith(prefix):
            return None
        return resource_part[len(prefix) :].split("/", 1)[0] or None

    if resource_type == "lambda":
        prefix = "function:"
        if not resource_part.startswith(prefix):
            return None
        return resource_part[len(prefix) :].split(":", 1)[0] or None

    if resource_type == "cloudwatchlogs":
        # arn:aws:logs:region:account:log-group:/name[:*]
        prefix = "log-group:"
        if not resource_part.startswith(prefix):
            return None
        log_group = resource_part[len(prefix) :]
        if log_group.endswith(":*"):
            log_group = log_group[:-2]
        return log_group or None

    return None
