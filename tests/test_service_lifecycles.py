"""Every service's create, change and delete path, driven through scripted events.

The per-service state machines share one contract: an action the resource cannot
take is refused and recorded, a deletion ends billing at that instant, and nothing
bills afterwards. These tests hold every service to it.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from curgen.director import FluxDirector
from curgen.models import ResourceState
from curgen.pricing import PricingLoader, sum_line_items
from tests.priced_run_helpers import resource_cost_by_hour, tagged
from tests.service_helpers import ServiceRun, make_director, run_events
from tests.test_ground_truth_reconciliation import _reconciliation_errors

STEP_HOURS = 6

# label -> ordered (action, fields) steps. The first step creates the resource
# tagged Svc=<label>; every later step selects on that tag. Each step runs
# STEP_HOURS after the previous one, and the last one deletes the resource.
_T, _S, _P = (
    ResourceState.TERMINATED,
    ResourceState.STOPPED,
    ResourceState.PENDING,
)
_Step = tuple[str, dict[str, Any]]
_SERVICE_LIFECYCLES: dict[str, list[_Step]] = {
    "ec2": [
        ("launch_instances", {"instance_type": "t3.micro"}),
        ("stop_instances", {}),
        ("start_instances", {}),
        ("terminate_instances", {}),
    ],
    "ebs": [("create_volumes", {"volume_type": "gp3", "size_gb": 10}), ("delete_volumes", {})],
    "elb": [("create_load_balancers", {"lb_type": "application"}), ("delete_load_balancers", {})],
    "lambda": [("create_functions", {}), ("delete_functions", {})],
    "dynamodb": [
        ("create_tables", {}),
        ("update_table_capacity", {"rcu": 50, "wcu": 50}),
        ("delete_tables", {}),
    ],
    "rds": [
        ("create_rds_instances", {}),
        ("stop_rds_instances", {}),
        ("start_rds_instances", {}),
        ("delete_rds_instances", {}),
    ],
    "eks": [("create_eks_clusters", {"cluster_name": "solo"}), ("delete_eks_clusters", {})],
    "eks_nodegroup": [
        (
            "create_eks_nodegroups",
            {
                "cluster_name": "c1",
                "instance_types": ["m5.large"],
                "desired_size": 1,
                "min_size": 1,
                "max_size": 4,
            },
        ),
        ("scale_eks_nodegroups", {"desired_size": 3}),
        ("delete_eks_nodegroups", {}),
    ],
    "ecs": [("create_ecs_clusters", {"cluster_name": "solo"}), ("delete_ecs_clusters", {})],
    "ecs_service": [
        (
            "create_ecs_services",
            {
                "cluster_name": "e1",
                "service_name": "s1",
                "task_definition": "t:1",
                "launch_type": "FARGATE",
                "desired_size": 1,
            },
        ),
        ("delete_ecs_services", {}),
    ],
    "ecs_task": [("run_ecs_tasks", {"cluster_name": "e1"}), ("stop_ecs_tasks", {})],
    "opensearch": [
        ("create_opensearch_domains", {}),
        ("update_opensearch_domains", {"instance_count": 3}),
        ("delete_opensearch_domains", {}),
    ],
    "elasticache": [
        ("create_elasticache_clusters", {}),
        ("modify_elasticache_clusters", {"num_cache_nodes": 3}),
        ("delete_elasticache_clusters", {}),
    ],
    "s3": [("create_s3_buckets", {}), ("delete_s3_buckets", {})],
    "sqs": [("create_sqs_queues", {}), ("delete_sqs_queues", {})],
    "sns": [("create_sns_topics", {}), ("delete_sns_topics", {})],
    "nat_gateway": [("create_nat_gateways", {}), ("delete_nat_gateways", {})],
    "public_ipv4": [
        ("create_public_ipv4_addresses", {}),
        ("delete_public_ipv4_addresses", {}),
    ],
    "vpc_endpoint": [("create_vpc_endpoints", {}), ("delete_vpc_endpoints", {})],
    "transit_gateway": [
        ("create_transit_gateways", {"transit_gateway_name": "solo"}),
        ("delete_transit_gateways", {}),
    ],
    "transit_gateway_attachment": [
        ("create_transit_gateway_attachments", {"transit_gateway_name": "t1"}),
        ("delete_transit_gateway_attachments", {}),
    ],
    "cloudwatch_logs": [("create_log_groups", {}), ("delete_log_groups", {})],
    # Custom metrics are left out: their rows name no resource to add costs up by, so
    # test_cloudwatch.py covers them.
    "cloudwatch_alarm": [
        ("create_cloudwatch_alarms", {}),
        ("update_cloudwatch_alarms", {"metric_count": 4}),
        ("delete_cloudwatch_alarms", {}),
    ],
    "cloudwatch_dashboard": [
        ("create_cloudwatch_dashboards", {}),
        ("delete_cloudwatch_dashboards", {}),
    ],
    "api_gateway": [("create_api_gateways", {}), ("delete_api_gateways", {})],
    "cloudfront": [
        ("create_cloudfront_distributions", {}),
        ("disable_cloudfront_distributions", {}),
        ("delete_cloudfront_distributions", {}),
    ],
    "secrets_manager": [("create_secrets", {}), ("delete_secrets", {})],
    "kms": [
        ("create_kms_keys", {}),
        ("delete_kms_keys", {}),
    ],
    "redshift": [
        ("create_redshift_clusters", {}),
        ("pause_redshift_clusters", {}),
        ("resume_redshift_clusters", {}),
        ("delete_redshift_clusters", {}),
    ],
    "bedrock": [
        ("create_bedrock_endpoints", {}),
        ("update_bedrock_endpoints", {"hourly_input_tokens": 500000}),
        ("delete_bedrock_endpoints", {}),
    ],
    "sagemaker_endpoint": [
        ("create_sagemaker_endpoints", {}),
        ("update_sagemaker_endpoints", {"instance_count": 3}),
        ("delete_sagemaker_endpoints", {}),
    ],
    "sagemaker_notebook": [
        ("create_sagemaker_notebooks", {}),
        ("stop_sagemaker_notebooks", {}),
        ("start_sagemaker_notebooks", {}),
        ("stop_sagemaker_notebooks", {}),
        ("delete_sagemaker_notebooks", {}),
    ],
    # A job cannot be deleted, only stopped early.
    "sagemaker_job": [
        ("create_sagemaker_jobs", {"duration_hours": 40}),
        ("stop_sagemaker_jobs", {}),
    ],
    "athena_workgroup": [
        ("create_athena_workgroups", {}),
        ("update_athena_workgroups", {"monthly_tb_scanned": 20}),
        ("delete_athena_workgroups", {}),
    ],
    "athena_capacity_reservation": [
        ("create_athena_capacity_reservations", {}),
        ("update_athena_capacity_reservations", {"dpus": 8}),
        ("delete_athena_capacity_reservations", {}),
    ],
    # Hourly runs that fill the hour, so a job or crawler bills without a break.
    "glue_job": [
        ("create_glue_jobs", {"run_every_hours": 1, "run_minutes": 60}),
        ("update_glue_jobs", {"dpus": 20}),
        ("delete_glue_jobs", {}),
    ],
    "glue_crawler": [
        ("create_glue_crawlers", {"run_every_hours": 1, "run_minutes": 60}),
        ("update_glue_crawlers", {"dpus": 4}),
        ("delete_glue_crawlers", {}),
    ],
    "glue_catalog": [
        ("create_glue_catalogs", {}),
        ("update_glue_catalogs", {"stored_objects": 5_000_000}),
        ("delete_glue_catalogs", {}),
    ],
}

# States each lifecycle must pass through beyond ACTIVE/RUNNING -> TERMINATED, so
# a transition step that silently no-ops fails the test instead of skipping a path.
_EXTRA_STATES: dict[str, set[ResourceState]] = {
    "ec2": {_S},
    "dynamodb": {ResourceState.UPDATING},
    "rds": {_S, _P},
    "eks_nodegroup": {ResourceState.UPDATING},
    "opensearch": {ResourceState.UPDATING},
    "elasticache": {ResourceState.UPDATING},
    "cloudfront": {ResourceState.DELETING},
    "redshift": {_S, _P},
    "bedrock": {ResourceState.DELETING},
    "sagemaker_endpoint": {ResourceState.UPDATING},
    "sagemaker_notebook": {_S, _P},
    "sagemaker_job": {ResourceState.STOPPING},
    "athena_workgroup": {ResourceState.DELETING},
    "athena_capacity_reservation": {ResourceState.DELETING},
    "glue_job": {ResourceState.DELETING},
    "glue_crawler": {ResourceState.DELETING},
    "glue_catalog": {ResourceState.DELETING},
}

# Clusters the EKS node group and the ECS service and task live in, and the Transit Gateway
# the VPC attaches to.
_PREREQUISITES: list[dict[str, Any]] = [
    {"hour": 0, "action": "create_eks_clusters", "count": 1, "cluster_name": "c1"},
    {"hour": 0, "action": "create_ecs_clusters", "count": 1, "cluster_name": "e1"},
    {"hour": 0, "action": "create_transit_gateways", "transit_gateway_name": "t1"},
]

# Hours in which a lifecycle's resource is stopped, paused or disabled.
# A resource restarted at hour 12 is still starting on that tick, so 12 is free too.
_UNBILLED_WINDOWS: dict[str, Iterable[int]] = {
    "ec2": range(6, 13),
    "redshift": range(6, 13),
    "cloudfront": range(6, 12),
    "sagemaker_notebook": (*range(6, 13), *range(18, 24)),
}

# Services AWS refuses to delete until this action has taken them out of service, which
# already ends their billing.
_BEFORE_DELETE: dict[str, str] = {
    "cloudfront": "disable_cloudfront_distributions",
    "sagemaker_notebook": "stop_sagemaker_notebooks",
}

# Services whose resources carry no charge at the settings the lifecycles use.
_FREE = {"ecs", "s3", "cloudwatch_logs", "transit_gateway"}

# Deleted without passing through a "creating" state that refuses the delete.
_DELETABLE_WHILE_CREATING = {"ecs_service", "ecs_task"}


def _create_event(label: str, count: int = 1) -> dict[str, Any]:
    """Creation of ``count`` tagged resources at hour 0."""
    action, fields = _SERVICE_LIFECYCLES[label][0]
    event = {"hour": 0, "action": action, "tags": {"Svc": label}, **fields}
    # An account has one Glue Data Catalog per region, so its create takes no count.
    return event if label == "glue_catalog" else {**event, "count": count}


def _step_event(label: str, hour: int, action: str, fields: dict[str, Any]) -> dict[str, Any]:
    """An action on the service's tagged resource."""
    return {"hour": hour, "action": action, "selector": f"tag:Svc={label}", **fields}


