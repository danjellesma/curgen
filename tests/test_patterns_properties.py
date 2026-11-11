"""Property-based tests for curgen.patterns (schedule pattern compilation).

Complements tests/test_patterns.py's example-based coverage. Generates valid
schedule strings in the formats patterns.py documents supporting --
"weekdays/daily/weekends HH:MM-HH:MM" (range), "weekdays/daily/weekends
HH:MM" (one-shot), and "mondays/tuesdays/... HH:MM" (day-of-week) -- along
with start dates and durations, and checks invariants compile_patterns()
must hold for the director to consume its output safely: every compiled
event's hour is within [0, duration_hours), the returned list is sorted by
hour, and compiling the same patterns twice is bit-for-bit identical (a
prerequisite for CURGen's overall seed-determinism guarantee, since
compiled pattern events are merged into scripted_events before the director
ever sees them -- see docs/scenarios.md's Patterns section).

Two things generated inputs deliberately avoid, because they are
`_expand_*_schedule`'s documented arithmetic, not the property under test:

- Non-midnight ``start_date``: ``sim_hour = day*24 + start_h`` treats start_h
  as hour-of-day, which is only meaningful when the simulation itself starts
  at 00:00. A non-midnight start doesn't make the compiler wrong, it just
  makes "hour of day" arithmetic mean something else.
- Asserting actions_on_start and actions_on_end pair up 1:1: the range
  expander only emits an on_end event when
  ``end_sim_hour < duration_hours`` while on_start has no such extra guard,
  so a schedule whose window is truncated by the simulation's end
  legitimately produces more starts than ends.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from curgen.patterns import compile_anomalies, compile_patterns
from curgen.scenario import AnomalyDefinition, ExpectedDetection, PatternAction, SchedulePattern
from tests._hypothesis_profiles import load_ci_profile

load_ci_profile()

# A small, definitely-valid subset of ScriptedEvent.validate_action's
# accepted actions (see scenario.py) -- enough to vary the payload without
# needing every action's service-specific fields.
_VALID_ACTIONS = ["launch_instances", "terminate_instances", "stop_instances", "start_instances"]

_DAY_TYPES = ["daily", "weekdays", "weekends"]
_DOW_NAMES = [
    "mondays",
    "tuesdays",
    "wednesdays",
    "thursdays",
    "fridays",
    "saturdays",
    "sundays",
]

_midnight_dates = st.dates(
    min_value=datetime(2024, 1, 1).date(), max_value=datetime(2026, 12, 1).date()
).map(lambda d: datetime(d.year, d.month, d.day))


@st.composite
def _hh_mm(draw: st.DrawFn) -> tuple[int, int]:
    return draw(st.integers(min_value=0, max_value=23)), draw(
        st.integers(min_value=0, max_value=59)
    )


def _fmt(hh: int, mm: int) -> str:
    return f"{hh:02d}:{mm:02d}"


def _one_action(action: str) -> list[PatternAction]:
    return [PatternAction(action=action)]


# ---------------------------------------------------------------------------
# One-shot schedules: "daily HH:MM", "weekdays HH:MM", "weekends HH:MM"
# ---------------------------------------------------------------------------


@given(
    day_type=st.sampled_from(_DAY_TYPES),
    trigger=_hh_mm(),
    start_date=_midnight_dates,
    duration_hours=st.integers(min_value=1, max_value=24 * 14),
    action=st.sampled_from(_VALID_ACTIONS),
)
def test_oneshot_schedule_events_within_window_and_sorted(
    day_type: str,
    trigger: tuple[int, int],
    start_date: datetime,
    duration_hours: int,
    action: str,
) -> None:
    trigger_h, trigger_m = trigger
    pattern = SchedulePattern(
        name="oneshot",
        schedule=f"{day_type} {_fmt(trigger_h, trigger_m)}",
        actions_on_start=_one_action(action),
    )
    events = compile_patterns([pattern], start_date, duration_hours)

    for event in events:
        assert 0 <= event.hour < duration_hours
        assert event.hour % 24 == trigger_h

    hours = [e.hour for e in events]
    assert hours == sorted(hours)


@given(
    day_type=st.sampled_from(_DAY_TYPES),
    trigger=_hh_mm(),
    start_date=_midnight_dates,
    duration_hours=st.integers(min_value=1, max_value=24 * 14),
    action=st.sampled_from(_VALID_ACTIONS),
)
def test_oneshot_schedule_compilation_is_deterministic(
    day_type: str,
    trigger: tuple[int, int],
    start_date: datetime,
    duration_hours: int,
    action: str,
) -> None:
    pattern = SchedulePattern(
        name="oneshot",
        schedule=f"{day_type} {_fmt(*trigger)}",
        actions_on_start=_one_action(action),
    )
    first = compile_patterns([pattern], start_date, duration_hours)
    second = compile_patterns([pattern], start_date, duration_hours)

    assert [(e.hour, e.action) for e in first] == [(e.hour, e.action) for e in second]


# ---------------------------------------------------------------------------
# Range schedules: "daily HH:MM-HH:MM", "weekdays HH:MM-HH:MM", etc.
# ---------------------------------------------------------------------------


@st.composite
def _ordered_hh_pair(draw: st.DrawFn) -> tuple[int, int]:
    start_h = draw(st.integers(min_value=0, max_value=22))
    end_h = draw(st.integers(min_value=start_h + 1, max_value=23))
    return start_h, end_h


@given(
    day_type=st.sampled_from(_DAY_TYPES),
    hh_pair=_ordered_hh_pair(),
    start_date=_midnight_dates,
    duration_hours=st.integers(min_value=1, max_value=24 * 14),
    start_action=st.sampled_from(_VALID_ACTIONS),
    end_action=st.sampled_from(_VALID_ACTIONS),
)
def test_range_schedule_events_within_window(
    day_type: str,
    hh_pair: tuple[int, int],
    start_date: datetime,
    duration_hours: int,
    start_action: str,
    end_action: str,
) -> None:
    start_h, end_h = hh_pair
    pattern = SchedulePattern(
        name="range",
        schedule=f"{day_type} {_fmt(start_h, 0)}-{_fmt(end_h, 0)}",
        actions_on_start=_one_action(start_action),
        actions_on_end=_one_action(end_action),
    )
    events = compile_patterns([pattern], start_date, duration_hours)

    for event in events:
        assert 0 <= event.hour < duration_hours
        # Every emitted hour snaps to either the range's start or end hour of day.
        assert event.hour % 24 in (start_h, end_h)

    hours = [e.hour for e in events]
    assert hours == sorted(hours)


# ---------------------------------------------------------------------------
# Day-of-week schedules: "mondays HH:MM", etc.
# ---------------------------------------------------------------------------


@given(
    day_name=st.sampled_from(_DOW_NAMES),
    trigger=_hh_mm(),
    start_date=_midnight_dates,
    duration_hours=st.integers(min_value=1, max_value=24 * 21),
    action=st.sampled_from(_VALID_ACTIONS),
)
def test_dow_schedule_events_within_window_and_on_correct_weekday(
    day_name: str,
    trigger: tuple[int, int],
    start_date: datetime,
    duration_hours: int,
    action: str,
) -> None:
    trigger_h, trigger_m = trigger
    pattern = SchedulePattern(
        name="dow",
        schedule=f"{day_name} {_fmt(trigger_h, trigger_m)}",
        actions_on_start=_one_action(action),
    )
    events = compile_patterns([pattern], start_date, duration_hours)

    target_weekday = {
        "mondays": 0,
        "tuesdays": 1,
        "wednesdays": 2,
        "thursdays": 3,
        "fridays": 4,
        "saturdays": 5,
        "sundays": 6,
    }[day_name]

    for event in events:
        assert 0 <= event.hour < duration_hours
        assert event.hour % 24 == trigger_h
        day_index = event.hour // 24
        assert (start_date + timedelta(days=day_index)).weekday() == target_weekday


# ---------------------------------------------------------------------------
# Unrecognized schedule strings: rejected when the scenario loads.
# ---------------------------------------------------------------------------


@given(
    garbage=st.text(min_size=1, max_size=15).filter(
        lambda s: not any(s.strip().startswith(prefix) for prefix in (*_DAY_TYPES, *_DOW_NAMES))
    ),
)
def test_unrecognized_schedule_is_rejected(garbage: str) -> None:
    with pytest.raises(ValidationError, match="Unrecognized schedule"):
        SchedulePattern(
            name="garbage",
            schedule=garbage,
            actions_on_start=_one_action("launch_instances"),
        )


# ---------------------------------------------------------------------------
# Anomalies: compile_anomalies is a much simpler day/hour -> sim_hour mapping.
# ---------------------------------------------------------------------------


@given(
    day=st.integers(min_value=0, max_value=13),
    hour=st.integers(min_value=0, max_value=23),
    duration_hours=st.integers(min_value=1, max_value=24 * 14),
    action=st.sampled_from(_VALID_ACTIONS),
)
def test_compile_anomalies_events_within_window_or_skipped(
    day: int, hour: int, duration_hours: int, action: str
) -> None:
    anomaly = AnomalyDefinition(
        name="anomaly",
        day=day,
        hour=hour,
        description="d",
        severity="low",
        events=_one_action(action),
        expected_detection=ExpectedDetection(cost_delta_per_hour=1.0, explanation="e"),
    )
    events = compile_anomalies([anomaly], duration_hours)

    sim_hour = day * 24 + hour
    if sim_hour >= duration_hours:
        assert events == []
    else:
        assert all(e.hour == sim_hour for e in events)
