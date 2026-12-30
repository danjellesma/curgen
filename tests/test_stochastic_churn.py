"""Stochastic churn only touches resources the action can legally act on.

A draw whose only candidates are mid-transition, or younger than the configured
minimum lifetime, must be skipped and counted in ``stochastic_skipped``. It must
not reach the service layer, which would refuse it with a warning.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from curgen.director import FluxDirector
from curgen.models import EC2Resource, ECSTaskResource, RDSResource, ResourceState
from curgen.scenario import ScenarioConfig
from curgen.stochastic import StochasticEvent
from tests.service_helpers import ACCOUNT, REGION, make_director

# service -> (scripted create action, stochastic config key of its removal)
_SERVICES = {
    "ec2": ("launch_instances", "terminate"),
    "lambda": ("create_functions", "delete"),
    "ebs": ("create_volumes", "delete"),
    "dynamodb": ("create_tables", "delete"),
    "rds": ("create_rds_instances", "delete"),
}


@pytest.mark.parametrize("service", list(_SERVICES))
def test_two_removals_at_one_instant_act_once(tmp_path: Path, service: str) -> None:
    """The second draw finds the only candidate already going away and is skipped.

    Two independent draws can share a second, but no seed makes that happen on
    demand, so the timeline is set directly.
    """
    create, remove = _SERVICES[service]
    director = make_director(tmp_path, [{"hour": 0, "action": create, "count": 1}], hours=2)
    action = remove if service == "ec2" else f"{remove}_{service}"
    draw = StochasticEvent(sim_seconds=3600, action=action, service=service)
    director._stochastic_timeline = [draw, draw]

    director.run()

    (resource,) = director.world.resources.values()
    assert resource.state is ResourceState.TERMINATED
    assert director.stochastic_skipped == 1


@pytest.mark.parametrize(
    ("before", "action", "after"),
    [
        ([], "stop", ResourceState.STOPPED),
        ([], "terminate", ResourceState.TERMINATED),
        (
            [
                {"hour": 1, "action": "stop_instances", "count": 1},
                {"hour": 1, "action": "stop_rds_instances", "count": 1},
            ],
            "start",
            ResourceState.RUNNING,
        ),
    ],
    ids=["stop", "terminate", "start"],
)
def test_ec2_draws_pass_over_other_services(
    tmp_path: Path, before: list[dict[str, Any]], action: str, after: ResourceState
) -> None:
    """An EC2 draw acts on the instance, though other services' IDs sort before it.

    A container task can be running and a database stopped too, and an ARN sorts before
    ``i-``, so the draw used to pick it, be refused, and not count as skipped.
    """
    events = [
        {"hour": 0, "action": "create_rds_instances", "count": 1},
        {"hour": 0, "action": "create_ecs_clusters", "count": 1},
        {"hour": 0, "action": "launch_instances", "count": 1},
        {"hour": 1, "action": "run_ecs_tasks", "count": 1},
        *before,
    ]
    director = make_director(tmp_path, events, hours=4)
    draw = StochasticEvent(sim_seconds=2 * 3600, action=action, service="ec2")
    director._stochastic_timeline = [draw]

    director.run()

    resources = list(director.world.resources.values())
    (instance,) = (r for r in resources if isinstance(r, EC2Resource))
    others = [r.id for r in resources if isinstance(r, RDSResource | ECSTaskResource)]
    assert len(others) == 2
    assert max(others) < instance.id
    assert instance.state is after
    assert director.stochastic_skipped == 0


def test_ec2_draw_with_only_other_services_is_skipped(tmp_path: Path) -> None:
    events = [{"hour": 0, "action": "create_volumes", "count": 1, "size_gb": 10}]
    director = make_director(tmp_path, events, hours=3)
    director._stochastic_timeline = [
        StochasticEvent(sim_seconds=3600, action="stop", service="ec2")
    ]

    director.run()

    assert director.stochastic_skipped == 1


@pytest.mark.parametrize(("min_lifetime_hours", "removed"), [(48, 0), (6, 3)])
@pytest.mark.parametrize("service", list(_SERVICES))
def test_minimum_lifetime_protects_young_resources(
    tmp_path: Path, service: str, min_lifetime_hours: int, removed: int
) -> None:
    """With three draws a day, a two-day minimum blocks them all; six hours blocks none.

    Resources start a day old and the run lasts 20 hours, so none ever reaches 48.
    """
    remove = _SERVICES[service][1]
    baseline: dict[str, Any] = {"service": service, "count": 4, "age_days": 1}
    if service == "ec2":
        baseline["instance_type"] = "t3.micro"
    scenario = ScenarioConfig.model_validate(
        {
            "seed": 42,
            "company": "test-company",
            "simulation": {
                "start_date": "2024-01-15T00:00:00Z",
                "duration_hours": 20,
                "accounts": [{"id": ACCOUNT, "name": "test-account", "regions": [REGION]}],
            },
            "baseline": {"resources": [baseline]},
            "stochastic_events": {
                service: {
                    remove: {"rate_per_day": [3, 3], "min_lifetime_hours": min_lifetime_hours}
                }
            },
        }
    )
    director = FluxDirector(scenario=scenario, output_dir=tmp_path)
    director.run()

    states = [resource.state for resource in director.world.resources.values()]
    assert states.count(ResourceState.TERMINATED) == removed
    assert director.stochastic_skipped == 3 - removed
