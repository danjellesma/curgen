"""Tests for scenario-load-time validation:

- Unknown selector keys on any scenario model that carries a `selector`
  string are rejected at load time, with a did-you-mean suggestion, while
  tag selectors (`tag:<anything>`) always remain valid since tag keys/values
  are arbitrary user data.
- Hand-authored scripted events at or past `simulation.duration_hours` are
  rejected at load time, since the director's hour-tick loop never reaches
  that hour and the event would silently never fire.
"""

from datetime import datetime

import pytest
from pydantic import ValidationError

from curgen.scenario import (
    AccountConfig,
    AnomalyDefinition,
    PatternAction,
    ScenarioConfig,
    ScriptedEvent,
    SimulationConfig,
    StochasticEC2LifecycleConfig,
)


def _simulation(duration_hours: int = 24) -> SimulationConfig:
    return SimulationConfig(
        start_date=datetime(2024, 1, 1, 0, 0, 0),
        duration_hours=duration_hours,
        accounts=[AccountConfig(id="123456789012", name="Test", regions=["us-east-1"])],
    )


class TestScriptedEventSelectorValidation:
    """ScriptedEvent.selector must use recognized selector keys."""

    def test_unknown_selector_key_rejected_with_did_you_mean(self) -> None:
        with pytest.raises(ValidationError) as excinfo:
            ScriptedEvent(hour=0, action="terminate_instances", selector="instance_typ=t3.micro")
        message = str(excinfo.value)
        assert "Unknown selector key" in message
        assert "instance_typ" in message
        assert "instance_type" in message  # the suggestion

    def test_unknown_tag_style_key_rejected(self) -> None:
        """`tagg:Team=x` (typo'd prefix) is a genuinely unknown key, not a
        tag selector -- it must not be treated as a free-form tag key."""
        with pytest.raises(ValidationError, match="Unknown selector key"):
            ScriptedEvent(hour=0, action="terminate_instances", selector="tagg:Team=x")

    def test_arbitrary_tag_key_accepted(self) -> None:
        """tag:<anything> is always valid -- tag keys are arbitrary user
        data, not part of the selector key vocabulary."""
        event = ScriptedEvent(hour=0, action="terminate_instances", selector="tag:team=data")
        assert event.selector == "tag:team=data"

    def test_valid_non_tag_key_accepted(self) -> None:
        event = ScriptedEvent(
            hour=0, action="terminate_instances", selector="instance_type=t3.micro"
        )
        assert event.selector == "instance_type=t3.micro"

    def test_compound_selector_with_one_unknown_key_rejected(self) -> None:
        """The exact bug found in scenarios/archetypes/saas_startup.yaml:
        `service=` is not a selector key (the correct key is
        `resource_type=`), so this must be rejected even though the other
        half of the compound selector is valid."""
        with pytest.raises(ValidationError, match="Unknown selector key"):
            ScriptedEvent(
                hour=0,
                action="update_table_capacity",
                selector="service=dynamodb,tag:team=data",
            )

    def test_valid_compound_selector_accepted(self) -> None:
        event = ScriptedEvent(
            hour=0,
            action="update_table_capacity",
            selector="resource_type=dynamodb,tag:team=data",
        )
        assert event.selector == "resource_type=dynamodb,tag:team=data"

    def test_none_selector_accepted(self) -> None:
        event = ScriptedEvent(hour=0, action="terminate_instances")
        assert event.selector is None

    def test_all_selector_accepted(self) -> None:
        event = ScriptedEvent(hour=0, action="terminate_instances", selector="all")
        assert event.selector == "all"


class TestOtherSelectorBearingModelsValidated:
    """Every scenario model carrying a `selector` field gets the same check,
    not just ScriptedEvent."""

    def test_pattern_action_selector_validated(self) -> None:
        with pytest.raises(ValidationError, match="Unknown selector key"):
            PatternAction(action="terminate_instances", selector="bogus_key=x")

    def test_pattern_action_tag_selector_accepted(self) -> None:
        action = PatternAction(action="terminate_instances", selector="tag:foo=bar")
        assert action.selector == "tag:foo=bar"

    def test_stochastic_ec2_lifecycle_selector_validated(self) -> None:
        with pytest.raises(ValidationError, match="Unknown selector key"):
            StochasticEC2LifecycleConfig(rate_per_day=(1, 2), selector="bogus_key=x")

    def test_stochastic_ec2_lifecycle_valid_selector_accepted(self) -> None:
        config = StochasticEC2LifecycleConfig(
            rate_per_day=(1, 2), selector="instance_type=t3.micro"
        )
        assert config.selector == "instance_type=t3.micro"


class TestScriptedEventPastDurationRejected:
    """ScenarioConfig rejects hand-authored scripted events at or past the
    simulation's duration_hours."""

    def test_event_past_duration_rejected(self) -> None:
        with pytest.raises(ValidationError) as excinfo:
            ScenarioConfig(
                company="Test Corp",
                seed=42,
                simulation=_simulation(duration_hours=24),
                scripted_events=[
                    ScriptedEvent(hour=9999, action="terminate_instances", selector="all"),
                ],
            )
        message = str(excinfo.value)
        assert "9999" in message
        assert "terminate_instances" in message

    def test_event_exactly_at_duration_rejected(self) -> None:
        """hour == duration_hours also never fires (hours run 0..duration-1)."""
        with pytest.raises(ValidationError):
            ScenarioConfig(
                company="Test Corp",
                seed=42,
                simulation=_simulation(duration_hours=24),
                scripted_events=[
                    ScriptedEvent(hour=24, action="terminate_instances", selector="all"),
                ],
            )

    def test_event_at_duration_minus_one_accepted(self) -> None:
        """The last valid hour in a 24h scenario is 23."""
        config = ScenarioConfig(
            company="Test Corp",
            seed=42,
            simulation=_simulation(duration_hours=24),
            scripted_events=[
                ScriptedEvent(hour=23, action="terminate_instances", selector="all"),
            ],
        )
        assert config.scripted_events[0].hour == 23

    def test_no_scripted_events_ok(self) -> None:
        config = ScenarioConfig(
            company="Test Corp",
            seed=42,
            simulation=_simulation(duration_hours=24),
        )
        assert config.scripted_events == []


def _anomaly(day: int, hour: int) -> AnomalyDefinition:
    return AnomalyDefinition(
        name="late-anomaly",
        day=day,
        hour=hour,
        description="d",
        severity="low",
        events=[PatternAction(action="launch_instances", count=1)],
    )


class TestAnomalyPastDurationRejected:
    """An anomaly past the end would never fire but would still be listed in
    ground_truth/anomalies.json, so it is a load error."""

    def test_anomaly_past_duration_rejected(self) -> None:
        with pytest.raises(ValidationError) as excinfo:
            ScenarioConfig(
                company="Test Corp",
                seed=42,
                simulation=_simulation(duration_hours=72),
                anomalies=[_anomaly(day=10, hour=0)],
            )
        message = str(excinfo.value)
        assert "late-anomaly" in message
        assert "anomalies.json" in message

    def test_anomaly_exactly_at_duration_rejected(self) -> None:
        with pytest.raises(ValidationError):
            ScenarioConfig(
                company="Test Corp",
                seed=42,
                simulation=_simulation(duration_hours=24),
                anomalies=[_anomaly(day=1, hour=0)],
            )

    def test_anomaly_in_last_hour_accepted(self) -> None:
        config = ScenarioConfig(
            company="Test Corp",
            seed=42,
            simulation=_simulation(duration_hours=24),
            anomalies=[_anomaly(day=0, hour=23)],
        )
        assert config.anomalies[0].hour == 23
