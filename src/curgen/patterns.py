"""Pattern and anomaly compiler for CURGen scenarios.

Expands high-level patterns and anomalies into concrete ScriptedEvent
instances that the director can execute. This module is called during
scenario loading to compile schedule patterns (e.g., "weekdays 08:00-20:00")
and anomaly definitions into the flat scripted_events list.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from curgen.scenario import (
    SCHEDULE_DOW_RE,
    SCHEDULE_ONESHOT_RE,
    SCHEDULE_RANGE_RE,
    AnomalyDefinition,
    PatternAction,
    SchedulePattern,
    ScriptedEvent,
)

logger = logging.getLogger(__name__)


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

        for action in anomaly.events:
            event = _action_to_event(action, sim_hour)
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
    schedule = pattern.schedule.strip()
    events: list[ScriptedEvent] = []

    # Parse schedule format
    # "weekdays HH:MM-HH:MM" or "daily HH:MM-HH:MM" (range)
    # "weekdays HH:MM" or "daily HH:MM" (one-shot)
    range_match = SCHEDULE_RANGE_RE.match(schedule)
    oneshot_match = SCHEDULE_ONESHOT_RE.match(schedule)
    # Also support day-of-week: "mondays HH:MM", "tuesdays HH:MM", etc.
    dow_match = SCHEDULE_DOW_RE.match(schedule)

    if range_match:
        day_type = range_match.group(1)
        start_h, start_m = int(range_match.group(2)), int(range_match.group(3))
        end_h, end_m = int(range_match.group(4)), int(range_match.group(5))
        events = _expand_range_schedule(
            pattern,
            start_date,
            duration_hours,
            day_type,
            start_h,
            start_m,
            end_h,
            end_m,
        )
    elif oneshot_match:
        day_type = oneshot_match.group(1)
        trigger_h = int(oneshot_match.group(2))
        events = _expand_oneshot_schedule(
            pattern,
            start_date,
            duration_hours,
            day_type,
            trigger_h,
        )
    elif dow_match:
        day_name = dow_match.group(1).rstrip("s")  # normalize "mondays" -> "monday"
        trigger_h = int(dow_match.group(2))
        events = _expand_dow_schedule(
            pattern,
            start_date,
            duration_hours,
            day_name,
            trigger_h,
        )
    else:
        # SchedulePattern.validate_schedule rejects this at load time.
        raise ValueError(f"Unrecognized schedule '{schedule}' in pattern '{pattern.name}'")

    return events


def _matches_day_type(day_type: str, weekday: int) -> bool:
    """Check if a weekday (0=Mon, 6=Sun) matches the day type.

    Args:
        day_type: One of "daily", "weekdays", or "weekends".
        weekday: Day of week as integer (0=Monday, 6=Sunday).

    Returns:
        True if the weekday matches the day type.
    """
    if day_type == "daily":  # noqa: SIM116 - three predicates, a mapping hurts readability
        return True
    elif day_type == "weekdays":
        return weekday < 5  # Mon-Fri
    elif day_type == "weekends":
        return weekday >= 5  # Sat-Sun
    return False


_DOW_MAP: dict[str, int] = {
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
}


def _expand_range_schedule(
    pattern: SchedulePattern,
    start_date: datetime,
    duration_hours: int,
    day_type: str,
    start_h: int,
    start_m: int,  # noqa: ARG001 - minutes documented; events snap to the hour
    end_h: int,
    end_m: int,  # noqa: ARG001 - minutes documented; events snap to the hour
) -> list[ScriptedEvent]:
    """Expand a time-range schedule (e.g., weekdays 08:00-20:00).

    Args:
        pattern: The schedule pattern being expanded.
        start_date: Simulation start datetime.
        duration_hours: Total simulation duration in hours.
        day_type: Day type filter ("daily", "weekdays", "weekends").
        start_h: Start hour of the range.
        start_m: Start minute of the range (used for documentation, events snap to hour).
        end_h: End hour of the range.
        end_m: End minute of the range (used for documentation, events snap to hour).

    Returns:
        List of ScriptedEvent instances for this range schedule.
    """
    events: list[ScriptedEvent] = []
    total_days = (duration_hours + 23) // 24

    for day in range(total_days):
        current_date = start_date + timedelta(days=day)
        if not _matches_day_type(day_type, current_date.weekday()):
            continue

        # Calculate sim hours for start and end
        start_sim_hour = (day * 24) + start_h
        end_sim_hour = (day * 24) + end_h

        if start_sim_hour >= duration_hours:
            logger.warning(
                "Pattern '%s' on_start at sim hour %d exceeds duration %d, skipping",
                pattern.name,
                start_sim_hour,
                duration_hours,
            )
            continue

        # Create on_start events
        for action in pattern.actions_on_start:
            events.append(_action_to_event(action, start_sim_hour))

        # Create on_end events (if within duration)
        if end_sim_hour < duration_hours:
            for action in pattern.actions_on_end:
                events.append(_action_to_event(action, end_sim_hour))
        elif pattern.actions_on_end:
            logger.warning(
                "Pattern '%s' on_end at sim hour %d exceeds duration %d, skipping",
                pattern.name,
                end_sim_hour,
                duration_hours,
            )

    return events


def _expand_oneshot_schedule(
    pattern: SchedulePattern,
    start_date: datetime,
    duration_hours: int,
    day_type: str,
    trigger_h: int,
) -> list[ScriptedEvent]:
    """Expand a one-shot schedule (e.g., daily 22:00).

    Args:
        pattern: The schedule pattern being expanded.
        start_date: Simulation start datetime.
        duration_hours: Total simulation duration in hours.
        day_type: Day type filter ("daily", "weekdays", "weekends").
        trigger_h: Hour of day to trigger.

    Returns:
        List of ScriptedEvent instances for this one-shot schedule.
    """
    events: list[ScriptedEvent] = []
    total_days = (duration_hours + 23) // 24

    for day in range(total_days):
        current_date = start_date + timedelta(days=day)
        if not _matches_day_type(day_type, current_date.weekday()):
            continue

        sim_hour = (day * 24) + trigger_h
        if sim_hour >= duration_hours:
            logger.warning(
                "Pattern '%s' one-shot at sim hour %d exceeds duration %d, skipping",
                pattern.name,
                sim_hour,
                duration_hours,
            )
            continue

        for action in pattern.actions_on_start:
            events.append(_action_to_event(action, sim_hour))

    return events


def _expand_dow_schedule(
    pattern: SchedulePattern,
    start_date: datetime,
    duration_hours: int,
    day_name: str,
    trigger_h: int,
) -> list[ScriptedEvent]:
    """Expand a day-of-week schedule (e.g., mondays 09:00).

    Args:
        pattern: The schedule pattern being expanded.
        start_date: Simulation start datetime.
        duration_hours: Total simulation duration in hours.
        day_name: Normalized day name (e.g., "monday").
        trigger_h: Hour of day to trigger.

    Returns:
        List of ScriptedEvent instances for this day-of-week schedule.
    """
    target_weekday = _DOW_MAP.get(day_name)
    if target_weekday is None:
        logger.warning("Unknown day: %s", day_name)
        return []

    events: list[ScriptedEvent] = []
    total_days = (duration_hours + 23) // 24

    for day in range(total_days):
        current_date = start_date + timedelta(days=day)
        if current_date.weekday() != target_weekday:
            continue

        sim_hour = (day * 24) + trigger_h
        if sim_hour >= duration_hours:
            logger.warning(
                "Pattern '%s' day-of-week trigger at sim hour %d exceeds duration %d, skipping",
                pattern.name,
                sim_hour,
                duration_hours,
            )
            continue

        for action in pattern.actions_on_start:
            events.append(_action_to_event(action, sim_hour))

    return events


def _action_to_event(action: PatternAction, hour: int) -> ScriptedEvent:
    """Convert a PatternAction to a ScriptedEvent at the given hour.

    Args:
        action: The pattern action to convert.
        hour: The simulation hour for this event.

    Returns:
        A ScriptedEvent instance.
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
    return ScriptedEvent.model_validate(fields)