def _delete_event(label: str, hour: int) -> dict[str, Any]:
    return _step_event(label, hour, *_SERVICE_LIFECYCLES[label][-1])


def _run_all(
    tmp_path_factory: pytest.TempPathFactory, events: list[dict[str, Any]], hours: int
) -> ServiceRun:
    """Run every service's events in one simulation; resources only share the clock.

    One simulation per question, not per service, keeps this module fast.
    """
    ordered = sorted([*_PREREQUISITES, *events], key=lambda event: event["hour"])
    return run_events(tmp_path_factory.mktemp("lifecycles"), ordered, hours)


def _refusals(run: ServiceRun, resource_id: str) -> list[tuple[int, str]]:
    """(hour, action) of every action the resource refused."""
    return [
        (refusal["hour"], refusal["action"])
        for refusal in run.director.refused_actions
        if refusal["resource_id"] == resource_id
    ]


def _zero_matches(run: ServiceRun, label: str) -> list[int]:
    """Hours in which an event aimed at the service matched nothing."""
    return [
        event["hour"]
        for event in run.director.zero_match_events
        if event["selector"] == f"tag:Svc={label}"
    ]


def _net_cost_delta(run: ServiceRun, resource_id: str) -> float:
    """Sum of the ground-truth cost changes: zero once a resource is fully gone."""
    return sum(
        float(record["cost_delta"])
        for record in run.ground_truth
        if record["event_type"] == "state_change" and record["resource_id"] == resource_id
    )


