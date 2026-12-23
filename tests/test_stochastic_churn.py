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
from curgen.models import ResourceState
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
