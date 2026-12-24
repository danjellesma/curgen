"""Load-time detection of create actions that reuse one fixed resource name.

Some create actions build a resource's ID from an explicit name, so creating the
same name twice raises ``ValueError: Resource ... already exists`` in
``WorldState.add_resource`` part-way through a run. Deleted resources are kept
in the world state as terminated, so deleting the first resource does not free
the name.

This module checks the fully compiled event list (hand-authored events, pattern
expansions and anomaly events) plus baseline resources for two creates that are
certain to build the same resource ID. It only rejects what would definitely
crash at run time today: unnamed creates, batch creates whose names get random
suffixes, unresolvable placements and ECS services that name no cluster are
skipped.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

from curgen.zones import validate_availability_zone

if TYPE_CHECKING:
    from curgen.director.core import DirectorCoreMixin
    from curgen.scenario import BaselineResource, ScenarioConfig, ScriptedEvent

#: Create actions whose resource ID is built from an explicit name verbatim at
#: ``count == 1``, mapped to the event field that carries the name. Every field is
#: optional, so the error message can suggest leaving it out.
_NAME_FIELDS: dict[str, str] = {
    "create_s3_buckets": "bucket_name",
    "create_sqs_queues": "queue_name",
    "create_sns_topics": "topic_name",
    "create_log_groups": "log_group_name",
    "create_eks_clusters": "cluster_name",
    "create_opensearch_domains": "domain_name",
    "create_ecs_clusters": "cluster_name",
    "create_ecs_services": "service_name",
    "create_bedrock_endpoints": "endpoint_name",
}


@dataclass(frozen=True)
class _Create:
    """One create action resolved to the resource ID it will build."""

    hour: int | None
    action: str
    name_field: str
    name: str
    resource_id: str
    origin: str | None
    baseline_index: int | None = None


def find_create_name_collisions(
    config: ScenarioConfig,
    origins: Mapping[int, str] | None = None,
) -> list[str]:
    """Return one error per resource ID that creates more than once.

    Args:
        config: The scenario after patterns and anomalies have been compiled
            into ``config.scripted_events``.
        origins: Optional map from ``id(event)`` to a human label naming the
            pattern or anomaly the compiled event came from, for the message.

    Returns:
        Validation error messages, one per colliding resource ID, in the order
        the second creation appears.
    """
    first_by_id: dict[str, _Create] = {}
    errors_by_id: dict[str, str] = {}

    def consider(create: _Create) -> None:
        first = first_by_id.get(create.resource_id)
        if first is None:
            first_by_id[create.resource_id] = create
            return
        if create.resource_id not in errors_by_id:
            errors_by_id[create.resource_id] = _format_error(first, create)

    for index, resource in enumerate(_baseline_resources(config)):
        resolved = _resolve_baseline(resource, config)
        if resolved is None:
            continue
        name, resource_id = resolved
        consider(
            _Create(
                hour=None,
                action="baseline s3 resource",
                name_field="bucket_name",
                name=name,
                resource_id=resource_id,
                origin=None,
                baseline_index=index,
            )
        )

    event_labels = origins or {}
    for event in config.scripted_events:
        resolved = _resolve_event(event, config)
        if resolved is None:
            continue
        name, resource_id = resolved
        consider(
            _Create(
                hour=event.hour,
                action=event.action,
                name_field=_NAME_FIELDS[event.action],
                name=name,
                resource_id=resource_id,
                origin=event_labels.get(id(event)),
            )
        )

    return list(errors_by_id.values())


def _baseline_resources(config: ScenarioConfig) -> list[BaselineResource]:
    if config.baseline is None:
        return []
    return list(config.baseline.resources)


def _resolve_baseline(resource: BaselineResource, config: ScenarioConfig) -> tuple[str, str] | None:
    """Resolve a baseline resource that has a fixed, name-derived ID."""
    if resource.service != "s3" or resource.count != 1 or not resource.bucket_name:
        return None
    placement = _placement(config, resource.account_id)
    if placement is None:
        return None
    _, region = placement
    if not _zone_is_valid(resource.availability_zone, region):
        return None
    name = str(resource.bucket_name)
    return name, _s3_bucket_id(name)


def _resolve_event(
    event: ScriptedEvent,
    config: ScenarioConfig,
) -> tuple[str, str] | None:
    """Resolve an event create to ``(configured name, resource id)``, or None.

    Returns None whenever the id is not certain: not a name-keyed create, no
    explicit name, a batch that suffixes names, an unresolvable placement, an
    invalid Availability Zone, or an ECS service that names no cluster (it joins
    whichever cluster exists when the event runs, or is skipped).
    """
    action = event.action
    name_field = _NAME_FIELDS.get(action)
    if name_field is None:
        return None
    count = event.count or 1
    if count > 1:
        return None
    raw_name = getattr(event, name_field, None)
    if not raw_name:
        return None
    placement = _placement(config, event.account_id)
    if placement is None:
        return None
    account_id, region = placement
    if not _zone_is_valid(event.availability_zone, region):
        return None

    name = str(raw_name)
    if action == "create_s3_buckets":
        return name, _s3_bucket_id(name)
    if action == "create_sqs_queues":
        return name, _sqs_queue_id(name, account_id, region)
    if action == "create_sns_topics":
        fifo = bool(event.fifo_topic)
        actual = f"{name}.fifo" if fifo and not name.endswith(".fifo") else name
        return name, _sns_topic_id(actual, account_id, region)
    if action == "create_log_groups":
        return name, _log_group_id(name, account_id, region)
    if action == "create_eks_clusters":
        return name, _eks_cluster_id(name, account_id, region)
    if action == "create_opensearch_domains":
        return name, _opensearch_domain_id(name, account_id, region)
    if action == "create_ecs_clusters":
        return name, _ecs_cluster_id(name, account_id, region)
    if action == "create_ecs_services":
        cluster_name = event.cluster_name
        if not cluster_name:
            return None
        return name, _ecs_service_id(cluster_name, name, account_id, region)
    if action == "create_bedrock_endpoints":
        return name, _bedrock_endpoint_id(name, account_id, region)
    return None


def _placement(config: ScenarioConfig, account_id: str | None) -> tuple[str, str] | None:
    """Resolve placement with the director's own rule, skipping unknowns."""
    from curgen.director.core import DirectorCoreMixin

    director = cast("DirectorCoreMixin", SimpleNamespace(scenario=config))
    try:
        account, region = DirectorCoreMixin._resolve_placement(director, account_id)
    except ValueError:
        return None
    return account.id, region


