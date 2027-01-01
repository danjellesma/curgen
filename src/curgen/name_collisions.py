"""Load-time detection of create actions that reuse a fixed name still in use.

Some create actions build a resource's ID from an explicit name. A name can be used
again once its resource is deleted, but creating it while that resource exists raises
``ResourceExistsError`` in ``WorldState.add_resource`` part-way through a run.

This module checks the fully compiled event list (hand-authored events, pattern
expansions and anomaly events) plus baseline resources for two creates that build the
same resource ID with no delete between them that could free the name. It only rejects
what is certain to fail: unnamed creates, batch creates whose names get random suffixes,
unresolvable placements and ECS services that name no cluster are skipped, and any delete
that might have picked the resource counts as having freed the name. If it turns out not
to have, the run stops with that error.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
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
    "create_cloudwatch_metrics": "metric_namespace",
    "create_cloudwatch_alarms": "alarm_name",
    "create_cloudwatch_dashboards": "dashboard_name",
    "create_eks_clusters": "cluster_name",
    "create_aurora_clusters": "db_cluster_identifier",
    "create_opensearch_domains": "domain_name",
    "create_ecs_clusters": "cluster_name",
    "create_ecs_services": "service_name",
    "create_bedrock_endpoints": "endpoint_name",
    "create_sagemaker_endpoints": "endpoint_name",
    "create_sagemaker_notebooks": "notebook_name",
    "create_athena_workgroups": "workgroup_name",
    "create_athena_capacity_reservations": "reservation_name",
    "create_glue_jobs": "job_name",
    "create_glue_crawlers": "crawler_name",
    # An account has one Data Catalog per region, so its ID needs no name.
    "create_glue_catalogs": "catalog",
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

    @property
    def delete_action(self) -> str:
        """The action that can delete the created resource."""
        if self.baseline_index is not None:
            return "delete_s3_buckets"
        return self.action.replace("create_", "delete_", 1)

    @property
    def selector_name(self) -> str:
        """The resource's name as a selector sees it, normalized like the ID."""
        if self.action == "create_sns_topics":
            return self.resource_id.rsplit(":", 1)[1]
        return self.name


def find_create_name_collisions(
    config: ScenarioConfig,
    origins: Mapping[int, str] | None = None,
) -> list[str]:
    """Return one error per resource ID created again while it is certain to exist.

    Args:
        config: The scenario after patterns and anomalies have been compiled
            into ``config.scripted_events``.
        origins: Optional map from ``id(event)`` to a human label naming the
            pattern or anomaly the compiled event came from, for the message.

    Returns:
        Validation error messages, one per colliding resource ID, in the order
        the second creation runs.
    """
    # Same-hour events run in list order, which a stable sort by hour keeps.
    events = sorted(config.scripted_events, key=lambda event: event.hour)
    previous_by_id: dict[str, _Create] = {}
    errors_by_id: dict[str, str] = {}

    def consider(create: _Create) -> None:
        # Only the latest create matters: the run has already failed if an earlier one
        # still held the name when that create ran.
        previous = previous_by_id.get(create.resource_id)
        previous_by_id[create.resource_id] = create
        if (
            previous is not None
            and create.resource_id not in errors_by_id
            and not _may_be_deleted_between(previous, create, events)
        ):
            errors_by_id[create.resource_id] = _format_error(previous, create)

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
    for event in events:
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


def _may_be_deleted_between(
    first: _Create, second: _Create, events: Sequence[ScriptedEvent]
) -> bool:
    """Whether some delete could remove ``first`` before ``second`` runs.

    Events run on the hour, and these services take seconds to minutes (always under an
    hour) to finish creating or deleting. So a delete in the same hour as ``first`` is
    refused because the resource is still being created, and one in the same hour as
    ``second`` is still in progress when ``second`` runs. A baseline resource is active
    from the start, so a delete at hour 0 does work on it.

    Args:
        first: The create that holds the name.
        second: The later create that wants it.
        events: Every scripted event.

    Returns:
        True unless no delete between them can match ``first``. A selector is ruled out
        only by the resource's name, the one attribute that cannot change during a run.
    """
    if second.hour is None:
        return False
    created_hour = -1 if first.hour is None else first.hour
    return any(
        event.action == first.delete_action
        and created_hour < event.hour < second.hour
        and _selector_allows_name(event.selector, first.name_field, first.selector_name)
        for event in events
    )


