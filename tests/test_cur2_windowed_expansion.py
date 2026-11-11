"""Windowed hourly expansion gives exactly the one-pass result.

``CUR2Observer.finalize`` expands billing intervals to hourly rows one window
of hours at a time, so a run never holds every hourly row at once. Windows
partition the timeline on ``usage_start``, the leading sort key, so the
concatenated windows must equal a single expand-and-sort of everything: same
rows, same order. These tests force many tiny windows against a reference
one-pass expansion.
"""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta

import polars as pl

from curgen.expansion import hourly_expansion_anchor_expr
from curgen.observers.cur2 import (
    _INTERVAL_USAGE_DTYPE,
    _anchored_intervals,
    _IntervalUsage,
    _iter_hourly_windows,
    _rechunk,
    _window_width,
)

T0 = datetime(2024, 1, 31, 0, 0, tzinfo=UTC)


def _usage(
    rid: str, start: datetime, end: datetime, usage_type: str = "BoxUsage"
) -> _IntervalUsage:
    return _IntervalUsage(
        resource_id=rid,
        account_id="123456789012",
        region="us-east-1",
        start_time=start,
        end_time=end,
        product_code="AmazonEC2",
        usage_type=usage_type,
        operation="RunInstances",
        quantity=1.0,
        rate=0.1,
        pricing_unit="Hrs",
        hourly_cost=0.1,
        instance_type="t3.micro",
        volume_type="",
        memory_size="",
        billing_mode="",
        lb_type="",
        interval_idx=0,
    )


def _one_pass(usage: list[_IntervalUsage]) -> pl.DataFrame:
    """The original single-pass expansion: everything at once, then one global sort."""
    df = pl.DataFrame(
        [u.__dict__ for u in usage if u.start_time < u.end_time], schema=_INTERVAL_USAGE_DTYPE
    )
    return (
        df.with_columns(start_hour=hourly_expansion_anchor_expr())
        .with_columns(
            usage_start=pl.datetime_ranges("start_hour", "end_time", interval="1h", closed="left")
        )
        .explode("usage_start", empty_as_null=False)
        .drop_nulls("usage_start")
        .drop("start_hour")
        .with_columns(usage_end=pl.col("usage_start") + pl.duration(hours=1))
        .sort(["usage_start", "resource_id", "usage_type", "product_code"])
    )


def _windows(
    usage: list[_IntervalUsage], target_rows: int = 262_144, end: datetime | None = None
) -> list[pl.DataFrame]:
    """All windows over the run; ``end`` defaults to well past every interval."""
    intervals = _anchored_intervals(usage)
    stop = end if end is not None else T0 + timedelta(days=10)
    return list(_iter_hourly_windows(intervals, T0, stop, _window_width(intervals, target_rows)))


def _random_usage(seed: int, n: int) -> list[_IntervalUsage]:
    rng = random.Random(seed)
    out = []
    for i in range(n):
        # Mid-hour and boundary-exact starts and ends, zero-length and
        # same-partial-hour intervals included.
        start = T0 + timedelta(minutes=rng.choice([0, 0, 17, 59]) + 60 * rng.randrange(0, 72))
        end = start + timedelta(minutes=rng.choice([0, 13, 60, 61, 60 * rng.randrange(1, 48)]))
        for usage_type in rng.sample(["BoxUsage", "EBS:VolumeUsage", "DataTransfer"], 2):
            out.append(_usage(f"r-{i:03d}", start, end, usage_type))
    return out


class TestWindowedExpansion:
    def test_many_small_windows_equal_one_pass(self) -> None:
        for seed in range(5):
            usage = _random_usage(seed, 60)
            expected = _one_pass(usage)
            for target_rows in (1, 7, 50, 10_000):
                windows = _windows(usage, target_rows)
                if not windows:
                    assert expected.height == 0, (seed, target_rows)
                    continue
                actual = pl.concat(windows)
                assert actual.equals(expected.select(actual.columns)), (seed, target_rows)
                if target_rows == 1:
                    assert len(windows) > 1, "target_rows=1 should force many windows"

    def test_partial_hour_interval_bills_nothing(self) -> None:
        start = T0 + timedelta(minutes=10)
        assert _windows([_usage("r", start, start + timedelta(minutes=30))]) == []

    def test_no_usage_yields_nothing(self) -> None:
        assert _windows([]) == []

    def test_period_end_cuts_rows(self) -> None:
        """Rows at or after the period end belong to the next period's file."""
        usage = [_usage("r", T0, T0 + timedelta(hours=30))]
        cut = T0 + timedelta(hours=24)
        rows = pl.concat(_windows(usage, target_rows=5, end=cut))
        assert rows.height == 24
        assert rows["usage_start"].max() == cut - timedelta(hours=1)


class TestRechunk:
    def test_equal_pieces_across_frame_boundaries(self) -> None:
        frames = [pl.DataFrame({"x": list(range(a, b))}) for a, b in ((0, 3), (3, 4), (4, 11))]
        pieces = list(_rechunk(frames, 4))
        assert [p.height for p in pieces] == [4, 4, 3]
        assert pl.concat(pieces)["x"].to_list() == list(range(11))

    def test_exact_multiple_has_no_short_tail(self) -> None:
        pieces = list(_rechunk([pl.DataFrame({"x": list(range(8))})], 4))
        assert [p.height for p in pieces] == [4, 4]

    def test_empty_stream(self) -> None:
        assert list(_rechunk([], 4)) == []
