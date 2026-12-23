"""Stochastic events for Lambda, EBS, DynamoDB and RDS: config, planning and execution."""

from __future__ import annotations

import random
from collections import Counter
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from curgen.director import FluxDirector
from curgen.models import DynamoDBResource, EBSResource, LambdaResource, RDSResource, ResourceState
from curgen.scenario import ScenarioConfig, StochasticEventsConfig
from curgen.stochastic import StochasticEvent, StochasticPlanner

DAY = 86_400
_SERVICES = ("lambda", "ebs", "dynamodb", "rds")

# Every range collapsed to one value, so each planned event's fields are known.
_FIXED: dict[str, Any] = {
    "lambda": {
        "create": {
            "rate_per_day": [2, 2],
            "runtimes": ["nodejs20.x"],
            "memory_range": [256, 256],
            "tags": {"team": "web"},
        },
        "delete": {"rate_per_day": [1, 1], "min_lifetime_hours": 2},
    },
    "ebs": {
        "create": {
            "rate_per_day": [3, 3],
            "volume_types": ["gp2"],
            "size_range": [120, 120],
            "tags": {"team": "data"},
        },
        "delete": {"rate_per_day": [1, 1], "min_lifetime_hours": 3},
    },
    "dynamodb": {
        "create": {
            "rate_per_day": [2, 2],
            "billing_modes": ["PROVISIONED"],
            "rcu_range": [10, 10],
            "wcu_range": [6, 6],
            "tags": {"team": "api"},
        },
        "delete": {"rate_per_day": [1, 1], "min_lifetime_hours": 4},
    },
    "rds": {
        "create": {
            "rate_per_day": [1, 1],
            "db_instance_classes": ["db.t3.small"],
            "engines": ["postgres"],
            "allocated_storage_range": [30, 30],
            "tags": {"team": "core"},
        },
        "delete": {"rate_per_day": [2, 2], "min_lifetime_hours": 5},
    },
}


def _plan(config: dict[str, Any], *, seconds: int = DAY, seed: int = 42) -> list[StochasticEvent]:
    """The timeline a planner makes for a ``stochastic_events`` block."""
    parsed = StochasticEventsConfig.model_validate(config)
    return StochasticPlanner(parsed, seconds, random.Random(seed)).generate_timeline()


@pytest.mark.parametrize("service", _SERVICES)
@pytest.mark.parametrize("kind", ["create", "delete"])
@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"rate_per_day": [5, 2]}, "min.*max"),
        ({"rate_per_day": [-1, 2]}, ">= 0"),
        ({"rate_per_dya": [1, 2]}, "rate_per_dya"),
    ],
)
def test_invalid_rates_and_unknown_keys_are_load_errors(
    service: str, kind: str, overrides: dict[str, Any], message: str
) -> None:
    """A reversed rate would otherwise crash the planner mid-run."""
    block = {"rate_per_day": [1, 2], **overrides}
    with pytest.raises(ValidationError, match=message):
        StochasticEventsConfig.model_validate({service: {kind: block}})


@pytest.mark.parametrize("service", _SERVICES)
def test_delete_selectors_are_validated(service: str) -> None:
    """A misspelt selector key must not silently mean "any resource"."""
    block = {"delete": {"rate_per_day": [1, 1], "selector": "nonsense=web"}}
    with pytest.raises(ValidationError, match="Unknown selector key"):
        StochasticEventsConfig.model_validate({service: block})


