"""Tests for the pattern and anomaly compiler.

This module tests the compilation of high-level schedule patterns
and anomaly definitions into concrete ScriptedEvent instances.
"""

from __future__ import annotations

import logging
from datetime import datetime

import pytest
from pydantic import ValidationError

from curgen.patterns import compile_anomalies, compile_patterns
from curgen.scenario import (
    AnomalyDefinition,
    ExpectedDetection,
    PatternAction,
    SchedulePattern,
)

# ===========================================================================
# Fixtures
# ===========================================================================


@pytest.fixture
def monday_start() -> datetime:
    """A start date that falls on a Monday."""
    # 2024-01-01 is a Monday
    return datetime(2024, 1, 1, 0, 0, 0)


@pytest.fixture
def wednesday_start() -> datetime:
    """A start date that falls on a Wednesday."""
    # 2024-01-03 is a Wednesday
    return datetime(2024, 1, 3, 0, 0, 0)


@pytest.fixture
def launch_action() -> PatternAction:
    """A simple launch_instances pattern action."""
    return PatternAction(
        action="launch_instances",
        count=5,
        instance_type="m5.large",
    )


@pytest.fixture
def terminate_action() -> PatternAction:
    """A simple terminate_instances pattern action."""
    return PatternAction(
        action="terminate_instances",
        count=5,
        selector="instance_type=m5.large",
    )


# ===========================================================================
# compile_patterns: weekdays range schedule
# ===========================================================================


class TestWeekdaysRangeSchedule:
    """Tests for 'weekdays HH:MM-HH:MM' schedule patterns."""

    def test_weekdays_range_14_day_simulation(
        self, monday_start: datetime, launch_action: PatternAction, terminate_action: PatternAction
    ) -> None:
        """14-day sim starting Monday should produce 10 weekdays of events."""
        pattern = SchedulePattern(
            name="business-hours-scaling",
            schedule="weekdays 08:00-20:00",
            actions_on_start=[launch_action],
            actions_on_end=[terminate_action],
        )

        duration_hours = 14 * 24  # 336 hours
        events = compile_patterns([pattern], monday_start, duration_hours)

        # 14 days starting Monday: Mon-Fri (5) + Mon-Fri (5) = 10 weekdays
        start_events = [e for e in events if e.action == "launch_instances"]
        end_events = [e for e in events if e.action == "terminate_instances"]

        assert len(start_events) == 10
        assert len(end_events) == 10

    def test_weekdays_range_event_hours_correct(
        self, monday_start: datetime, launch_action: PatternAction, terminate_action: PatternAction
    ) -> None:
        """Start events should be at hour 8, end events at hour 20 of each weekday."""
        pattern = SchedulePattern(
            name="business-hours",
            schedule="weekdays 08:00-20:00",
            actions_on_start=[launch_action],
            actions_on_end=[terminate_action],
        )

        # 1 day simulation (Monday)
        events = compile_patterns([pattern], monday_start, 24)

        start_events = [e for e in events if e.action == "launch_instances"]
        end_events = [e for e in events if e.action == "terminate_instances"]

        assert len(start_events) == 1
        assert start_events[0].hour == 8

        assert len(end_events) == 1
        assert end_events[0].hour == 20

    def test_weekdays_skips_weekends(
        self, monday_start: datetime, launch_action: PatternAction
    ) -> None:
        """Weekday patterns should not produce events on Sat/Sun."""
        pattern = SchedulePattern(
            name="weekday-only",
            schedule="weekdays 09:00-17:00",
            actions_on_start=[launch_action],
        )

        # 7 days starting Monday
        events = compile_patterns([pattern], monday_start, 7 * 24)

        # Only Mon-Fri = 5 events
        assert len(events) == 5

        # Verify no events on day 5 (Saturday) or day 6 (Sunday)
        for event in events:
            day = event.hour // 24
            assert day < 5, f"Got event on day {day}, which is a weekend"

    def test_weekdays_range_sorted_output(
        self, monday_start: datetime, launch_action: PatternAction, terminate_action: PatternAction
    ) -> None:
        """Output events should be sorted by hour."""
        pattern = SchedulePattern(
            name="sorted-test",
            schedule="weekdays 08:00-20:00",
            actions_on_start=[launch_action],
            actions_on_end=[terminate_action],
        )

        events = compile_patterns([pattern], monday_start, 5 * 24)

        hours = [e.hour for e in events]
        assert hours == sorted(hours)


# ===========================================================================
# compile_patterns: daily one-shot schedule
# ===========================================================================