def _states(run: ServiceRun, resource_id: str) -> list[str]:
    """Every state observers were told the resource entered, in order."""
    return [
        record["new_state"].lower()
        for record in run.ground_truth
        if record["event_type"] == "state_change" and record["resource_id"] == resource_id
    ]


def _lifecycle_delete_hour(label: str) -> int:
    return STEP_HOURS * (len(_SERVICE_LIFECYCLES[label]) - 1)


@pytest.fixture(scope="module")
def lifecycle_run(tmp_path_factory: pytest.TempPathFactory) -> ServiceRun:
    """Every service's full lifecycle, one step every STEP_HOURS."""
    events = []
    for label, (_, *steps) in _SERVICE_LIFECYCLES.items():
        events.append(_create_event(label))
        for number, (action, fields) in enumerate(steps, start=1):
            events.append(_step_event(label, number * STEP_HOURS, action, fields))
    # KMS holds a key in PENDING_DELETION for a simulated hour per window day (30).
    return _run_all(tmp_path_factory, events, hours=40)


@pytest.mark.parametrize("label", list(_SERVICE_LIFECYCLES))
def test_lifecycle_bills_exactly_while_the_resource_exists(
    lifecycle_run: ServiceRun, label: str
) -> None:
    """Each service passes through its states, bills the right hours, and stays deleted."""
    (resource,) = tagged(lifecycle_run, label)
    states = _states(lifecycle_run, resource.id)
    assert resource.state is ResourceState.TERMINATED
    assert states[-1] == "terminated"
    missing = {state.value.lower() for state in _EXTRA_STATES.get(label, set())} - set(states)
    assert not missing, f"{label}: never reached {missing}; saw {states}"

    assert _refusals(lifecycle_run, resource.id) == []
    assert _zero_matches(lifecycle_run, label) == []

    # A resource created on the hour is still creating at that tick, so billing starts at hour 1.
    expected_hours = set(range(1, _lifecycle_delete_hour(label)))
    expected_hours -= set(_UNBILLED_WINDOWS.get(label, ()))
    cost = resource_cost_by_hour(lifecycle_run, resource.id)
    assert set(cost) == (set() if label in _FREE else expected_hours)
    assert _net_cost_delta(lifecycle_run, resource.id) == pytest.approx(0, abs=1e-9)


