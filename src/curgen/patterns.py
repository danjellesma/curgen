"""Pattern and anomaly compiler for CURGen scenarios.

Expands high-level patterns and anomalies into concrete ScriptedEvent
instances that the director can execute. This module is called during
scenario loading to compile schedule patterns (e.g., "weekdays 08:00-20:00")
and anomaly definitions into the flat scripted_events list.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from pydantic import ValidationError

from curgen.scenario import (
    AnomalyDefinition,
    PatternAction,
    SchedulePattern,
    ScriptedEvent,
    parse_schedule,
    validation_messages,
)

logger = logging.getLogger(__name__)


class InvalidActionError(ValueError):
    """An action of a pattern or anomaly has a value its scripted event does not accept.

    Attributes:
        errors: One message per bad value, each naming the pattern or anomaly.
    """

    def __init__(self, errors: list[str]) -> None:
        self.errors = errors
        super().__init__("; ".join(errors))


def compile_patterns(
    patterns: list[SchedulePattern],
    start_date: datetime,
    duration_hours: int,
) -> list[ScriptedEvent]:
    """Compile schedule patterns into concrete scripted events.

    Args:
        patterns: List of schedule patterns to expand.
        start_date: Simulation start datetime.
        duration_hours: Total simulation duration in hours.

    Returns:
        List of ScriptedEvent instances sorted by hour.
    """
    events: list[ScriptedEvent] = []

    for pattern in patterns:
        pattern_events = _expand_schedule(pattern, start_date, duration_hours)
        events.extend(pattern_events)

    events.sort(key=lambda e: e.hour)
    return events


def compile_anomalies(
    anomalies: list[AnomalyDefinition],
    duration_hours: int,
) -> list[ScriptedEvent]:
    """Compile anomaly definitions into concrete scripted events.

    Args:
        anomalies: List of anomaly definitions.
        duration_hours: Total simulation duration in hours.

    Returns:
        List of ScriptedEvent instances sorted by hour.
    """
    events: list[ScriptedEvent] = []

    for index, anomaly in enumerate(anomalies):
        sim_hour = (anomaly.day * 24) + anomaly.hour
        if sim_hour >= duration_hours:
            logger.warning(
                "Anomaly '%s' at day %d hour %d (sim hour %d) exceeds duration %d, skipping",
                anomaly.name,
                anomaly.day,
                anomaly.hour,
                sim_hour,
                duration_hours,
            )
            continue

        for position, action in enumerate(anomaly.events):
            event = _action_to_event(
                action, sim_hour, f"Anomaly {anomaly.name!r} events[{position}]"
            )
            event._anomaly_index = index
            events.append(event)

    events.sort(key=lambda e: e.hour)
    return events


def _expand_schedule(
    pattern: SchedulePattern,
    start_date: datetime,
    duration_hours: int,
) -> list[ScriptedEvent]:
    """Expand a single schedule pattern into events."""
    spec = parse_schedule(pattern.schedule)
    events: list[ScriptedEvent] = []
    total_days = (duration_hours + 23) // 24

    for day in range(total_days):
        current_date = start_date + timedelta(days=day)
        if current_date.weekday() not in spec.weekdays:
            continue

        start_sim_hour = (day * 24) + spec.start_hour
        if start_sim_hour >= duration_hours:
            logger.warning(
                "Pattern '%s' on_start at sim hour %d exceeds duration %d, skipping",
                pattern.name,
                start_sim_hour,
                duration_hours,
            )
            continue

        for position, action in enumerate(pattern.actions_on_start):
            label = f"Pattern {pattern.name!r} actions_on_start[{position}]"
            events.append(_action_to_event(action, start_sim_hour, label))

        if spec.end_hour is None or spec.end_minute is None:
            continue

        end_day_offset = 1 if spec.is_overnight else 0
        end_sim_hour = ((day + end_day_offset) * 24) + spec.end_hour
        if end_sim_hour < duration_hours:
            for position, action in enumerate(pattern.actions_on_end):
                label = f"Pattern {pattern.name!r} actions_on_end[{position}]"
                events.append(_action_to_event(action, end_sim_hour, label))
        elif pattern.actions_on_end:
            logger.warning(
                "Pattern '%s' on_end at sim hour %d exceeds duration %d, skipping",
                pattern.name,
                end_sim_hour,
                duration_hours,
            )

    return events


def _action_to_event(action: PatternAction, hour: int, label: str) -> ScriptedEvent:
    """Convert a PatternAction to a ScriptedEvent at the given hour.

    Args:
        action: The pattern action to convert.
        hour: The simulation hour for this event.
        label: Where the action is in the scenario, for error messages.

    Returns:
        A ScriptedEvent instance.

    Raises:
        InvalidActionError: If the event rejects one of the action's values.
    """
    fields: dict[str, object] = {"hour": hour, "action": action.action}
    if action.count is not None:
        fields["count"] = action.count
    if action.selector is not None:
        fields["selector"] = action.selector
    if action.instance_type is not None:
        fields["instance_type"] = action.instance_type
    if action.desired_size is not None:
        fields["desired_size"] = action.desired_size
    if action.tags is not None:
        fields["tags"] = action.tags
    if action.operating_system is not None:
        fields["operating_system"] = action.operating_system
    if action.tenancy is not None:
        fields["tenancy"] = action.tenancy
    if action.purchase_option != "on_demand":
        fields["purchase_option"] = action.purchase_option
    # Pass through any extra fields
    if action.model_extra:
        fields.update(action.model_extra)
    try:
        return ScriptedEvent.model_validate(fields)
    except ValidationError as e:
        raise InvalidActionError(
            [f"{label} ({action.action}): {message}" for message in validation_messages(e)]
        ) from e