class TestDailyOneshotSchedule:
    """Tests for 'daily HH:MM' schedule patterns."""

    def test_daily_oneshot_7_day_simulation(
        self, monday_start: datetime, launch_action: PatternAction
    ) -> None:
        """Daily 22:00 in a 7-day simulation should produce 7 events."""
        pattern = SchedulePattern(
            name="nightly-batch",
            schedule="daily 22:00",
            actions_on_start=[launch_action],
        )

        events = compile_patterns([pattern], monday_start, 7 * 24)

        assert len(events) == 7

    def test_daily_oneshot_correct_hours(
        self, monday_start: datetime, launch_action: PatternAction
    ) -> None:
        """Each daily event should fire at the specified hour."""
        pattern = SchedulePattern(
            name="daily-at-22",
            schedule="daily 22:00",
            actions_on_start=[launch_action],
        )

        events = compile_patterns([pattern], monday_start, 3 * 24)

        assert len(events) == 3
        assert events[0].hour == 22
        assert events[1].hour == 46  # 24 + 22
        assert events[2].hour == 70  # 48 + 22

    def test_daily_oneshot_truncated_by_duration(
        self, monday_start: datetime, launch_action: PatternAction
    ) -> None:
        """Events beyond duration_hours should not be generated."""
        pattern = SchedulePattern(
            name="daily-late",
            schedule="daily 23:00",
            actions_on_start=[launch_action],
        )

        # 47 hours -> day 0 at hour 23 (included), day 1 at hour 47 (>= 47, excluded)
        events = compile_patterns([pattern], monday_start, 47)

        assert len(events) == 1
        assert events[0].hour == 23


# ===========================================================================
# compile_patterns: day-of-week schedule
# ===========================================================================


class TestDayOfWeekSchedule:
    """Tests for 'mondays HH:MM' style schedule patterns."""

    def test_mondays_14_day_simulation(
        self, monday_start: datetime, launch_action: PatternAction
    ) -> None:
        """'mondays 09:00' in a 14-day simulation should produce 2 events."""
        pattern = SchedulePattern(
            name="monday-deploy",
            schedule="mondays 09:00",
            actions_on_start=[launch_action],
        )

        events = compile_patterns([pattern], monday_start, 14 * 24)

        assert len(events) == 2
        assert events[0].hour == 9  # Day 0 (Monday) at 09:00
        assert events[1].hour == (7 * 24) + 9  # Day 7 (Monday) at 09:00

    def test_tuesdays_from_monday_start(
        self, monday_start: datetime, launch_action: PatternAction
    ) -> None:
        """'tuesdays 10:00' from a Monday start should fire on day 1."""
        pattern = SchedulePattern(
            name="tuesday-maintenance",
            schedule="tuesdays 10:00",
            actions_on_start=[launch_action],
        )

        events = compile_patterns([pattern], monday_start, 7 * 24)

        assert len(events) == 1
        assert events[0].hour == (1 * 24) + 10  # Day 1 (Tuesday) at 10:00

    def test_plural_and_singular_forms_both_work(
        self, monday_start: datetime, launch_action: PatternAction
    ) -> None:
        """Both 'monday' and 'mondays' should be accepted."""
        pattern_singular = SchedulePattern(
            name="monday-singular",
            schedule="monday 09:00",
            actions_on_start=[launch_action],
        )
        pattern_plural = SchedulePattern(
            name="mondays-plural",
            schedule="mondays 09:00",
            actions_on_start=[launch_action],
        )

        events_s = compile_patterns([pattern_singular], monday_start, 7 * 24)
        events_p = compile_patterns([pattern_plural], monday_start, 7 * 24)

        assert len(events_s) == len(events_p)
        for es, ep in zip(events_s, events_p, strict=True):
            assert es.hour == ep.hour

    def test_fridays_from_wednesday_start(
        self, wednesday_start: datetime, launch_action: PatternAction
    ) -> None:
        """'fridays 15:00' starting Wednesday: first Friday is day 2."""
        pattern = SchedulePattern(
            name="friday-deploy",
            schedule="fridays 15:00",
            actions_on_start=[launch_action],
        )

        events = compile_patterns([pattern], wednesday_start, 14 * 24)

        # Wed -> day 0, Thu -> day 1, Fri -> day 2, next Fri -> day 9
        assert len(events) == 2
        assert events[0].hour == (2 * 24) + 15
        assert events[1].hour == (9 * 24) + 15


# ===========================================================================
# compile_patterns: weekend schedule
# ===========================================================================


