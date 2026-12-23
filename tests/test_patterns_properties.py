"""Compiled schedules match a direct hour-by-hour reading of the grammar.

The expected hours are found by asking of every simulated hour whether the schedule names
it, rather than by stepping through days as the compiler does. ``start_date`` is always
midnight because hours count from it whatever its time of day.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from curgen.patterns import compile_patterns
from curgen.scenario import PatternAction, SchedulePattern
from tests._hypothesis_profiles import load_ci_profile

load_ci_profile()

_WEEKDAYS: dict[str, set[int]] = {
    "daily": {0, 1, 2, 3, 4, 5, 6},
    "weekdays": {0, 1, 2, 3, 4},
    "weekends": {5, 6},
    "mondays": {0},
    "tuesdays": {1},
    "wednesdays": {2},
    "thursdays": {3},
    "fridays": {4},
    "saturdays": {5},
    "sundays": {6},
}
_RANGE_FORMS = ("daily", "weekdays", "weekends")


@given(
    days=st.sampled_from(sorted(_WEEKDAYS)),
    opens=st.integers(0, 22),
    length=st.integers(1, 23),
    minute=st.integers(0, 59),
    ranged=st.booleans(),
    start=st.dates(date(2024, 1, 1), date(2026, 12, 1)),
    duration=st.integers(1, 24 * 21),
)
def test_schedule_fires_exactly_on_the_named_hours(
    days: str, opens: int, length: int, minute: int, ranged: bool, start: date, duration: int
) -> None:
    closes = min(opens + length, 23)
    ranged = ranged and days in _RANGE_FORMS
    schedule = f"{days} {opens:02d}:{minute:02d}"
    if ranged:
        schedule += f"-{closes:02d}:{minute:02d}"
    pattern = SchedulePattern(
        name="p",
        schedule=schedule,
        actions_on_start=[PatternAction(action="start_instances")],
        actions_on_end=[PatternAction(action="stop_instances")],
    )
    midnight = datetime(start.year, start.month, start.day)

    expected = []
    for hour in range(duration):
        moment = midnight + timedelta(hours=hour)
        if moment.weekday() not in _WEEKDAYS[days]:
            continue
        if moment.hour == opens:
            expected.append((hour, "start_instances"))
        elif ranged and moment.hour == closes:
            expected.append((hour, "stop_instances"))

    events = compile_patterns([pattern], midnight, duration)
    assert [(e.hour, e.action) for e in events] == expected


@given(
    garbage=st.text(min_size=1, max_size=15).filter(
        lambda s: not s.strip().startswith(tuple(name.rstrip("s") for name in _WEEKDAYS))
    )
)
def test_unrecognized_schedule_is_rejected(garbage: str) -> None:
    with pytest.raises(ValidationError, match="Unrecognized schedule"):
        SchedulePattern(name="garbage", schedule=garbage)
