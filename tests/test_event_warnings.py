"""Scripted events that silently do nothing are recorded as event warnings."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from curgen.data import data_root
from curgen.input_fields import ACTION_FIELDS, NO_DEFAULT_UPDATE_ACTIONS, missing_update_fields
from curgen.scenario import ScriptedEvent, load_scenario
from tests.cli_helpers import read_manifest, run_cli, write_scenario
from tests.service_helpers import make_director, run_events

NO_CLUSTER_CASES = [
    pytest.param(
        {
            "hour": 0,
            "action": "create_eks_nodegroups",
            "instance_types": ["m5.large"],
            "desired_size": 1,
        },
        "EKS",
        id="eks-nodegroup",
    ),
    pytest.param(
        {"hour": 0, "action": "create_ecs_services", "desired_size": 1},
        "ECS",
        id="ecs-service",
    ),
    pytest.param(
        {"hour": 0, "action": "run_ecs_tasks", "count": 1},
        "ECS",
        id="ecs-task",
    ),
]


def _run_director(tmp_path: Path, events: list[dict[str, Any]], hours: int = 4) -> Any:
    director = make_director(tmp_path, events, hours=hours)
    director.run()
    return director


@pytest.mark.parametrize(("event", "family"), NO_CLUSTER_CASES)
def test_no_cluster_name_and_no_existing_cluster_creates_nothing(
    tmp_path: Path, event: dict[str, Any], family: str
) -> None:
    director = _run_director(tmp_path, [event])
    assert director.world.get_all_resources() == []
    assert director.zero_match_events == []
    assert director.refused_actions == []
    (warning,) = director.event_warnings
    assert warning["hour"] == 0
    assert warning["action"] == event["action"]
    assert "no cluster_name" in warning["reason"]
    assert f"no existing {family} cluster" in warning["reason"]


@pytest.mark.parametrize(("event", "family"), NO_CLUSTER_CASES)
def test_explicit_missing_cluster_still_creates_and_bills_but_warns(
    tmp_path: Path, event: dict[str, Any], family: str
) -> None:
    run = run_events(
        tmp_path,
        [{**event, "cluster_name": "missing-cluster"}],
        hours=2,
    )
    assert len(run.director.world.get_all_resources()) == 1
    assert sum(run.cost_by_hour().values()) > 0
    (warning,) = run.director.event_warnings
    assert warning["action"] == event["action"]
    assert "matches no existing" in warning["reason"]
    assert family in warning["reason"]


@pytest.mark.parametrize(
    ("cluster_action", "child_event"),
    [
        (
            {"hour": 0, "action": "create_eks_clusters", "cluster_name": "named-cluster"},
            {
                "hour": 1,
                "action": "create_eks_nodegroups",
                "cluster_name": "named-cluster",
                "instance_types": ["m5.large"],
                "desired_size": 1,
            },
        ),
        (
            {"hour": 0, "action": "create_ecs_clusters", "cluster_name": "named-cluster"},
            {
                "hour": 1,
                "action": "create_ecs_services",
                "cluster_name": "named-cluster",
                "desired_size": 1,
            },
        ),
        (
            {"hour": 0, "action": "create_ecs_clusters", "cluster_name": "named-cluster"},
            {
                "hour": 1,
                "action": "run_ecs_tasks",
                "cluster_name": "named-cluster",
                "count": 1,
            },
        ),
    ],
    ids=["eks-nodegroup", "ecs-service", "ecs-task"],
)
def test_explicit_matching_cluster_produces_no_warning(
    tmp_path: Path, cluster_action: dict[str, Any], child_event: dict[str, Any]
) -> None:
    director = _run_director(tmp_path, [cluster_action, child_event])
    assert director.event_warnings == []
    assert len(director.world.get_all_resources()) == 2


def test_modify_instance_type_without_new_type_does_nothing_and_warns(tmp_path: Path) -> None:
    director = _run_director(
        tmp_path,
        [
            {"hour": 0, "action": "launch_instances", "count": 1, "instance_type": "t3.micro"},
            {
                "hour": 1,
                "action": "modify_instance_type",
                "count": 1,
                "selector": "instance_type=t3.micro",
            },
        ],
    )
    (warning,) = director.event_warnings
    assert warning["hour"] == 1
    assert warning["action"] == "modify_instance_type"
    assert "new_instance_type" in warning["reason"]
    assert director.zero_match_events == []
    assert director.refused_actions == []
    (instance,) = director.world.get_all_resources()
    assert instance.instance_type == "t3.micro"


def test_silent_commitment_skips_are_recorded(tmp_path: Path) -> None:
    director = _run_director(
        tmp_path,
        [
            {"hour": 0, "action": "purchase_savings_plan"},
            {"hour": 1, "action": "expire_commitment"},
            {"hour": 2, "action": "expire_commitment", "name": "does-not-exist"},
        ],
    )
    assert [w["action"] for w in director.event_warnings] == [
        "purchase_savings_plan",
        "expire_commitment",
        "expire_commitment",
    ]
    assert "hourly_commitment" in director.event_warnings[0]["reason"]
    assert "commitment_id or name" in director.event_warnings[1]["reason"]
    assert "does-not-exist" in director.event_warnings[2]["reason"]


def test_event_warnings_fail_strict_and_are_in_the_manifest(tmp_path: Path) -> None:
    scenario = write_scenario(
        tmp_path / "scenario.yaml",
        {
            "company": "Test Corp",
            "seed": 42,
            "simulation": {
                "start_date": "2024-01-01T00:00:00Z",
                "duration_hours": 2,
                "accounts": [{"id": "123456789012", "name": "test", "regions": ["us-east-1"]}],
            },
            "scripted_events": [{"hour": 0, "action": "create_ecs_services"}],
        },
    )
    result = run_cli("run", "--scenario", scenario, "--output", tmp_path / "plain")
    assert result.code == 0
    assert "Event warnings: 1" in result.out
    (run_dir,) = (tmp_path / "plain").iterdir()
    diagnostics = read_manifest(run_dir)["diagnostics"]
    assert diagnostics["zero_match_events"] == []
    assert diagnostics["refused_actions"] == []
    (warning,) = diagnostics["event_warnings"]
    assert warning["hour"] == 0
    assert warning["action"] == "create_ecs_services"
    assert "no existing ECS cluster" in warning["reason"]

    strict = run_cli("run", "--scenario", scenario, "--output", tmp_path / "strict", "--strict")
    assert strict.code == 3
    assert "1 event warnings" in strict.err
    assert "see warnings above and manifest.json" in strict.err


def test_clean_scenario_has_no_event_warnings(tmp_path: Path) -> None:
    director = _run_director(
        tmp_path,
        [{"hour": 0, "action": "launch_instances", "count": 1, "instance_type": "t3.micro"}],
    )
    assert director.event_warnings == []
    assert director.zero_match_events == []
    assert director.refused_actions == []


@pytest.mark.parametrize("action", sorted(NO_DEFAULT_UPDATE_ACTIONS))
def test_update_that_sets_nothing_is_reported(tmp_path: Path, action: str) -> None:
    director = _run_director(tmp_path, [{"hour": 0, "action": action, "selector": "all"}])
    (warning,) = director.event_warnings
    assert warning["action"] == action
    assert "nothing was changed" in warning["reason"]


def test_update_with_an_explicit_zero_is_not_reported(tmp_path: Path) -> None:
    events = [
        {"hour": 0, "action": "create_load_balancers", "lcu_hours": 5},
        {"hour": 2, "action": "update_load_balancers", "selector": "all", "lcu_hours": 0},
    ]
    assert _run_director(tmp_path, events).event_warnings == []


def test_every_selecting_update_is_classified() -> None:
    """A new update action must be listed, or named here because it has a default."""
    has_default = {"update_s3_bucket_storage", "update_log_group_retention"}
    own_warning = {"modify_instance_type"}
    updates = {a for a in ACTION_FIELDS if a.startswith(("update_", "modify_", "scale_"))}
    assert updates == NO_DEFAULT_UPDATE_ACTIONS | has_default | own_warning


def test_no_shipped_scenario_has_an_update_that_sets_nothing() -> None:
    paths = sorted((data_root() / "scenarios").rglob("*.yaml"))
    checked = 0
    for path in paths:
        if path.name == "catalog.yaml":
            continue
        events: list[ScriptedEvent] = load_scenario(str(path)).scripted_events
        assert [e for e in events if missing_update_fields(e)] == [], path.name
        checked += 1
    assert checked > 40
