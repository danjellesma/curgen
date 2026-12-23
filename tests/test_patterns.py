"""Schedules and anomalies compile into scripted events at the documented hours.

Hours count from ``start_date``; day *N* takes the calendar weekday of that date.
``test_patterns_properties.py`` checks the same rules on generated schedules.
"""

from __future__ import annotations

import logging
from datetime import datetime

import pytest
from pydantic import ValidationError

from curgen.patterns import compile_anomalies, compile_patterns
from curgen.scenario import AnomalyDefinition, PatternAction, SchedulePattern

MONDAY = datetime(2024, 1, 1)
WEDNESDAY = datetime(2024, 1, 3)


def _pattern(schedule: str, *start: PatternAction) -> SchedulePattern:
    """A pattern that starts instances on open and stops them on close."""
    return SchedulePattern(
        name="p",
        schedule=schedule,
        actions_on_start=list(start) or [PatternAction(action="start_instances")],
        actions_on_end=[PatternAction(action="stop_instances")],
    )


def _anomaly(name: str, day: int, hour: int, *events: PatternAction) -> AnomalyDefinition:
    return AnomalyDefinition(
        name=name,
        day=day,
        hour=hour,
        description="d",
        severity="low",
        events=list(events) or [PatternAction(action="launch_instances")],
    )


@pytest.mark.parametrize(
    ("schedule", "start", "days", "opens", "closes"),
    [
        ("weekdays 08:00-20:00", MONDAY, 8, [0, 1, 2, 3, 4, 7], True),
        ("daily 08:00-20:00", MONDAY, 3, [0, 1, 2], True),
        ("weekends 08:00-20:00", MONDAY, 8, [5, 6], True),
        ("daily 08:00", MONDAY, 3, [0, 1, 2], False),
        ("weekdays 08:00", WEDNESDAY, 7, [0, 1, 2, 5, 6], False),
        ("weekends 08:00", WEDNESDAY, 7, [3, 4], False),
        ("mondays 08:00", MONDAY, 14, [0, 7], False),
        ("monday 08:00", MONDAY, 14, [0, 7], False),
        ("fridays 08:00", WEDNESDAY, 14, [2, 9], False),
        ("  daily 08:59-20:59 ", MONDAY, 1, [0], True),
    ],
)
def test_schedule_grammar(
    schedule: str, start: datetime, days: int, opens: list[int], closes: bool
) -> None:
    """Minutes snap to the hour, and only the range forms run ``actions_on_end``."""
    events = compile_patterns([_pattern(schedule)], start, days * 24)
    expected = [(day * 24 + 8, "start_instances") for day in opens]
    if closes:
        expected += [(day * 24 + 20, "stop_instances") for day in opens]
    assert [(e.hour, e.action) for e in events] == sorted(expected)


@pytest.mark.parametrize(
    ("duration", "hours"), [(8, []), (9, [8]), (20, [8]), (21, [8, 20]), (33, [8, 20, 32])]
)
def test_events_past_the_end_are_dropped_with_a_warning(
    caplog: pytest.LogCaptureFixture, duration: int, hours: list[int]
) -> None:
    with caplog.at_level(logging.WARNING):
        events = compile_patterns([_pattern("daily 08:00-20:00")], MONDAY, duration)
    assert [e.hour for e in events] == hours
    assert ("exceeds duration" in caplog.text) == (duration != 21)


def test_patterns_merge_in_hour_order() -> None:
    patterns = [_pattern("daily 20:00"), _pattern("daily 08:00")]
    assert [e.hour for e in compile_patterns(patterns, MONDAY, 48)] == [8, 20, 32, 44]
    assert compile_patterns([], MONDAY, 48) == []


@pytest.mark.parametrize("schedule", ["every_other_day 09:00", "daily 9:00", "daily", ""])
def test_unrecognized_schedule_is_rejected(schedule: str) -> None:
    """It would otherwise be a pattern that never fires."""
    with pytest.raises(ValidationError, match="Unrecognized schedule"):
        _pattern(schedule)


def test_misspelled_action_is_rejected() -> None:
    with pytest.raises(ValidationError, match="Invalid action 'launch_instance'"):
        PatternAction(action="launch_instance")


def test_every_action_field_reaches_the_event() -> None:
    """A field lost here would quietly run the action with its default instead."""
    fields = {
        "action": "launch_instances",
        "count": 3,
        "selector": "tag:a=b",
        "instance_type": "m5.large",
        "desired_size": 4,
        "tags": {"Team": "x"},
        "operating_system": "Windows",
        "tenancy": "Dedicated",
        "purchase_option": "on_demand",
        # Not declared on PatternAction; passed through as given.
        "account_id": "123456789012",
        "size_gb": 200,
    }
    spot = {"action": "launch_instances", "purchase_option": "spot"}
    actions = [PatternAction.model_validate(fields), PatternAction.model_validate(spot)]

    compiled = [
        compile_patterns([_pattern("daily 08:00", *actions)], MONDAY, 24),
        compile_anomalies([_anomaly("a", 0, 8, *actions)], 24),
    ]
    for first, second in compiled:
        dumped = first.model_dump()
        assert {name: dumped[name] for name in fields} == fields
        assert second.purchase_option == "spot"


def test_anomalies_fire_at_their_day_and_hour_in_order() -> None:
    later = _anomaly(
        "later",
        2,
        23,
        PatternAction(action="launch_instances", count=10),
        PatternAction(action="create_volumes", count=5),
    )
    events = compile_anomalies([later, _anomaly("earlier", 1, 6)], duration_hours=72)
    assert [(e.hour, e.action, e.count) for e in events] == [
        (30, "launch_instances", None),
        (71, "launch_instances", 10),
        (71, "create_volumes", 5),
    ]


def test_anomaly_past_the_end_is_skipped_with_a_warning(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        assert compile_anomalies([_anomaly("late", 3, 0)], duration_hours=72) == []
    assert "late" in caplog.text
    assert "exceeds duration" in caplog.text