class TestWeekendSchedule:
    """Tests for 'weekends HH:MM' schedule patterns."""

    def test_weekends_from_monday_start(
        self, monday_start: datetime, launch_action: PatternAction
    ) -> None:
        """Weekends should only fire on Saturday (day 5) and Sunday (day 6)."""
        pattern = SchedulePattern(
            name="weekend-batch",
            schedule="weekends 10:00",
            actions_on_start=[launch_action],
        )

        events = compile_patterns([pattern], monday_start, 7 * 24)

        assert len(events) == 2
        # Day 5 = Saturday, Day 6 = Sunday
        assert events[0].hour == (5 * 24) + 10
        assert events[1].hour == (6 * 24) + 10


# ===========================================================================
# compile_patterns: edge cases
# ===========================================================================


class TestPatternEdgeCases:
    """Tests for edge cases in pattern compilation."""

    def test_empty_patterns_list(self, monday_start: datetime) -> None:
        """Empty patterns list should produce empty events list."""
        events = compile_patterns([], monday_start, 168)
        assert events == []

    def test_unrecognized_schedule_is_rejected(self) -> None:
        """A schedule no format matches is a load error, not a pattern that never fires."""
        with pytest.raises(ValidationError, match="Unrecognized schedule 'every_other_day 09:00'"):
            SchedulePattern(
                name="bad-schedule",
                schedule="every_other_day 09:00",
                actions_on_start=[PatternAction(action="launch_instances", count=1)],
            )

    @pytest.mark.parametrize("schedule", ["weekdays 08:00-20:00", "daily 10:00", "mondays 09:00"])
    def test_documented_schedule_formats_are_accepted(self, schedule: str) -> None:
        assert SchedulePattern(name="ok", schedule=schedule).schedule == schedule

    def test_invalid_pattern_action_is_rejected(self) -> None:
        """A misspelled action inside a pattern is a validation error, not a traceback."""
        with pytest.raises(ValidationError, match="Invalid action 'launch_instance'"):
            PatternAction(action="launch_instance", count=1)

    def test_pattern_with_no_actions(self, monday_start: datetime) -> None:
        """Pattern with no actions should produce no events."""
        pattern = SchedulePattern(
            name="empty-pattern",
            schedule="daily 10:00",
            actions_on_start=[],
            actions_on_end=[],
        )

        events = compile_patterns([pattern], monday_start, 48)
        assert events == []

    def test_multiple_patterns_merged(
        self, monday_start: datetime, launch_action: PatternAction
    ) -> None:
        """Multiple patterns should all be expanded and merged."""
        pattern1 = SchedulePattern(
            name="pattern-1",
            schedule="daily 08:00",
            actions_on_start=[launch_action],
        )
        pattern2 = SchedulePattern(
            name="pattern-2",
            schedule="daily 20:00",
            actions_on_start=[launch_action],
        )

        events = compile_patterns([pattern1, pattern2], monday_start, 48)

        # 2 patterns x 2 days each = 4 events
        assert len(events) == 4

        # Should be sorted
        hours = [e.hour for e in events]
        assert hours == sorted(hours)

    def test_action_extra_fields_passed_through(self, monday_start: datetime) -> None:
        """Extra fields on PatternAction should be passed to ScriptedEvent."""
        action = PatternAction(
            action="create_rds_instances",
            count=1,
            db_instance_class="db.r5.xlarge",
            engine="postgres",
        )
        pattern = SchedulePattern(
            name="rds-pattern",
            schedule="daily 10:00",
            actions_on_start=[action],
        )

        events = compile_patterns([pattern], monday_start, 24)

        assert len(events) == 1
        event = events[0]
        assert event.action == "create_rds_instances"
        assert event.hour == 10

    def test_end_events_beyond_duration_excluded(
        self, monday_start: datetime, launch_action: PatternAction, terminate_action: PatternAction
    ) -> None:
        """End events that fall beyond duration should not be generated."""
        pattern = SchedulePattern(
            name="late-end",
            schedule="weekdays 08:00-20:00",
            actions_on_start=[launch_action],
            actions_on_end=[terminate_action],
        )

        # 19 hours: start at 8 (included), end at 20 (>= 19, excluded)
        events = compile_patterns([pattern], monday_start, 19)

        start_events = [e for e in events if e.action == "launch_instances"]
        end_events = [e for e in events if e.action == "terminate_instances"]

        assert len(start_events) == 1
        assert len(end_events) == 0


# ===========================================================================
# compile_anomalies
# ===========================================================================


