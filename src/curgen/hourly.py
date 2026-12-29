"""Shared windowed hourly expansion for the ledger-driven renderers.

Both CUR 2.0 (:mod:`curgen.observers.cur2`) and FOCUS
(:mod:`curgen.observers.focus`) render the same interval ledger by splitting
every billable interval into hourly rows over ``[usage_start, usage_end)``,
with the first hour anchored at the first hour boundary at or after
``start_time`` (see :func:`curgen.expansion.hourly_expansion_anchor_expr`).
This module holds the format-neutral parts of that machinery so the two
renderers cannot drift apart:

1. :func:`anchored_intervals` tabulates resolved per-interval usage records and
   adds the anchor and the number of billed hours.
2. :func:`window_width` chooses how many hours of the timeline hold roughly a
   target number of rows (one row group by default) at the ledger's average
   density.
3. :func:`iter_hourly_windows` expands the timeline a window of hours at a
   time, returning rows sorted by the caller's sort key.
4. :func:`rechunk` re-cuts a stream of frames into equal-size chunks so the
   Parquet file layout depends on the row count alone.

Why splitting by window is exact: ``usage_start`` is the leading sort key, so
the timeline can be partitioned into consecutive hour ranges without
interleaving. Expanding and sorting each window separately, then concatenating
the windows in order, produces exactly the rows, in exactly the order, of
expanding and sorting everything at once -- without ever holding the whole
hourly result in memory. Each renderer supplies its own row columns and sort
key, so the same window boundaries serve CUR 2.0's columns and FOCUS's.

A window range ``[start, end)`` is a billing period: callers pass calendar
months, so windows never cross a month boundary and each period's rows can be
written to their own partitioned file.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, cast

import polars as pl

from curgen.expansion import hourly_expansion_anchor_expr
from curgen.parquet_writer import DEFAULT_ROW_GROUP_SIZE

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Mapping, Sequence

__all__ = [
    "anchored_intervals",
    "anchor_intervals",
    "iter_day_aligned_windows",
    "iter_hourly_windows",
    "rechunk",
    "window_width",
]

_HOUR = timedelta(hours=1)
_HOUR_MICROSECONDS = 3_600_000_000
_DAY = timedelta(days=1)


def anchored_intervals(usage: Sequence[Any], dtype: Mapping[str, Any]) -> pl.DataFrame:
    """Tabulate resolved intervals with their first billed hour.

    ``start_hour`` is the first hour boundary at or after ``start_time``. A
    mid-hour ``start_time`` (e.g. a resource going ``pending`` -> ``running``
    seconds after the hour tick) never bills the hour it lands in -- ground
    truth's hourly checkpoint takes a state snapshot at the boundary itself,
    before the transition, so that partial hour is dropped rather than
    prorated. Boundary-exact starts are unaffected. ``n_hours`` is the number
    of hourly rows the interval expands to; intervals that bill no hour at all
    (including one that starts and ends inside the same partial hour) are
    dropped here.

    Args:
        usage: Resolved interval usage records: dataclass instances exposing
            ``start_time`` and ``end_time`` (CUR 2.0's and FOCUS's
            ``_IntervalUsage`` both qualify).
        dtype: Polars schema for the records' fields, normally the renderer's
            ``_INTERVAL_USAGE_DTYPE``.

    Returns:
        One row per interval line item that bills at least one hour.
    """
    billable = [u for u in usage if u.start_time < u.end_time]
    # Column-wise from the attributes the schema names. ``dataclasses.asdict``
    # deep-copies every field of every record, which cost more than the whole
    # Polars expansion on a year-long ledger; the fields are flat scalars, so a
    # plain attribute read builds the identical frame. Named tuples (CUR 2.0's
    # records) are transposed in C with ``zip(*rows)`` instead: under the hourly
    # business cadence there are more than twice as many interval records, and
    # reading 35 attributes per record from Python dominated this step.
    columns: dict[str, Any]
    if billable and isinstance(billable[0], tuple) and hasattr(billable[0], "_fields"):
        by_name = dict(zip(billable[0]._fields, zip(*billable, strict=False), strict=False))
        columns = {name: by_name[name] for name in dtype}
    else:
        columns = {name: [getattr(u, name) for u in billable] for name in dtype}
    df = pl.DataFrame(columns, schema=dtype)
    return anchor_intervals(df)


def anchor_intervals(intervals: pl.DataFrame) -> pl.DataFrame:
    """Add ``start_hour`` and ``n_hours`` and drop intervals that bill no hour.

    The second half of :func:`anchored_intervals`, exposed for renderers that
    build the interval frame column-wise instead of from per-interval records.

    Args:
        intervals: One row per interval line item, carrying ``start_time`` and
            ``end_time`` on the dtype's timestamp columns.

    Returns:
        The frame with its first billed hour and hour count, less intervals
        that bill no hour.
    """
    return (
        intervals.with_columns(start_hour=hourly_expansion_anchor_expr())
        .filter(pl.col("start_hour") < pl.col("end_time"))
        .with_columns(
            # Hour starts h with start_hour <= h < end_time: ceil((end - start_hour) / 1h).
            n_hours=(
                (pl.col("end_time") - pl.col("start_hour")).dt.total_microseconds()
                + (_HOUR_MICROSECONDS - 1)
            )
            // _HOUR_MICROSECONDS
        )
    )


def window_width(intervals: pl.DataFrame, target_rows: int = DEFAULT_ROW_GROUP_SIZE) -> timedelta:
    """Width of an expansion window holding about ``target_rows`` rows at average density.

    Args:
        intervals: Anchored intervals from :func:`anchored_intervals`.
        target_rows: Approximate rows per window.

    Returns:
        A whole number of hours, at least one.
    """
    if intervals.height == 0:
        return _HOUR
    first = cast("datetime", intervals["start_hour"].min())
    last = cast("datetime", intervals["end_time"].max())
    total_rows = cast("int", intervals["n_hours"].sum())
    span_hours = -(-(last - first) // _HOUR)
    return timedelta(hours=max(1, (target_rows * span_hours) // total_rows))


def iter_day_aligned_windows(
    start: datetime, end: datetime, width: timedelta
) -> Iterator[tuple[datetime, datetime]]:
    """Step ``[start, end)`` in windows that never split a UTC day.

    A daily renderer turns each window into one row per UTC day, so a day that
    straddled two windows would emit two partial rows for the same day --
    breaking the one-row-per-day contract and the ``usage_start`` ordering that
    concatenating windows relies on. The first window therefore ends at the next
    UTC midnight (a run that starts mid-day bills a partial first day), and the
    rest are whole days, with the last clamped at ``end``. ``width`` only sets
    how many whole days fit in a window, so the same row-group sizing logic
    drives the hourly and daily paths.

    Args:
        start: First instant to window (UTC).
        end: Exclusive end of the range (UTC).
        width: Preferred window width from :func:`window_width`.

    Yields:
        Consecutive ``(window_start, window_end)`` pairs covering ``[start, end)``.
    """
    if start >= end:
        return
    first_midnight = start.replace(hour=0, minute=0, second=0, microsecond=0) + _DAY
    first_end = min(first_midnight, end)
    if first_end > start:
        yield start, first_end
        start = first_end
    days = max(1, int(width.total_seconds() // 86400))
    step = timedelta(days=days)
    while start < end:
        window_end = min(start + step, end)
        yield start, window_end
        start = window_end


def iter_hourly_windows(
    intervals: pl.DataFrame,
    start: datetime,
    end: datetime,
    width: timedelta,
    *,
    row_columns: Sequence[str],
    sort_key: Sequence[str],
) -> Iterator[pl.DataFrame]:
    """Expand anchored intervals into the hourly rows of ``[start, end)``, one window at a time.

    Each interval bills the hours ``[start_hour, end_time)`` (see
    :func:`anchored_intervals`). Rows are ordered by the caller's ``sort_key``
    first column (``usage_start`` in both renderers), so splitting the
    timeline into consecutive windows and sorting each one gives exactly the
    rows, in exactly the order, of expanding and sorting everything at once --
    without ever holding more than one window. ``[start, end)`` is a billing
    period: windows never cross its edges, so each period's rows can be
    written to their own file.

    Args:
        intervals: Anchored intervals from :func:`anchored_intervals`.
        start: First hour to emit (on the hour).
        end: Exclusive end of the hours to emit (on the hour).
        width: Window width, from :func:`window_width`.
        row_columns: Columns each output row carries, in output order.
        sort_key: Sort key within a window; its first column must be
            ``usage_start`` for the concatenation to be globally sorted.

    Yields:
        Hourly rows for consecutive windows, each sorted by ``sort_key``.
        Empty windows are skipped.
    """
    window_start = start
    while window_start < end:
        window_end = min(window_start + width, end)
        lo = pl.lit(window_start, dtype=pl.Datetime("us", "UTC"))
        hi = pl.lit(window_end, dtype=pl.Datetime("us", "UTC"))
        rows = (
            intervals.lazy()
            .filter((pl.col("start_hour") < hi) & (pl.col("end_time") > lo))
            .with_columns(
                usage_start=pl.datetime_ranges(
                    pl.max_horizontal("start_hour", lo),
                    pl.min_horizontal("end_time", hi),
                    interval="1h",
                    closed="left",
                )
            )
            .explode("usage_start", empty_as_null=False)
            .drop_nulls("usage_start")
            .with_columns(usage_end=pl.col("usage_start") + pl.duration(hours=1))
            .select(list(row_columns))
            # Two tiers of one meter in one hour tie on the key, so keep their order.
            .sort(list(sort_key), maintain_order=True)
            .collect()
        )
        if rows.height:
            yield rows
        window_start = window_end


def rechunk(frames: Iterable[pl.DataFrame], size: int) -> Iterator[pl.DataFrame]:
    """Re-cut a stream of frames into frames of exactly ``size`` rows (the last may be short).

    The Parquet writer flushes a row group once it holds ``row_group_size``
    rows, writing everything it has buffered. Feeding it equal pieces that
    divide the row-group size makes every row group exactly that size, so the
    file's layout depends on the total row count alone -- not on where the
    expansion windows happened to fall.

    Args:
        frames: Frames to re-cut, in order.
        size: Rows per output frame.

    Yields:
        Frames of ``size`` rows, then one shorter frame with whatever is left.
    """
    pending: pl.DataFrame | None = None
    for frame in frames:
        pending = frame if pending is None else pl.concat([pending, frame], rechunk=False)
        whole = (pending.height // size) * size
        for start in range(0, whole, size):
            yield pending.slice(start, size)
        pending = pending.slice(whole)
    if pending is not None and pending.height:
        yield pending
