"""Scenario mistakes that would otherwise be ignored at run time are rejected on load.

A mistyped selector matches nothing, an event past the end never fires, and a reversed
range or an unpriced Spot launch has no sensible meaning. None of them would crash the
simulation, so without these checks the user gets a plausible bill for the wrong scenario.
"""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from curgen.scenario import ScenarioConfig

ACCOUNT = "123456789012"


def _load(**overrides: Any) -> ScenarioConfig:
    """Validate a 24-hour scenario with the given top-level sections."""
    return ScenarioConfig.model_validate(
        {
            "company": "Test Corp",
            "seed": 42,
            "simulation": {
                "start_date": "2024-01-01T00:00:00",
                "duration_hours": 24,
                "accounts": [{"id": ACCOUNT, "name": "Test", "regions": ["us-east-1"]}],
            },
            **overrides,
        }
    )


def _pattern(**action: Any) -> dict[str, Any]:
    return {
        "patterns": [
            {"name": "p", "schedule": "daily 09:00-17:00", "actions_on_end": [action]},
        ]
    }


def _anomaly(day: int = 0, hour: int = 0, **action: Any) -> dict[str, Any]:
    events = [action or {"action": "launch_instances"}]
    return {
        "anomalies": [
            {
                "name": "late",
                "day": day,
                "hour": hour,
                "description": "d",
                "severity": "low",
                "events": events,
            }
        ]
    }


_STOCHASTIC_SELECTING = [
    ("ec2", "terminate"),
    ("ec2", "stop"),
    ("ec2", "start"),
    ("lambda", "delete"),
    ("ebs", "delete"),
    ("dynamodb", "delete"),
    ("rds", "delete"),
]
_STOCHASTIC_CREATING = [
    ("ec2", "launch"),
    ("lambda", "create"),
    ("ebs", "create"),
    ("dynamodb", "create"),
    ("rds", "create"),
]


def _stochastic(service: str, operation: str, **fields: Any) -> dict[str, Any]:
    config: dict[str, Any] = {"rate_per_day": [1, 2]}
    if operation == "launch":
        config["instance_types"] = [{"type": "t3.micro", "weight": 1.0}]
    return {"stochastic_events": {service: {operation: config | fields}}}


class TestSelectors:
    @pytest.mark.parametrize(
        "sections",
        [
            {"scripted_events": [{"hour": 0, "action": "terminate_instances", "selector": "BAD"}]},
            _pattern(action="terminate_instances", selector="BAD"),
            _anomaly(action="terminate_instances", selector="BAD"),
            *(_stochastic(s, op, selector="BAD") for s, op in _STOCHASTIC_SELECTING),
        ],
        ids=[
            "scripted-event",
            "pattern",
            "anomaly",
            *(f"stochastic-{s}-{op}" for s, op in _STOCHASTIC_SELECTING),
        ],
    )
    def test_every_section_checks_selector_keys(self, sections: dict[str, Any]) -> None:
        """`tagg:` is a mistyped prefix, not a tag key, however free-form tag keys are."""

        def with_selector(node: Any, selector: str) -> Any:
            if isinstance(node, dict):
                return {k: with_selector(v, selector) for k, v in node.items()}
            if isinstance(node, list):
                return [with_selector(v, selector) for v in node]
            return selector if node == "BAD" else node

        for bad in ("instance_typ=t3.micro", "tag:Team=a,tagg:Team=b"):
            with pytest.raises(ValidationError, match="Unknown selector key"):
                _load(**with_selector(sections, bad))
        for good in ("all", "state=running,tag:any key=b"):
            _load(**with_selector(sections, good))


class TestStochasticRates:
    @pytest.mark.parametrize(("service", "operation"), _STOCHASTIC_SELECTING + _STOCHASTIC_CREATING)
    def test_rate_range(self, service: str, operation: str) -> None:
        with pytest.raises(ValidationError, match="rate_per_day values must be >= 0"):
            _load(**_stochastic(service, operation, rate_per_day=[-1, 2]))
        with pytest.raises(ValidationError, match=r"min \(3\) must be <= max \(2\)"):
            _load(**_stochastic(service, operation, rate_per_day=[3, 2]))
        _load(**_stochastic(service, operation, rate_per_day=[0, 0]))

    @pytest.mark.parametrize(
        ("weights", "accepted"),
        [([0.33, 0.33, 0.33], True), ([0.5, 0.4], False), ([0.6, 0.5], False)],
    )
    def test_launch_weights_sum_to_one(self, weights: list[float], accepted: bool) -> None:
        """Thirds written to two decimals are close enough; a forgotten type is not."""
        types = [{"type": "t3.micro", "weight": w} for w in weights]
        sections = _stochastic("ec2", "launch", instance_types=types)
        if accepted:
            _load(**sections)
        else:
            with pytest.raises(ValidationError, match="weights must sum to"):
                _load(**sections)