def test_lifecycle_ground_truth_agrees_with_its_hourly_totals(lifecycle_run: ServiceRun) -> None:
    """Per-event deltas must add up to every checkpoint across all services' transitions."""
    assert _reconciliation_errors(lifecycle_run.ground_truth) == []


@pytest.fixture(scope="module")
def repeated_delete_run(tmp_path_factory: pytest.TempPathFactory) -> ServiceRun:
    """Every service deleted twice at hour 3 and once more at hour 4."""
    events = [_step_event(label, 2, action, {}) for label, action in _BEFORE_DELETE.items()]
    for label in _SERVICE_LIFECYCLES:
        events.append(_create_event(label))
        events += [_delete_event(label, hour) for hour in (3, 3, 4)]
    return _run_all(tmp_path_factory, events, hours=36)


@pytest.mark.parametrize("label", list(_SERVICE_LIFECYCLES))
def test_repeated_delete_ends_billing_once(repeated_delete_run: ServiceRun, label: str) -> None:
    """Deleting twice in one hour, then again later, must not re-open or extend billing."""
    run = repeated_delete_run
    (resource,) = tagged(run, label)
    assert resource.state is ResourceState.TERMINATED
    assert _states(run, resource.id).count("terminated") == 1
    ineffective = len(_refusals(run, resource.id)) + len(_zero_matches(run, label))
    assert ineffective == 2, "both repeat deletes should be refused or match nothing"

    billed = {1} if label in _BEFORE_DELETE else {1, 2}
    assert set(resource_cost_by_hour(run, resource.id)) == (set() if label in _FREE else billed)
    assert _net_cost_delta(run, resource.id) == pytest.approx(0, abs=1e-9)


@pytest.fixture(scope="module")
def change_during_creation_run(tmp_path_factory: pytest.TempPathFactory) -> ServiceRun:
    """Every service updated, where it can be, and deleted in the hour it was created."""
    events = []
    for label in _SERVICE_LIFECYCLES:
        events.append(_create_event(label))
        if label in _UPDATES:
            events.append(_update_event(label, 0))
        events.append(_delete_event(label, 0))
    return _run_all(tmp_path_factory, events, hours=4)


@pytest.mark.parametrize("label", list(_SERVICE_LIFECYCLES))
def test_change_during_creation(change_during_creation_run: ServiceRun, label: str) -> None:
    """A change aimed at a resource still being created never leaves it half-created.

    Most services refuse it and finish creating; ECS services and tasks stop at once
    and must not start billing when their start-up timer fires.
    """
    run = change_during_creation_run
    (resource,) = tagged(run, label)
    cost = resource_cost_by_hour(run, resource.id)
    if label in _DELETABLE_WHILE_CREATING:
        assert _refusals(run, resource.id) == []
        assert resource.state is ResourceState.TERMINATED
        assert cost == {}
    else:
        actions = [_UPDATES[label].action] if label in _UPDATES else []
        actions.append(_delete_event(label, 0)["action"])
        assert _refusals(run, resource.id) == [(0, action) for action in actions]
        assert resource.state in {ResourceState.ACTIVE, ResourceState.RUNNING}
        assert set(cost) == (set() if label in _FREE else {1, 2, 3})


@dataclass(frozen=True)
class _Update:
    """A repricing action and the hourly price it should move the resource between."""

    action: str
    fields: dict[str, Any]
    before: Callable[[PricingLoader], float]
    after: Callable[[PricingLoader], float]
    #: The service has an UPDATING window during which a delete is refused.
    blocks_delete: bool = False


