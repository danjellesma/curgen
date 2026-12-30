"""Schedules and anomalies compile into scripted events at the documented hours.

Hours count from ``start_date``; day *N* takes the calendar weekday of that date.
``test_patterns_properties.py`` checks the same rules on generated schedules.
"""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from curgen import cli
from curgen.patterns import compile_anomalies, compile_patterns
from curgen.scenario import (
    AnomalyDefinition,
    PatternAction,
    ScenarioValidationError,
    SchedulePattern,
    load_scenario,
)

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
    ("schedule", "start", "duration_hours", "expected"),
    [
        # Every row of issue #103's table that used to load and do something else.
        (
            "mondays 09:00-17:00",
            MONDAY,
            15 * 24,
            [
                (9, "start_instances"),
                (17, "stop_instances"),
                ((7 * 24) + 9, "start_instances"),
                ((7 * 24) + 17, "stop_instances"),
                ((14 * 24) + 9, "start_instances"),
                ((14 * 24) + 17, "stop_instances"),
            ],
        ),
        (
            "daily 22:00-06:00",
            MONDAY,
            60,
            [
                (22, "start_instances"),
                (30, "stop_instances"),
                (46, "start_instances"),
                (54, "stop_instances"),
            ],
        ),
        # An overnight range closes on the next day whatever its weekday.
        (
            "weekdays 22:00-06:00",
            MONDAY,
            6 * 24,
            [
                (22, "start_instances"),
                (30, "stop_instances"),
                (46, "start_instances"),
                (54, "stop_instances"),
                (70, "start_instances"),
                (78, "stop_instances"),
                (94, "start_instances"),
                (102, "stop_instances"),
                (118, "start_instances"),
                (126, "stop_instances"),
            ],
        ),
        (
            "weekends 22:00-06:00",
            MONDAY,
            8 * 24,
            [
                ((5 * 24) + 22, "start_instances"),
                ((6 * 24) + 6, "stop_instances"),
                ((6 * 24) + 22, "start_instances"),
                ((7 * 24) + 6, "stop_instances"),
            ],
        ),
        # 24:00 ends at midnight at the end of that day.
        (
            "daily 23:00-24:00",
            MONDAY,
            48,
            [
                (23, "start_instances"),
                (24, "stop_instances"),
                (47, "start_instances"),
            ],
        ),
    ],
)
def test_ranges_with_day_names_overnight_windows_and_midnight_close(
    schedule: str, start: datetime, duration_hours: int, expected: list[tuple[int, str]]
) -> None:
    events = compile_patterns([_pattern(schedule)], start, duration_hours)
    assert [(e.hour, e.action) for e in events] == expected


def test_overnight_has_no_end_on_day_zero() -> None:
    """A window that would have started before the simulation does not close in it."""
    events = compile_patterns([_pattern("daily 22:00-06:00")], MONDAY, 48)
    assert [(e.hour, e.action) for e in events] == [
        (22, "start_instances"),
        (30, "stop_instances"),
        (46, "start_instances"),
    ]
    assert all(e.hour != 6 for e in events)


def test_overnight_end_past_duration_is_skipped_with_a_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING):
        events = compile_patterns([_pattern("daily 22:00-06:00")], MONDAY, 24)
    assert [(e.hour, e.action) for e in events] == [(22, "start_instances")]
    assert "on_end" in caplog.text
    assert "exceeds duration" in caplog.text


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


@pytest.mark.parametrize(
    ("schedule", "message"),
    [
        ("every_other_day 09:00", r"Unrecognized schedule"),
        ("daily 9:00", r"Unrecognized schedule"),
        ("daily", r"Unrecognized schedule"),
        ("", r"Unrecognized schedule"),
        ("daily 09:00-17:00 except fridays", r"Unrecognized schedule"),
        ("daily 09:00-17:00 trailing", r"Unrecognized schedule"),
        ("daily 25:00", r"hour 25 .* out of range"),
        ("daily 09:75", r"minutes 75 .* out of range"),
        ("daily 23:00-25:00", r"hour 25 .* out of range"),
        ("daily 24:00", r"24:00 is only allowed as the end of a range"),
        ("daily 24:00-06:00", r"24:00 is only allowed as the end of a range"),
        ("daily 24:01-06:00", r"24:00 is only allowed as the end of a range"),
        ("daily 23:00-24:01", r"only 24:00 is allowed"),
        ("daily 09:00-09:00", r"same time"),
        ("daily 22:30-22:30", r"same time"),
    ],
)
def test_invalid_schedule_is_rejected(schedule: str, message: str) -> None:
    """Bad schedules are rejected at load, naming the string and the accepted forms."""
    with pytest.raises(ValidationError, match=message) as exc_info:
        _pattern(schedule)
    if schedule:
        assert schedule in str(exc_info.value)
    assert "HH:MM" in str(exc_info.value)


def test_misspelled_action_is_rejected() -> None:
    with pytest.raises(ValidationError, match="Invalid action 'launch_instance'"):
        PatternAction(action="launch_instance")


@pytest.mark.parametrize(
    ("section", "label"),
    [
        (
            {
                "patterns": [
                    {
                        "name": "batch",
                        "schedule": "daily 08:00-10:00",
                        "actions_on_start": [{"action": "launch_instances"}],
                        "actions_on_end": [{"action": "create_volumes", "size_gb": 0}],
                    }
                ]
            },
            "Pattern 'batch' actions_on_end[0] (create_volumes): size_gb: ",
        ),
        (
            {
                "anomalies": [
                    {
                        "name": "spike",
                        "day": 0,
                        "hour": 3,
                        "description": "d",
                        "severity": "low",
                        "events": [
                            {"action": "launch_instances"},
                            {"action": "create_volumes", "size_gb": 0},
                        ],
                    }
                ]
            },
            "Anomaly 'spike' events[1] (create_volumes): size_gb: ",
        ),
    ],
)
def test_bad_action_value_is_a_scenario_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], section: dict[str, Any], label: str
) -> None:
    """The message names the action, and the CLI prints it without a traceback."""
    scenario = {
        "seed": 1,
        "company": "c",
        "simulation": {
            "start_date": "2024-01-01",
            "duration_hours": 48,
            "accounts": [{"id": "123456789012", "name": "a", "regions": ["us-east-1"]}],
        },
        **section,
    }
    path = tmp_path / "scenario.yaml"
    path.write_text(yaml.safe_dump(scenario))

    with pytest.raises(ScenarioValidationError) as exc_info:
        load_scenario(str(path))
    (error,) = exc_info.value.errors
    assert error.startswith(label)

    assert cli.main(["run", "--scenario", str(path), "--dry-run"]) == 1
    assert label in capsys.readouterr().err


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