class TestPastTheEnd:
    """Hours run from 0 to ``duration_hours - 1``."""

    def test_scripted_event(self) -> None:
        def event(hour: int) -> dict[str, Any]:
            return {"scripted_events": [{"hour": hour, "action": "terminate_instances"}]}

        _load(**event(23))
        with pytest.raises(ValidationError, match=r"terminate_instances.*24"):
            _load(**event(24))

    def test_anomaly(self) -> None:
        """It would never fire, yet still be listed in ``anomalies.json`` as an answer."""
        _load(**_anomaly(day=0, hour=23))
        with pytest.raises(ValidationError, match="late"):
            _load(**_anomaly(day=1, hour=0))


class TestSpot:
    """CURGen has no Spot price source, so a scenario must declare its discount."""

    _SPOT = {"action": "launch_instances", "purchase_option": "spot"}

    @pytest.mark.parametrize(
        ("sections", "location"),
        [
            ({"scripted_events": [{"hour": 3, **_SPOT}]}, "scripted event at hour 3"),
            (
                {
                    "baseline": {
                        "resources": [
                            {"service": "ec2", "account_id": ACCOUNT, "purchase_option": "spot"}
                        ]
                    }
                },
                r"baseline\.resources\[0\]",
            ),
            (_pattern(**_SPOT), r"patterns\[0\]\.p"),
            (_anomaly(**_SPOT), r"anomalies\[0\]\.late"),
        ],
        ids=["scripted-event", "baseline", "pattern", "anomaly"],
    )
    def test_use_without_pricing_is_named(self, sections: dict[str, Any], location: str) -> None:
        with pytest.raises(ValidationError, match=location):
            _load(**sections)
        _load(spot={"discount_percent": 65}, **sections)

    def test_only_ec2_baseline_resources_can_be_spot(self) -> None:
        resource = {"service": "rds", "account_id": ACCOUNT, "purchase_option": "spot"}
        with pytest.raises(ValidationError, match="only valid for ec2"):
            _load(spot={"discount_percent": 65}, baseline={"resources": [resource]})


class TestCommitments:
    """Contradictory commitment fields would leave the discount or its scope ambiguous."""

    _RI = {"type": "reserved_instance", "region": "us-east-1", "instance_type": "m5.large"}
    _SP = {"type": "savings_plan", "hourly_commitment": "1.00"}

    @pytest.mark.parametrize(
        ("commitment", "message"),
        [
            (_RI | {"service": "rds", "tenancy": "Shared"}, "only valid for"),
            (
                _RI | {"discount_rate": 0.3, "effective_rate": 0.05},
                "mutually exclusive",
            ),
            (
                _SP | {"discount_rate": 0.3, "effective_rate": 0.05},
                "mutually exclusive",
            ),
            (_SP | {"region": "us-east-1"}, "region is only valid"),
            (_SP | {"instance_type_family": "m5"}, "family is only valid"),
            (
                _SP | {"offering_type": "EC2InstanceSavingsPlans", "region": "us-east-1"},
                "instance_type_family is required",
            ),
            (
                _SP | {"offering_type": "EC2InstanceSavingsPlans", "instance_type_family": "m5"},
                "region is required",
            ),
        ],
    )
    def test_contradictory_fields(self, commitment: dict[str, Any], message: str) -> None:
        with pytest.raises(ValidationError, match=message):
            _load(commitments=[commitment])


def test_unknown_traffic_pattern_type() -> None:
    flow = {
        "name": "flow",
        "from_selector": "tag:a=b",
        "to_selector": "tag:c=d",
        "gb_per_hour": 1,
        "pattern": {"type": "sinusoidal"},
    }
    with pytest.raises(ValidationError, match="Invalid traffic pattern type 'sinusoidal'"):
        _load(traffic={"inter_az": [flow]})