_UPDATES: dict[str, _Update] = {
    "ebs": _Update(
        "modify_volumes",
        {"new_size_gb": 500},
        lambda p: p.get_ebs_hourly_price("gp3", 10),
        lambda p: p.get_ebs_hourly_price("gp3", 500),
    ),
    "elb": _Update(
        "update_load_balancers",
        {"lcu_hours": 5},
        lambda p: p.get_elb_hourly_price("application"),
        lambda p: p.get_elb_hourly_price("application", lcu_hours=5),
    ),
    "dynamodb": _Update(
        "update_table_capacity",
        {"rcu": 50, "wcu": 60},
        lambda p: p.get_dynamodb_hourly_price("PROVISIONED", 5, 5),
        lambda p: p.get_dynamodb_hourly_price("PROVISIONED", 50, 60),
        blocks_delete=True,
    ),
    "rds": _Update(
        "update_rds_extended_support",
        {"extended_support": True},
        lambda p: p.get_rds_hourly_price("mysql", "db.t3.medium", 20, "gp2"),
        lambda p: p.get_rds_hourly_price("mysql", "db.t3.medium", 20, "gp2", extended_support=True),
    ),
    "eks": _Update(
        "update_eks_cluster_extended_support",
        {"extended_support": True},
        lambda p: p.get_eks_cluster_hourly_price(),
        lambda p: p.get_eks_cluster_hourly_price(extended_support=True),
    ),
    "eks_nodegroup": _Update(
        "scale_eks_nodegroups",
        {"desired_size": 3},
        lambda p: p.get_eks_nodegroup_hourly_price(["m5.large"], 1),
        lambda p: p.get_eks_nodegroup_hourly_price(["m5.large"], 3),
        blocks_delete=True,
    ),
    "opensearch": _Update(
        "update_opensearch_domains",
        {"instance_count": 3},
        lambda p: p.get_opensearch_hourly_price("m5.large.search", 2, 100),
        lambda p: p.get_opensearch_hourly_price("m5.large.search", 3, 100),
        blocks_delete=True,
    ),
    "elasticache": _Update(
        "modify_elasticache_clusters",
        {"num_cache_nodes": 3},
        lambda p: p.get_elasticache_hourly_price("cache.t3.micro", "redis", 1),
        lambda p: p.get_elasticache_hourly_price("cache.t3.micro", "redis", 3),
        blocks_delete=True,
    ),
    "s3": _Update(
        "update_s3_bucket_storage",
        {"storage_gb": 730},
        lambda p: p.get_s3_hourly_price("STANDARD", 0),
        lambda p: p.get_s3_hourly_price("STANDARD", 730),
    ),
    "sqs": _Update(
        "update_sqs_queues",
        {"monthly_requests": 9_000_000},
        lambda p: p.get_sqs_hourly_price(False, 1_000_000),
        lambda p: p.get_sqs_hourly_price(False, 9_000_000),
    ),
    "sns": _Update(
        "update_sns_topics",
        {"monthly_notifications": 9_000_000},
        lambda p: p.get_sns_hourly_price(100_000),
        lambda p: p.get_sns_hourly_price(9_000_000),
    ),
    "nat_gateway": _Update(
        "update_nat_gateways",
        {"data_transfer_gb": 50},
        lambda p: p.get_natgateway_hourly_price(0),
        lambda p: p.get_natgateway_hourly_price(50),
    ),
    "vpc_endpoint": _Update(
        "update_vpc_endpoints",
        {"availability_zone_count": 3, "gb_per_hour": 50},
        lambda p: p.get_vpc_endpoint_hourly_price(1, 0),
        lambda p: p.get_vpc_endpoint_hourly_price(3, 50),
    ),
    "transit_gateway_attachment": _Update(
        "update_transit_gateway_attachments",
        {"gb_per_hour": 50},
        lambda p: p.get_transit_gateway_attachment_hourly_price(0),
        lambda p: p.get_transit_gateway_attachment_hourly_price(50),
    ),
    "secrets_manager": _Update(
        "update_secrets",
        {"monthly_api_calls": 900_000},
        lambda p: p.get_secretsmanager_hourly_price(10_000),
        lambda p: p.get_secretsmanager_hourly_price(900_000),
    ),
    "athena_workgroup": _Update(
        "update_athena_workgroups",
        {"monthly_tb_scanned": 20},
        lambda p: p.get_athena_workgroup_hourly_price(1.0),
        lambda p: p.get_athena_workgroup_hourly_price(20),
    ),
    "athena_capacity_reservation": _Update(
        "update_athena_capacity_reservations",
        {"dpus": 40},
        lambda p: p.get_athena_capacity_reservation_hourly_price(4),
        lambda p: p.get_athena_capacity_reservation_hourly_price(40),
    ),
    "glue_job": _Update(
        "update_glue_jobs",
        {"dpus": 40},
        lambda p: p.get_glue_job_hourly_price("STANDARD", 10 * 60),
        lambda p: p.get_glue_job_hourly_price("STANDARD", 40 * 60),
    ),
    "glue_crawler": _Update(
        "update_glue_crawlers",
        {"dpus": 5},
        lambda p: p.get_glue_crawler_hourly_price(2 * 60),
        lambda p: p.get_glue_crawler_hourly_price(5 * 60),
    ),
    "glue_catalog": _Update(
        "update_glue_catalogs",
        {"monthly_requests": 9_000_000},
        lambda p: p.get_glue_catalog_hourly_price(100_000, 1_000_000),
        lambda p: p.get_glue_catalog_hourly_price(100_000, 9_000_000),
    ),
    "cloudwatch_alarm": _Update(
        "update_cloudwatch_alarms",
        {"metric_count": 4},
        lambda p: sum_line_items(p.price_cloudwatch_alarm("standard", 1)),
        lambda p: sum_line_items(p.price_cloudwatch_alarm("standard", 4)),
    ),
    "api_gateway": _Update(
        "update_api_gateways",
        {"monthly_requests": 99_000_000},
        lambda p: p.get_apigateway_hourly_price("REST", 1_000_000),
        lambda p: p.get_apigateway_hourly_price("REST", 99_000_000),
        blocks_delete=True,
    ),
    "sagemaker_endpoint": _Update(
        "update_sagemaker_endpoints",
        {"instance_count": 3},
        lambda p: p.get_sagemaker_hourly_price("ml.m5.xlarge", "inference", 1),
        lambda p: p.get_sagemaker_hourly_price("ml.m5.xlarge", "inference", 3),
        blocks_delete=True,
    ),
}


