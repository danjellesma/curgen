"""Property-based tests for curgen.billing_interval (complements test_billing_interval.py).

tests/test_billing_interval.py checks specific example scenarios (steady
500h resource, the four seed priced-attribute mutations, redundant no-op changes, EC2
state transitions). This module generates many more sequences of changes via
Hypothesis and checks the invariants IntervalLedger is documented to
guarantee in its own docstrings:

- Closed intervals for one resource tile [first_timestamp, end) with no gaps
  and no overlaps -- total billed duration equals wall-clock elapsed time.
- A redundant record_change() with an unchanged billing key never closes or
  splits the active interval (record_change's own docstring: "If current_key
  == active_interval.key: no-op").
- BillingInterval.is_billable reflects the resource's billable state at the
  moment that interval's key was recorded (is_billable() is only ever called
  with resource= by IntervalLedger, never key-only -- see below).

A genuine bug turned up while writing these, not introduced here: is_billable()
accepts either a `resource` or a `key` tuple, documented as two ways to ask
the same question. For EBS (and, it turns out, S3) resources they disagreed --
the key-only branch's length/value dispatch had no case matching EBS's 7-tuple
key, so it fell through to the branch's final `return True`, while the
resource-based branch correctly required ebs_state in (AVAILABLE, IN_USE).
IntervalLedger.record_change always calls
is_billable(resource=resource, key=current_key) -- Python's keyword dispatch
means the `resource is not None` branch runs, so the ledger itself never
observed this divergence; but the key-only branch is public API and reachable
directly.

Fixed by rewriting the key-only dispatch to use `isinstance(key[1], <State
Enum>)` instead of length/value-membership matching (each service's
sub-state Enum is a distinct class, so isinstance is unambiguous even where
two services' Enums share string values -- e.g. EKSClusterState.ACTIVE and
ECSClusterState.ACTIVE are both "ACTIVE", which the old value-membership
check could not tell apart and silently misrouted EKS Cluster keys into the
ECS Cluster ($0) branch). EBS and S3 are structurally different: their keys
never carried ebs_state / s3_state at all (not itself a price-determining
attribute), so no dispatch rewrite can answer their billability from the key
alone. Rather than change the key shape -- which would newly split CUR
billing intervals on EBS attach/detach (ebs_state flips between AVAILABLE
and IN_USE with no other price-determining attribute changing) and was
verified to do so -- is_billable(key=...) now raises ValueError for an
EBS- or S3-shaped key, refusing to guess instead of silently disagreeing.
See test_is_billable_key_only_raises_for_ebs and
test_is_billable_key_only_agrees_with_resource_dispatch below.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st

from curgen.billing_interval import IntervalLedger, extract_billing_key, is_billable
from curgen.models import EBSResource, EBSState, EC2Resource, ResourceState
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


def _ebs(ebs_state: EBSState, size_gb: int) -> EBSResource:
    return EBSResource(
        id="vol-fixed",
        resource_type="ebs",
        account_id="111122223333",
        region="us-east-1",
        state=ResourceState.RUNNING,
        created_at=BASE_TIME,
        volume_type="gp3",
        size_gb=size_gb,
        ebs_state=ebs_state,
    )


@given(
    ebs_state=st.sampled_from(list(EBSState)),
    size_gb=st.integers(min_value=1, max_value=16384),
)
def test_is_billable_key_only_raises_for_ebs(ebs_state: EBSState, size_gb: int) -> None:
    """is_billable(key=...) cannot answer EBS billability -- the key never
    carries ebs_state -- so it must raise rather than silently guess, for
    every ebs_state (not just the non-billable ones the old xfail covered).

    is_billable(resource=...) remains the source of truth and is checked
    directly against the documented contract (ebs_state in (AVAILABLE,
    IN_USE)) to guard against a future regression masking itself as "it
    raises so it must be fine".
    """
    resource = _ebs(ebs_state, size_gb)
    expected = ebs_state in (EBSState.AVAILABLE, EBSState.IN_USE)
    assert is_billable(resource=resource) is expected

    key = extract_billing_key(resource)
    with pytest.raises(ValueError, match="EBS"):
        is_billable(key=key)


class TestEBSBillabilityBothCallForms:
    """Focused (non-Hypothesis) coverage for the DELETED/AVAILABLE/IN_USE
    cases named in the bug report, via both is_billable() call conventions.
    """

    def test_deleted_is_not_billable_via_resource(self) -> None:
        assert is_billable(resource=_ebs(EBSState.DELETED, 100)) is False

    def test_available_is_billable_via_resource(self) -> None:
        assert is_billable(resource=_ebs(EBSState.AVAILABLE, 100)) is True

    def test_in_use_is_billable_via_resource(self) -> None:
        assert is_billable(resource=_ebs(EBSState.IN_USE, 100)) is True

    def test_deleted_key_only_raises(self) -> None:
        key = extract_billing_key(_ebs(EBSState.DELETED, 100))
        with pytest.raises(ValueError, match="EBS"):
            is_billable(key=key)

    def test_available_key_only_raises(self) -> None:
        key = extract_billing_key(_ebs(EBSState.AVAILABLE, 100))
        with pytest.raises(ValueError, match="EBS"):
            is_billable(key=key)

    def test_in_use_key_only_raises(self) -> None:
        key = extract_billing_key(_ebs(EBSState.IN_USE, 100))
        with pytest.raises(ValueError, match="EBS"):
            is_billable(key=key)