class TestCompileAnomalies:
    """Tests for anomaly compilation."""

    def test_anomaly_at_day_5_hour_14(self) -> None:
        """Anomaly at day 5 hour 14 should produce events at sim hour 134."""
        anomaly = AnomalyDefinition(
            name="runaway-instances",
            day=5,
            hour=14,
            description="Runaway auto-scaling launched excess instances",
            severity="high",
            events=[
                PatternAction(
                    action="launch_instances",
                    count=20,
                    instance_type="c5.2xlarge",
                ),
            ],
        )

        events = compile_anomalies([anomaly], duration_hours=200)

        assert len(events) == 1
        assert events[0].hour == 134  # (5 * 24) + 14
        assert events[0].action == "launch_instances"
        assert events[0].count == 20
        assert events[0].instance_type == "c5.2xlarge"

    def test_anomaly_beyond_duration_skipped(self, caplog: pytest.LogCaptureFixture) -> None:
        """Anomalies beyond simulation duration should be skipped with warning."""
        anomaly = AnomalyDefinition(
            name="late-anomaly",
            day=10,
            hour=0,
            description="This occurs after the simulation ends",
            severity="low",
            events=[
                PatternAction(action="launch_instances", count=1),
            ],
        )

        with caplog.at_level(logging.WARNING):
            events = compile_anomalies([anomaly], duration_hours=72)

        assert events == []
        assert "exceeds duration" in caplog.text
        assert "late-anomaly" in caplog.text

    def test_anomaly_multiple_events(self) -> None:
        """Anomaly with multiple events should produce multiple ScriptedEvents."""
        anomaly = AnomalyDefinition(
            name="multi-event-anomaly",
            day=1,
            hour=6,
            description="Multiple actions in one anomaly",
            severity="medium",
            events=[
                PatternAction(action="launch_instances", count=10, instance_type="m5.large"),
                PatternAction(
                    action="create_volumes",
                    count=10,
                    volume_type="gp3",
                    size_gb=100,
                ),
            ],
        )

        events = compile_anomalies([anomaly], duration_hours=72)

        assert len(events) == 2
        assert all(e.hour == 30 for e in events)  # (1 * 24) + 6
        assert events[0].action == "launch_instances"
        assert events[1].action == "create_volumes"

    def test_empty_anomalies_list(self) -> None:
        """Empty anomalies list should produce empty events list."""
        events = compile_anomalies([], duration_hours=72)
        assert events == []

    def test_anomaly_at_boundary(self) -> None:
        """Anomaly at exact duration boundary should be excluded."""
        anomaly = AnomalyDefinition(
            name="boundary-anomaly",
            day=3,
            hour=0,
            description="At exactly 72 hours",
            severity="low",
            events=[PatternAction(action="launch_instances", count=1)],
        )

        events = compile_anomalies([anomaly], duration_hours=72)
        assert events == []

    def test_anomaly_just_before_boundary(self) -> None:
        """Anomaly one hour before boundary should be included."""
        anomaly = AnomalyDefinition(
            name="near-boundary",
            day=2,
            hour=23,
            description="At hour 71",
            severity="low",
            events=[PatternAction(action="launch_instances", count=1)],
        )

        events = compile_anomalies([anomaly], duration_hours=72)
        assert len(events) == 1
        assert events[0].hour == 71

    def test_multiple_anomalies_sorted(self) -> None:
        """Multiple anomalies should produce sorted events."""
        anomaly1 = AnomalyDefinition(
            name="later",
            day=2,
            hour=10,
            description="Later anomaly",
            severity="low",
            events=[PatternAction(action="launch_instances", count=1)],
        )
        anomaly2 = AnomalyDefinition(
            name="earlier",
            day=0,
            hour=5,
            description="Earlier anomaly",
            severity="high",
            events=[PatternAction(action="launch_instances", count=1)],
        )

        events = compile_anomalies([anomaly1, anomaly2], duration_hours=72)

        assert len(events) == 2
        assert events[0].hour < events[1].hour

    def test_anomaly_with_expected_detection(self) -> None:
        """Anomaly with expected_detection should compile events normally."""
        anomaly = AnomalyDefinition(
            name="detectable-anomaly",
            day=1,
            hour=12,
            description="Should be detected",
            severity="high",
            events=[
                PatternAction(
                    action="launch_instances",
                    count=50,
                    instance_type="c5.4xlarge",
                ),
            ],
            expected_detection=ExpectedDetection(
                cost_delta_per_hour=34.0,
                explanation="50 c5.4xlarge instances were launched unexpectedly",
                affected_service="ec2",
                affected_team="platform",
            ),
        )

        events = compile_anomalies([anomaly], duration_hours=72)

        assert len(events) == 1
        assert events[0].hour == 36  # (1 * 24) + 12
        assert events[0].count == 50