def _update_event(label: str, hour: int = 3) -> dict[str, Any]:
    update = _UPDATES[label]
    return _step_event(label, hour, update.action, update.fields)


@pytest.fixture(scope="module")
def update_run(tmp_path_factory: pytest.TempPathFactory) -> ServiceRun:
    """Every repriceable service updated at hour 3."""
    events = []
    for label in _UPDATES:
        events += [_create_event(label), _update_event(label)]
    return _run_all(tmp_path_factory, events, hours=6)


@pytest.mark.parametrize("label", list(_UPDATES))
def test_update_reprices_from_the_hour_it_happens(update_run: ServiceRun, label: str) -> None:
    """The old price bills up to the update, the new price from it, on the CUR itself."""
    (resource,) = tagged(update_run, label)
    prices = update_run.director.pricing_loader
    before, after = _UPDATES[label].before(prices), _UPDATES[label].after(prices)
    assert after > before
    expected = {1: before, 2: before, 3: after, 4: after, 5: after}
    assert resource_cost_by_hour(update_run, resource.id) == pytest.approx(
        {hour: cost for hour, cost in expected.items() if cost}
    )
    assert _refusals(update_run, resource.id) == []


@pytest.fixture(scope="module")
def update_then_delete_run(tmp_path_factory: pytest.TempPathFactory) -> ServiceRun:
    """Every repriceable service updated and deleted at hour 3, then deleted at hour 5."""
    events = []
    for label in _UPDATES:
        events += [
            _create_event(label),
            _update_event(label),
            _delete_event(label, 3),
            _delete_event(label, 5),
        ]
    return _run_all(tmp_path_factory, events, hours=8)


@pytest.mark.parametrize("label", list(_UPDATES))
def test_update_then_delete_in_one_hour(update_then_delete_run: ServiceRun, label: str) -> None:
    """A delete racing an update either wins outright or is refused and can be retried.

    What must not happen is the update finishing afterwards and reviving the resource.
    """
    run = update_then_delete_run
    (resource,) = tagged(run, label)
    blocked = _UPDATES[label].blocks_delete
    expected_refusals = [(3, _delete_event(label, 3)["action"])] if blocked else []
    assert _refusals(run, resource.id) == expected_refusals
    assert resource.state is ResourceState.TERMINATED
    assert _states(run, resource.id)[-1] == "terminated"
    billed = {1, 2, 3, 4} if blocked else {1, 2}
    assert set(resource_cost_by_hour(run, resource.id)) == (set() if label in _FREE else billed)


