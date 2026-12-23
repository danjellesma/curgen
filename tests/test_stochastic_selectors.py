"""Stochastic deletes must honour their selector (issue #98).

The planner already carries a ``selector`` on stochastic delete events, but the
``delete_lambda``, ``delete_ebs``, ``delete_dynamodb`` and ``delete_rds``
branches of ``_stochastic_process`` ignored it and deleted resources the
scenario meant to protect. These tests drive the real ``FluxDirector`` and
check both the selector path and the unchanged no-selector path.
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

import pytest

from curgen.director import FluxDirector
from curgen.models import ResourceState
from curgen.scenario import ScenarioConfig
from curgen.stochastic import StochasticEvent

_ACCOUNT = "123456789012"
_REGION = "us-east-1"

_CREATE_EVENTS: dict[str, dict[str, Any]] = {
    "lambda": {"action": "create_functions", "count": 1},
    "ebs": {"action": "create_volumes", "count": 1, "size_gb": 10},
    "dynamodb": {"action": "create_tables", "count": 1},
    "rds": {"action": "create_rds_instances", "count": 1},
}

_DELETE_ACTIONS = {
    "lambda": "delete_lambda",
    "ebs": "delete_ebs",
    "dynamodb": "delete_dynamodb",
    "rds": "delete_rds",
}


def _scenario(
    service: str,
    *,
    selector: str | None,
    duration_hours: int,
    resource_tags: list[dict[str, str]],
    rate_per_day: tuple[int, int] = (1, 1),
) -> ScenarioConfig:
    events: list[dict[str, Any]] = [
        {
            "hour": 0,
            "action": _CREATE_EVENTS[service]["action"],
            "count": 1,
            "tags": tags,
            **{
                key: value
                for key, value in _CREATE_EVENTS[service].items()
                if key not in ("action", "count")
            },
        }
        for tags in resource_tags
    ]
    delete_config: dict[str, Any] = {"rate_per_day": list(rate_per_day)}
    if selector is not None:
        delete_config["selector"] = selector
    return ScenarioConfig.model_validate(
        {
            "seed": 42,
            "company": "Test Corp",
            "simulation": {
                "start_date": "2024-01-01T00:00:00",
                "duration_hours": duration_hours,
                "accounts": [{"id": _ACCOUNT, "name": "test", "regions": [_REGION]}],
            },
            "demand": {"enabled": False},
            "stochastic_events": {service: {"delete": delete_config}},
            "scripted_events": events,
        }
    )


def _run(scenario: ScenarioConfig) -> FluxDirector:
    output = Path(tempfile.mkdtemp())
    director = FluxDirector(scenario=scenario, output_dir=output)
    director.run()
    return director


def _resources(director: FluxDirector, resource_type: str) -> list[Any]:
    return [
        resource
        for resource in director.world.resources.values()
        if resource.resource_type == resource_type
    ]


def test_selector_matching_nothing_deletes_nothing_across_services() -> None:
    """The issue's reproduction: three keep=yes resources per service survive 48 hours."""
    services = ("lambda", "ebs", "dynamodb", "rds")
    events: list[dict[str, Any]] = [
        {
            "hour": 0,
            "action": _CREATE_EVENTS[service]["action"],
            "count": 3,
            "tags": {"keep": "yes"},
            **{
                key: value
                for key, value in _CREATE_EVENTS[service].items()
                if key not in ("action", "count")
            },
        }
        for service in services
    ]
    scenario = ScenarioConfig.model_validate(
        {
            "seed": 42,
            "company": "Test Corp",
            "simulation": {
                "start_date": "2024-01-01T00:00:00",
                "duration_hours": 48,
                "accounts": [{"id": _ACCOUNT, "name": "test", "regions": [_REGION]}],
            },
            "demand": {"enabled": False},
            "stochastic_events": {
                service: {
                    "delete": {"rate_per_day": [1, 1], "selector": "tag:keep=no"},
                }
                for service in services
            },
            "scripted_events": events,
        }
    )
    director = _run(scenario)
    for service in services:
        resources = _resources(director, service)
        assert len(resources) == 3, service
        assert all(resource.state != ResourceState.TERMINATED for resource in resources), service
    assert all(event.selector == "tag:keep=no" for event in director._stochastic_timeline)
    assert director.stochastic_skipped == len(director._stochastic_timeline)
    assert len(director._stochastic_timeline) == 8


@pytest.mark.parametrize("service", ["lambda", "ebs", "dynamodb", "rds"])
def test_selector_targets_only_matching_resources(service: str) -> None:
    """Only a resource matching the selector is deleted; tagged-protected ones survive."""
    scenario = _scenario(
        service,
        selector="tag:keep=no",
        duration_hours=24,
        resource_tags=[
            {"keep": "no", "slot": "1"},
            {"keep": "yes", "slot": "2"},
            {"keep": "no", "slot": "3"},
        ],
    )
    director = _run(scenario)
    resources = _resources(director, service)
    assert len(resources) == 3
    terminated = [r for r in resources if r.state == ResourceState.TERMINATED]
    protected = [r for r in resources if r.tags.get("keep") == "yes"]
    assert len(terminated) == 1
    assert terminated[0].tags.get("keep") == "no"
    assert protected[0].state != ResourceState.TERMINATED
    assert director.stochastic_skipped == 0


@pytest.mark.parametrize("service", ["lambda", "ebs", "dynamodb", "rds"])
def test_no_selector_still_deletes_lowest_id_resource(service: str) -> None:
    """Omitting the selector keeps the original sorted-first target selection."""
    scenario = _scenario(
        service,
        selector=None,
        duration_hours=24,
        resource_tags=[
            {"keep": "yes", "slot": "1"},
            {"keep": "yes", "slot": "2"},
            {"keep": "yes", "slot": "3"},
        ],
    )
    director = _run(scenario)
    resources = _resources(director, service)
    terminated = [r for r in resources if r.state == ResourceState.TERMINATED]
    expected_id = min(resource.id for resource in resources)
    assert [r.id for r in terminated] == [expected_id]
    assert director.stochastic_skipped == 0


def test_ec2_stochastic_terminate_honours_selector() -> None:
    """The EC2 branch already filtered by selector; keep it that way."""
    scenario = ScenarioConfig.model_validate(
        {
            "seed": 42,
            "company": "Test Corp",
            "simulation": {
                "start_date": "2024-01-01T00:00:00",
                "duration_hours": 2,
                "accounts": [{"id": _ACCOUNT, "name": "test", "regions": [_REGION]}],
            },
            "demand": {"enabled": False},
            "scripted_events": [
                {
                    "hour": 0,
                    "action": "launch_instances",
                    "instance_type": "t3.micro",
                    "tags": {"keep": "yes"},
                },
                {
                    "hour": 0,
                    "action": "launch_instances",
                    "instance_type": "t3.micro",
                    "tags": {"keep": "no"},
                },
            ],
        }
    )
    output = Path(tempfile.mkdtemp())
    director = FluxDirector(scenario=scenario, output_dir=output)
    director._stochastic_timeline = [
        StochasticEvent(
            sim_seconds=3600,
            action="terminate",
            service="ec2",
            selector="tag:keep=no",
        )
    ]
    director.run()
    ec2 = [r for r in director.world.resources.values() if r.resource_type == "ec2"]
    assert len(ec2) == 2
    assert [r.state for r in ec2 if r.tags.get("keep") == "no"] == [ResourceState.TERMINATED]
    assert [r.state for r in ec2 if r.tags.get("keep") == "yes"] == [ResourceState.RUNNING]