def _selector_allows_name(selector: str | None, name_field: str, name: str) -> bool:
    """Whether a selector could match a resource called ``name``."""
    if selector is None:
        return True
    for part in selector.split(","):
        key, _, value = part.partition("=")
        if key.strip() == name_field and value.strip() != name:
            return False
    return True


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
    raw_name = name_field if name_field == "catalog" else getattr(event, name_field, None)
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
    if action in (
        "create_cloudwatch_metrics",
        "create_cloudwatch_alarms",
        "create_cloudwatch_dashboards",
    ):
        return name, _cloudwatch_id(action, name, account_id, region)
    if action == "create_eks_clusters":
        return name, _eks_cluster_id(name, account_id, region)
    if action == "create_aurora_clusters":
        return name, _aurora_cluster_id(name, account_id, region)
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
    if action == "create_sagemaker_endpoints":
        return name, _sagemaker_id("endpoint", name, account_id, region)
    if action == "create_sagemaker_notebooks":
        return name, _sagemaker_id("notebook-instance", name, account_id, region)
    if action == "create_athena_workgroups":
        return name, _athena_id("workgroup", name, account_id, region)
    if action == "create_athena_capacity_reservations":
        return name, _athena_id("capacity-reservation", name, account_id, region)
    if action == "create_glue_jobs":
        return name, _glue_id(f"job/{name}", account_id, region)
    if action == "create_glue_crawlers":
        return name, _glue_id(f"crawler/{name}", account_id, region)
    if action == "create_glue_catalogs":
        return name, _glue_id("catalog", account_id, region)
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
    return bucket_name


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


def _cloudwatch_id(action: str, name: str, account_id: str, region: str) -> str:
    from curgen.director.services.cloudwatch import alarm_arn, dashboard_arn, metric_group_id

    if action == "create_cloudwatch_metrics":
        return metric_group_id(name, account_id, region)
    if action == "create_cloudwatch_alarms":
        return alarm_arn(name, account_id, region)
    return dashboard_arn(name, account_id)


def _eks_cluster_id(cluster_name: str, account_id: str, region: str) -> str:
    from curgen.director.services.eks import EKSDirectorMixin

    return object.__new__(EKSDirectorMixin)._generate_eks_cluster_arn(
        cluster_name, account_id, region
    )


def _aurora_cluster_id(identifier: str, account_id: str, region: str) -> str:
    from curgen.director.services.aurora import aurora_cluster_arn

    return aurora_cluster_arn(identifier, account_id, region)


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


def _sagemaker_id(resource_path: str, name: str, account_id: str, region: str) -> str:
    from curgen.director.services.sagemaker import SageMakerDirectorMixin

    return object.__new__(SageMakerDirectorMixin)._generate_sagemaker_arn(
        resource_path, name, account_id, region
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
    if second.action == "create_glue_catalogs":
        return (
            f"{second_label} creates the Data Catalog {second.resource_id}, already created "
            f"{first_label}. An account has one per region: change it with "
            "update_glue_catalogs, or delete it in an hour between them."
        )
    message = (
        f"{second_label} reuses {second.name_field} {second.name!r} "
        f"({second.resource_id}), already created {first_label}. "
    )
    if second.baseline_index is None:
        message += (
            f"The first one still exists then, because no {first.delete_action} event that "
            "could remove it runs between those hours. Delete it in an hour between them, use "
        )
    else:
        message += "Use "
    return message + (f"a different name, or leave {second.name_field} out to generate one.")


def _origin_text(origin: str | None) -> str:
    return f" ({origin})" if origin else ""


def _athena_id(kind: str, name: str, account_id: str, region: str) -> str:
    from curgen.director.services.athena import AthenaDirectorMixin

    return object.__new__(AthenaDirectorMixin)._generate_athena_arn(kind, name, account_id, region)


def _glue_id(resource: str, account_id: str, region: str) -> str:
    from curgen.director.services.glue import GlueDirectorMixin

    return object.__new__(GlueDirectorMixin)._generate_glue_arn(resource, account_id, region)