@pytest.mark.parametrize(
    ("service", "creates", "deletes", "fields"),
    [
        ("lambda", 2, 1, {"runtime": "nodejs20.x", "memory_mb": 256, "tags": {"team": "web"}}),
        ("ebs", 3, 1, {"volume_type": "gp2", "size_gb": 120, "tags": {"team": "data"}}),
        (
            "dynamodb",
            2,
            1,
            {"billing_mode": "PROVISIONED", "rcu": 10, "wcu": 6, "tags": {"team": "api"}},
        ),
        (
            "rds",
            1,
            2,
            {
                "db_instance_class": "db.t3.small",
                "engine": "postgres",
                "allocated_storage": 30,
                "tags": {"team": "core"},
            },
        ),
    ],
)
def test_planner_draws_the_configured_rate_each_day(
    service: str, creates: int, deletes: int, fields: dict[str, Any]
) -> None:
    """Two days draw twice the daily rate, and each event carries the configured settings."""
    timeline = _plan({service: _FIXED[service]}, seconds=2 * DAY)

    expected_days = Counter(
        {
            (action, day): count
            for action, count in (("create", creates), ("delete", deletes))
            for day in (0, 1)
        }
    )
    seen = Counter(
        (event.action.removesuffix(f"_{service}"), event.sim_seconds // DAY) for event in timeline
    )
    assert seen == expected_days
    assert {event.service for event in timeline} == {service}
    for event in timeline:
        if event.action.startswith("create"):
            assert {name: getattr(event, name) for name in fields} == fields
        else:
            assert event.min_lifetime_hours == _FIXED[service]["delete"]["min_lifetime_hours"]


def test_partial_last_day_stays_inside_the_run() -> None:
    """A six-hour run still draws its daily rate, with every event inside the six hours."""
    timeline = _plan(_FIXED, seconds=6 * 3600)
    assert len(timeline) == 13
    assert all(0 <= event.sim_seconds < 6 * 3600 for event in timeline)


def test_timeline_is_ordered_across_services_and_follows_the_seed() -> None:
    """The director replays the list in order, so it must be sorted; seeds must matter."""
    timeline = _plan(_FIXED, seconds=2 * DAY)
    assert [event.sim_seconds for event in timeline] == sorted(e.sim_seconds for e in timeline)
    assert {event.service for event in timeline} == set(_SERVICES)
    assert timeline == _plan(_FIXED, seconds=2 * DAY)
    assert timeline != _plan(_FIXED, seconds=2 * DAY, seed=99)
    assert _plan({}) == []


def _run(output_dir: Path) -> FluxDirector:
    """Two days of the fixed-rate events on all four services."""
    scenario = ScenarioConfig.model_validate(
        {
            "company": "Test Corp",
            "seed": 42,
            "simulation": {
                "start_date": "2024-01-01T00:00:00",
                "duration_hours": 48,
                "accounts": [{"id": "123456789012", "name": "prod", "regions": ["us-east-1"]}],
            },
            "demand": {"enabled": False},
            "stochastic_events": _FIXED,
        }
    )
    director = FluxDirector(scenario=scenario, output_dir=output_dir)
    director.run()
    return director


def test_director_creates_what_was_planned_and_accounts_for_every_delete(tmp_path: Path) -> None:
    """Planned settings reach the resources; each delete either lands or is counted as skipped."""
    director = _run(tmp_path / "first")
    resources = list(director.world.resources.values())

    counts = Counter(resource.resource_type for resource in resources)
    assert counts == {"lambda": 4, "ebs": 6, "dynamodb": 4, "rds": 2}
    for resource in resources:
        if isinstance(resource, LambdaResource):
            settings: tuple[Any, ...] = (resource.runtime, resource.memory_mb)
            expected: tuple[Any, ...] = ("nodejs20.x", 256)
        elif isinstance(resource, EBSResource):
            settings, expected = (resource.volume_type, resource.size_gb), ("gp2", 120)
        elif isinstance(resource, DynamoDBResource):
            settings = (resource.read_capacity_units, resource.write_capacity_units)
            expected = (10, 6)
        else:
            assert isinstance(resource, RDSResource)
            settings = (
                resource.db_instance_class,
                resource.engine,
                resource.allocated_storage,
            )
            expected = ("db.t3.small", "postgres", 30)
        assert settings == expected

    planned_deletes = 2 * (1 + 1 + 1 + 2)
    removed = sum(resource.state is ResourceState.TERMINATED for resource in resources)
    assert removed > 0
    assert removed + director.stochastic_skipped == planned_deletes

    repeat = _run(tmp_path / "second")
    assert repeat.world.resources == director.world.resources