def test_instance_type_change_needs_a_stop_and_reprices_on_restart(tmp_path: Path) -> None:
    """EC2 resizes only while stopped; the new type's price starts with the restart."""
    actions: list[tuple[int, str, dict[str, Any]]] = [
        (2, "modify_instance_type", {"new_instance_type": "m5.xlarge"}),
        (3, "stop_instances", {}),
        (4, "modify_instance_type", {"new_instance_type": "m5.large"}),
        (5, "start_instances", {}),
    ]
    events = [_create_event("ec2"), *(_step_event("ec2", *action) for action in actions)]
    run = run_events(tmp_path, events, hours=8)

    (instance,) = tagged(run, "ec2")
    assert _refusals(run, instance.id) == [(2, "modify_instance_type")]
    prices = run.director.pricing_loader
    small = prices.get_hourly_price("ec2", "us-east-1", "t3.micro")
    large = prices.get_hourly_price("ec2", "us-east-1", "m5.large")
    assert resource_cost_by_hour(run, instance.id) == pytest.approx(
        {1: small, 2: small, 6: large, 7: large}
    )


@pytest.mark.parametrize(
    ("label", "action"),
    [
        ("rds", "start_rds_instances"),
        ("redshift", "resume_redshift_clusters"),
        ("sagemaker_notebook", "start_sagemaker_notebooks"),
    ],
)
def test_starting_a_running_resource_is_refused(tmp_path: Path, label: str, action: str) -> None:
    """A start that was accepted would put it through start-up again and skip billing hours."""
    run = run_events(tmp_path, [_create_event(label), _step_event(label, 3, action, {})], hours=6)
    (resource,) = tagged(run, label)
    assert _refusals(run, resource.id) == [(3, action)]
    assert set(resource_cost_by_hour(run, resource.id)) == {1, 2, 3, 4, 5}


# Director methods that act on an existing resource, for the services whose guards
# ``test_service_guards.py`` does not list.
_OPERATIONS: list[tuple[str, dict[str, Any]]] = [
    ("terminate_instance", {}),
    ("stop_instance", {}),
    ("start_instance", {}),
    ("interrupt_spot_instance", {}),
    ("modify_instance_type", {"new_instance_type": "m5.large"}),
    ("delete_rds_instance", {}),
    ("stop_rds_instance", {}),
    ("start_rds_instance", {}),
    ("update_rds_extended_support", {"extended_support": True}),
    ("update_eks_cluster_extended_support", {"extended_support": True}),
    ("delete_opensearch_domain", {}),
    ("update_opensearch_domain", {"instance_count": 3}),
    ("delete_s3_bucket", {}),
    ("update_s3_bucket_storage", {"storage_bytes": 1}),
    ("update_s3_bucket_access", {"retrieval_gb": 1.0}),
    ("transition_s3_bucket", {"storage_class": "GLACIER"}),
    ("delete_sqs_queue", {}),
    ("update_sqs_queue", {"monthly_requests": 1}),
    ("delete_sns_topic", {}),
    ("update_sns_topic", {"monthly_notifications": 1}),
    ("delete_nat_gateway", {}),
    ("update_nat_gateway", {"data_processed_gb": 1.0}),
    ("delete_public_ipv4_address", {}),
    ("update_public_ipv4_address", {"address_status": "idle"}),
    ("delete_vpc_endpoint", {}),
    ("update_vpc_endpoint", {"gb_per_hour": 1.0}),
    ("delete_transit_gateway", {}),
    ("delete_transit_gateway_attachment", {}),
    ("update_transit_gateway_attachment", {"gb_per_hour": 1.0}),
    ("delete_secret", {}),
    ("update_secret", {"monthly_api_calls": 1}),
    ("delete_redshift_cluster", {}),
    ("pause_redshift_cluster", {}),
    ("resume_redshift_cluster", {}),
]


def test_operations_reject_missing_and_foreign_resources(tmp_path: Path) -> None:
    """An id that is unknown, or belongs to another service, is refused and changes nothing."""
    director: FluxDirector = make_director(tmp_path)
    bucket_id = director.create_s3_bucket(
        bucket_name="assets", account_id="123456789012", region="us-east-1"
    )
    volume_id = director.create_volume(
        "gp3", size_gb=10, account_id="123456789012", region="us-east-1"
    )
    director.env.run(until=600)
    before = {rid: r.model_copy(deep=True) for rid, r in director.world.resources.items()}

    accepted = []
    for name, arguments in _OPERATIONS:
        foreign = volume_id if "s3" in name else bucket_id
        for target in ("does-not-exist", foreign):
            if getattr(director, name)(target, **arguments):
                accepted.append((name, target))
    director.env.run(until=1200)

    assert accepted == []
    assert director.world.resources == before