def _zone_is_valid(zone: str | None, region: str) -> bool:
    """Whether a pinned Availability Zone would pass the director's check."""
    if zone is None:
        return True
    try:
        validate_availability_zone(zone, region)
    except ValueError:
        return False
    return True


def _s3_bucket_id(bucket_name: str) -> str:
    from curgen.director.services.s3 import S3DirectorMixin

    return object.__new__(S3DirectorMixin)._generate_s3_bucket_arn(bucket_name)


def _sqs_queue_id(queue_name: str, account_id: str, region: str) -> str:
    from curgen.director.services.sqs import SQSDirectorMixin

    return object.__new__(SQSDirectorMixin)._generate_sqs_queue_arn(queue_name, account_id, region)


def _sns_topic_id(topic_name: str, account_id: str, region: str) -> str:
    from curgen.director.services.sns import SNSDirectorMixin

    return object.__new__(SNSDirectorMixin)._generate_sns_topic_arn(topic_name, account_id, region)


def _log_group_id(log_group_name: str, account_id: str, region: str) -> str:
    from curgen.director.services.cloudwatch_logs import CloudWatchLogsDirectorMixin

    return object.__new__(CloudWatchLogsDirectorMixin)._generate_log_group_arn(
        log_group_name, account_id, region
    )


def _eks_cluster_id(cluster_name: str, account_id: str, region: str) -> str:
    from curgen.director.services.eks import EKSDirectorMixin

    return object.__new__(EKSDirectorMixin)._generate_eks_cluster_arn(
        cluster_name, account_id, region
    )


def _opensearch_domain_id(domain_name: str, account_id: str, region: str) -> str:
    from curgen.director.services.opensearch import OpenSearchDirectorMixin

    return object.__new__(OpenSearchDirectorMixin)._generate_opensearch_domain_arn(
        domain_name, account_id, region
    )


def _ecs_cluster_id(cluster_name: str, account_id: str, region: str) -> str:
    from curgen.director.services.ecs import ECSDirectorMixin

    return object.__new__(ECSDirectorMixin)._generate_ecs_cluster_arn(
        cluster_name, account_id, region
    )


def _ecs_service_id(cluster_name: str, service_name: str, account_id: str, region: str) -> str:
    from curgen.director.services.ecs import ECSDirectorMixin

    return object.__new__(ECSDirectorMixin)._generate_ecs_service_arn(
        cluster_name, service_name, account_id, region
    )


def _bedrock_endpoint_id(endpoint_name: str, account_id: str, region: str) -> str:
    from curgen.director.services.bedrock import BedrockDirectorMixin

    return object.__new__(BedrockDirectorMixin)._generate_bedrock_arn(
        endpoint_name, account_id, region
    )


def _format_error(first: _Create, second: _Create) -> str:
    """Build one collision message naming both creations."""
    if second.baseline_index is not None:
        second_label = f"baseline.resources[{second.baseline_index}]"
    else:
        second_label = f"{second.action}{_origin_text(second.origin)} at hour {second.hour}"
    if first.baseline_index is not None:
        first_label = f"before hour 0 by baseline.resources[{first.baseline_index}]"
    else:
        first_label = f"at hour {first.hour}{_origin_text(first.origin)}"
    return (
        f"{second_label} reuses {second.name_field} {second.name!r} "
        f"({second.resource_id}), already created {first_label}. "
        "A name can be created only once per scenario, even after it is deleted. "
        f"Use a different name, or leave {second.name_field} out to generate one."
    )


def _origin_text(origin: str | None) -> str:
    return f" ({origin})" if origin else ""
