"""Properties ``IntervalLedger`` keeps for any sequence of changes.

Hypothesis generates the change sequences; ``test_billing_interval.py`` holds
the worked examples. Closed intervals for one resource tile
``[first change, end)`` with no gap and no overlap, a change that leaves the
billing key alone never splits an interval, and each interval's billable flag
is the one its opening state had.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st

from curgen.billing_interval import IntervalLedger
from curgen.models import EC2Resource, ResourceState
from tests._hypothesis_profiles import load_ci_profile

load_ci_profile()

BASE_TIME = datetime(2026, 1, 1, 0, 0, 0)
EC2_INSTANCE_TYPES = ["t3.micro", "t3.small", "m5.large", "c5.large"]


def _ec2(instance_type: str, state: ResourceState) -> EC2Resource:
    return EC2Resource(
        id="i-fixed",
        resource_type="ec2",
        account_id="111122223333",
        region="us-east-1",
        state=state,
        created_at=BASE_TIME,
        instance_type=instance_type,
        launch_time=BASE_TIME,
    )


@st.composite
def _sorted_hour_offsets(
    draw: st.DrawFn, min_size: int, max_size: int, max_hour: int = 2000
) -> list[int]:
    offsets = draw(
        st.lists(
            st.integers(min_value=0, max_value=max_hour),
            min_size=min_size,
            max_size=max_size,
            unique=True,
        )
    )
    return sorted(offsets)


@given(
    offsets=_sorted_hour_offsets(min_size=2, max_size=6),
    instance_types=st.lists(st.sampled_from(EC2_INSTANCE_TYPES), min_size=6, max_size=6),
)
def test_intervals_are_contiguous_and_sum_to_total_duration(
    offsets: list[int], instance_types: list[str]
) -> None:
    """Closed intervals for one resource tile [first_timestamp, end) exactly.

    No gaps (every interval's end_time is the next interval's start_time) and
    no overlaps, and the sum of duration_hours equals the wall-clock hours
    between the first recorded timestamp and the final close_all() end time
    -- regardless of how many of the recorded changes were actually key
    changes (redundant ones are no-ops and simply produce fewer intervals).
    """
    ledger = IntervalLedger()
    timestamps = [BASE_TIME + timedelta(hours=h) for h in offsets]

    for t, itype in zip(timestamps, instance_types, strict=False):
        ledger.record_change(_ec2(itype, ResourceState.RUNNING), t)

    end = timestamps[-1] + timedelta(hours=1)
    ledger.close_all(end)

    intervals = sorted(ledger.get_intervals("i-fixed"), key=lambda iv: iv.start_time)
    assert intervals, "expected at least one interval"

    assert intervals[0].start_time == timestamps[0]
    assert intervals[-1].end_time == end

    for prev, nxt in zip(intervals, intervals[1:], strict=False):
        assert prev.end_time == nxt.start_time, "gap or overlap between adjacent intervals"

    total_hours = sum(iv.duration_hours for iv in intervals)
    expected_hours = (end - timestamps[0]).total_seconds() / 3600.0
    assert total_hours == pytest.approx(expected_hours)


@given(
    repeat_offsets=_sorted_hour_offsets(min_size=0, max_size=10, max_hour=1000),
)
def test_redundant_record_change_never_closes_or_splits_interval(
    repeat_offsets: list[int],
) -> None:
    """record_change() with an unchanged billing key is always a no-op."""
    ledger = IntervalLedger()
    ledger.record_change(_ec2("m5.large", ResourceState.RUNNING), BASE_TIME)

    for h in repeat_offsets:
        closed = ledger.record_change(
            _ec2("m5.large", ResourceState.RUNNING), BASE_TIME + timedelta(hours=h)
        )
        assert closed is None

    assert ledger.closed_intervals == []
    assert set(ledger.active_intervals.keys()) == {"i-fixed"}
    # The active interval's start never moved off the first registration.
    assert ledger.active_intervals["i-fixed"].start_time == BASE_TIME


@given(
    offsets=_sorted_hour_offsets(min_size=1, max_size=5, max_hour=500),
    states=st.lists(
        st.sampled_from([ResourceState.RUNNING, ResourceState.STOPPED]),
        min_size=5,
        max_size=5,
    ),
)
def test_closed_interval_is_billable_matches_state_at_interval_start(
    offsets: list[int], states: list[ResourceState]
) -> None:
    """A closed interval's is_billable flag reflects the EC2 state that opened it.

    EC2 is billable exactly when RUNNING (billing_interval.is_billable's own
    documented contract), and the interval key's first element is always
    resource.state, so the two must agree for every interval the ledger
    produces.
    """
    ledger = IntervalLedger()
    ledger.record_change(_ec2("m5.large", ResourceState.RUNNING), BASE_TIME)

    for h, state in zip(offsets, states, strict=False):
        ledger.record_change(_ec2("m5.large", state), BASE_TIME + timedelta(hours=h))

    ledger.close_interval("i-fixed", BASE_TIME + timedelta(hours=1000))

    intervals = ledger.get_intervals("i-fixed")
    assert intervals, "expected at least one closed interval"
    for interval in intervals:
        expected_billable = interval.key[0] == ResourceState.RUNNING
        assert interval.is_billable == expected_billable