# Left out: services whose create event needs a fixed name, so cannot make three, the Glue
# Data Catalog, which an account has one of, and ECS tasks and SageMaker jobs, whose "stop"
# defaults to one resource like every other stop action.
_BULK = [
    label
    for label in _SERVICE_LIFECYCLES
    if label not in {"eks", "ecs", "ecs_service", "ecs_task", "sagemaker_job", "glue_catalog"}
]


@pytest.fixture(scope="module")
def bulk_delete_run(tmp_path_factory: pytest.TempPathFactory) -> ServiceRun:
    """Three resources per service, all deleted by one event that gives no count."""
    events = [
        _step_event(label, 2, action, {"count": 3}) for label, action in _BEFORE_DELETE.items()
    ]
    for label in _BULK:
        events += [_create_event(label, 3), _delete_event(label, 3)]
    return _run_all(tmp_path_factory, events, hours=6)


@pytest.mark.parametrize("label", _BULK)
def test_delete_with_a_selector_and_no_count_deletes_every_match(
    bulk_delete_run: ServiceRun, label: str
) -> None:
    """Every other action defaults to one resource; a delete that did would leave strays billing."""
    resources = tagged(bulk_delete_run, label)
    assert len(resources) == 3
    # A KMS key is still in its pending window when the run ends.
    gone = ResourceState.DELETING if label == "kms" else ResourceState.TERMINATED
    assert {resource.state for resource in resources} == {gone}


# Shape of each service's generated id. Resource ids join the CUR, FOCUS and ground
# truth outputs, and users write selectors against them.
_ARN = r"arn:aws:{}:us-east-1:123456789012:{}"
_ID_FORMATS: dict[str, str] = {
    "ec2": r"i-[0-9a-f]{17}",
    "ebs": r"vol-[0-9a-f]{17}",
    "lambda": _ARN.format("lambda", r"function:[\w-]+"),
    "rds": _ARN.format("rds", r"db:db-[0-9a-f]{8}"),
    "opensearch": _ARN.format("es", r"domain/[\w-]+"),
    "elasticache": _ARN.format("elasticache", r"cluster:[\w-]+"),
    "s3": r"[a-z0-9-]+",
    "sqs": _ARN.format("sqs", r"[\w-]+"),
    "sns": _ARN.format("sns", r"[\w-]+"),
    "athena_workgroup": _ARN.format("athena", r"workgroup/[\w-]+"),
    "athena_capacity_reservation": _ARN.format("athena", r"capacity-reservation/[\w-]+"),
    "glue_job": _ARN.format("glue", r"job/[\w-]+"),
    "glue_crawler": _ARN.format("glue", r"crawler/[\w-]+"),
    "nat_gateway": _ARN.format("ec2", r"natgateway/nat-[0-9a-f]{17}"),
    "public_ipv4": _ARN.format("ec2", r"elastic-ip/eipalloc-[0-9a-f]{17}"),
    "vpc_endpoint": _ARN.format("ec2", r"vpc-endpoint/vpce-[0-9a-f]{17}"),
    "transit_gateway": _ARN.format("ec2", r"transit-gateway/tgw-[0-9a-f]{17}"),
    "transit_gateway_attachment": _ARN.format(
        "ec2", r"transit-gateway-attachment/tgw-attach-[0-9a-f]{17}"
    ),
    "secrets_manager": _ARN.format("secretsmanager", r"secret:[\w-]+-\w{6}"),
    "kms": _ARN.format("kms", r"key/[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}"),
    "redshift": _ARN.format("redshift", r"cluster:[\w-]+"),
    "sagemaker_endpoint": _ARN.format("sagemaker", r"endpoint/[\w-]+"),
    "sagemaker_notebook": _ARN.format("sagemaker", r"notebook-instance/[\w-]+"),
    "sagemaker_job": _ARN.format("sagemaker", r"training-job/[\w-]+"),
}


@pytest.fixture(scope="module")
def generated_ids_run(tmp_path_factory: pytest.TempPathFactory) -> ServiceRun:
    """Five resources of every service with a generated id."""
    return _run_all(tmp_path_factory, [_create_event(label, 5) for label in _ID_FORMATS], hours=1)


@pytest.mark.parametrize("label", list(_ID_FORMATS))
def test_generated_ids_are_distinct_and_aws_shaped(
    generated_ids_run: ServiceRun, label: str
) -> None:
    """Several resources from one event get separate ids in the service's own format."""
    ids = [resource.id for resource in tagged(generated_ids_run, label)]
    assert len(ids) == 5
    assert [i for i in ids if not re.fullmatch(_ID_FORMATS[label], i)] == []
