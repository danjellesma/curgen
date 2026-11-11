"""Every service's create, transition and delete path, driven through the director."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from curgen.director import FluxDirector
from curgen.models import Resource, ResourceState
from curgen.scenario import ScenarioConfig


def _make_scenario(scripted_events: list[dict[str, Any]], duration_hours: int) -> ScenarioConfig:
    """A one-account, one-region scenario running only the given scripted events."""
    return ScenarioConfig(
        scenario_name="lifecycle",
        company="Test Corp",
        seed=42,
        simulation={
            "start_date": "2024-01-01T00:00:00",
            "duration_hours": duration_hours,
            "accounts": [{"id": "123456789012", "name": "test", "regions": ["us-east-1"]}],
        },
        scripted_events=scripted_events,
    )


# label -> ordered (action, fields) steps. The first step creates the resource
# tagged Svc=<label>; every later step selects on that tag. Each step runs 6
# hours after the previous one.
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
    "eks": [("create_eks_clusters", {"cluster_name": "c1"}), ("delete_eks_clusters", {})],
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
    "ecs": [("create_ecs_clusters", {"cluster_name": "e1"}), ("delete_ecs_clusters", {})],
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
    "cloudwatch_logs": [("create_log_groups", {}), ("delete_log_groups", {})],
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
        ("cancel_kms_key_deletions", {}),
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
    "kms": {_S},
    "redshift": {_S, _P},
    "bedrock": {ResourceState.DELETING},
}

_PREREQUISITES: dict[str, dict[str, Any]] = {
    "eks_nodegroup": {"action": "create_eks_clusters", "cluster_name": "c1"},
    "ecs_service": {"action": "create_ecs_clusters", "cluster_name": "e1"},
    "ecs_task": {"action": "create_ecs_clusters", "cluster_name": "e1"},
}


class TestServiceLifecycles:
    """Run each service's real lifecycle and check it reaches every state it should.

    Each lifecycle must end TERMINATED having passed through its expected states, so a
    transition step that silently does nothing fails instead of being skipped.
    """

    @pytest.mark.parametrize("label", list(_SERVICE_LIFECYCLES))
    def test_lifecycle_reaches_every_state(self, tmp_path: Path, label: str) -> None:
        events: list[dict[str, Any]] = []
        if label in _PREREQUISITES:
            events.append({"hour": 0, "count": 1, **_PREREQUISITES[label]})
        (create, create_fields), *rest = _SERVICE_LIFECYCLES[label]
        events.append(
            {"hour": 0, "action": create, "count": 1, "tags": {"Svc": label}, **create_fields}
        )
        hour = 0
        for action, fields in rest:
            hour += 6
            events.append(
                {
                    "hour": hour,
                    "action": action,
                    "count": 1,
                    "selector": f"tag:Svc={label}",
                    **fields,
                }
            )

        director = FluxDirector(
            # 48h tail: KMS deletion waits its pending window (30 simulated hours by default).
            scenario=_make_scenario(scripted_events=events, duration_hours=hour + 48),
            output_dir=tmp_path,
        )

        original_notify = director._notify_state_change
        states_seen: list[ResourceState] = []

        def recording_notify(
            resource: Resource, old_state: ResourceState, new_state: ResourceState, *args: Any
        ) -> None:
            if resource.tags.get("Svc") == label:
                states_seen.append(new_state)
            original_notify(resource, old_state, new_state, *args)

        director._notify_state_change = recording_notify  # type: ignore[method-assign]
        director.run()

        # The lifecycle must actually have run, or the checks above prove nothing.
        assert states_seen, f"{label}: no state notifications for the tagged resource"
        assert states_seen[-1] == _T, (
            f"{label}: lifecycle ended in {states_seen[-1]}, not TERMINATED: {states_seen}"
        )
        missing = _EXTRA_STATES.get(label, set()) - set(states_seen)
        assert not missing, f"{label}: never reached {missing}; saw {states_seen}"
