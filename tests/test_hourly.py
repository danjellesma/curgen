"""Shared hourly expansion (``curgen.hourly``) and billing periods (``curgen.billing_periods``).

These helpers were extracted from the CUR 2.0 renderer (Phase 2 wave 2A) so the
FOCUS renderer can stream with the same semantics. The tests pin three things:
windows concatenate to exactly the one-pass expand-and-sort result, the
caller-supplied row columns and sort key are honoured (not CUR 2.0's fixed
ones), and the moved billing-period helpers behave exactly as the CUR 2.0
re-exports did.
"""

from __future__ import annotations

import random
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta

import polars as pl
import pytest

from curgen.billing_periods import (
    ISO_FORMAT,
    billing_period_partition,
    calendar_billing_periods,
    invoice_id_for,
)
from curgen.expansion import hourly_expansion_anchor_expr
from curgen.hourly import anchored_intervals, iter_hourly_windows, rechunk, window_width
from curgen.observers import cur2

T0 = datetime(2024, 1, 31, 0, 0, tzinfo=UTC)
JAN = datetime(2024, 1, 1, tzinfo=UTC)
FEB = datetime(2024, 2, 1, tzinfo=UTC)
MAR = datetime(2024, 3, 1, tzinfo=UTC)
DEC = datetime(2023, 12, 1, tzinfo=UTC)

#: A deliberately FOCUS-shaped schema: vendor-neutral columns, no CUR
#: ``usage_type``/``operation``, plus a payload column no renderer selects.
_DTYPE: dict[str, pl.DataType] = {
    "resource_id": pl.String,
    "service_name": pl.String,
    "sku_id": pl.String,
    "region": pl.String,
    "start_time": pl.Datetime("us", "UTC"),
    "end_time": pl.Datetime("us", "UTC"),
    "quantity": pl.Float64,
}

_ROW_COLUMNS = [
    "resource_id",
    "service_name",
    "sku_id",
    "quantity",
    "usage_start",
    "usage_end",
]
_SORT_KEY = ["usage_start", "sku_id", "service_name", "resource_id"]


@dataclass(frozen=True)
class _IsoInterval:
    """Minimal stand-in for either renderer's ``_IntervalUsage`` dataclass."""

    resource_id: str
    service_name: str
    sku_id: str
    region: str
    start_time: datetime
    end_time: datetime
    quantity: float


def _usage(
    resource_id: str,
    start: datetime,
    end: datetime,
    *,
    sku_id: str = "sku-a",
    service_name: str = "Compute",
) -> _IsoInterval:
    return _IsoInterval(
        resource_id=resource_id,
        service_name=service_name,
        sku_id=sku_id,
        region="us-east-1",
        start_time=start,
        end_time=end,
        quantity=1.0,
    )


def _one_pass(
    usage: list[_IsoInterval],
    *,
    row_columns: list[str] = _ROW_COLUMNS,
    sort_key: list[str] = _SORT_KEY,
) -> pl.DataFrame:
    """Reference expansion: everything at once, then one global sort."""
    billable = [u for u in usage if u.start_time < u.end_time]
    df = pl.DataFrame([asdict(u) for u in billable], schema=_DTYPE)
    return (
        df.with_columns(start_hour=hourly_expansion_anchor_expr())
        .with_columns(
            usage_start=pl.datetime_ranges("start_hour", "end_time", interval="1h", closed="left")
        )
        .explode("usage_start", empty_as_null=False)
        .drop_nulls("usage_start")
        .with_columns(usage_end=pl.col("usage_start") + pl.duration(hours=1))
        .select(row_columns)
        .sort(sort_key)
    )


def _windows(
    usage: list[_IsoInterval],
    target_rows: int = 262_144,
    *,
    start: datetime = T0,
    end: datetime | None = None,
    row_columns: list[str] = _ROW_COLUMNS,
    sort_key: list[str] = _SORT_KEY,
) -> list[pl.DataFrame]:
    """All windows over ``[start, end)``; ``end`` defaults to well past every interval."""
    intervals = anchored_intervals(usage, _DTYPE)
    stop = end if end is not None else T0 + timedelta(days=10)
    return list(
        iter_hourly_windows(
            intervals,
            start,
            stop,
            window_width(intervals, target_rows),
            row_columns=row_columns,
            sort_key=sort_key,
        )
    )


def _random_usage(seed: int, n: int) -> list[_IsoInterval]:
    rng = random.Random(seed)
    out: list[_IsoInterval] = []
    for i in range(n):
        # Mid-hour and boundary-exact starts and ends, zero-length and
        # same-partial-hour intervals included.
        start = T0 + timedelta(minutes=rng.choice([0, 0, 17, 59]) + 60 * rng.randrange(0, 72))
        end = start + timedelta(minutes=rng.choice([0, 13, 60, 61, 60 * rng.randrange(1, 48)]))
        for sku_id in rng.sample(["sku-a", "sku-b", "sku-c"], 2):
            out.append(_usage(f"r-{i:03d}", start, end, sku_id=sku_id))
    return out


class TestAnchoredAndWindowedEquivalence:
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
                assert actual.equals(expected), (seed, target_rows)
                if target_rows == 1:
                    assert len(windows) > 1, "target_rows=1 should force many windows"

    def test_partial_hour_interval_bills_nothing(self) -> None:
        start = T0 + timedelta(minutes=10)
        assert _windows([_usage("r", start, start + timedelta(minutes=30))]) == []

    def test_no_usage_yields_nothing(self) -> None:
        assert _windows([]) == []
        assert anchored_intervals([], _DTYPE).height == 0
        assert window_width(anchored_intervals([], _DTYPE)) == timedelta(hours=1)

    def test_anchor_and_n_hours(self) -> None:
        anchored = anchored_intervals(
            [
                _usage("boundary", T0, T0 + timedelta(hours=2)),
                _usage("mid-hour", T0 + timedelta(minutes=30), T0 + timedelta(hours=3)),
            ],
            _DTYPE,
        )
        by_id = {row["resource_id"]: row for row in anchored.iter_rows(named=True)}
        assert by_id["boundary"]["start_hour"] == T0
        assert by_id["boundary"]["n_hours"] == 2
        assert by_id["mid-hour"]["start_hour"] == T0 + timedelta(hours=1)
        assert by_id["mid-hour"]["n_hours"] == 2


class TestCallerSuppliedColumnsAndSort:
    def test_row_columns_are_selected_and_sort_key_is_honoured(self) -> None:
        # Emitted in reverse sku order: without the caller's sort key the rows
        # would keep that insertion order.
        usage = [
            _usage("r-1", T0, T0 + timedelta(hours=2), sku_id="sku-b"),
            _usage("r-2", T0, T0 + timedelta(hours=2), sku_id="sku-a"),
        ]
        windows = _windows(usage, target_rows=1)
        actual = pl.concat(windows)

        assert actual.columns == _ROW_COLUMNS
        assert "region" not in actual.columns
        # usage_start leads the sort key, so each hour's rows are sku-sorted;
        # insertion order was sku-b then sku-a.
        assert actual["sku_id"].to_list() == ["sku-a", "sku-b", "sku-a", "sku-b"]
        assert actual.equals(_one_pass(usage))

    def test_custom_columns_change_output_shape(self) -> None:
        usage = [_usage("r-1", T0, T0 + timedelta(hours=2))]
        row_columns = ["usage_start", "usage_end", "service_name"]
        sort_key = ["usage_start", "service_name"]
        actual = pl.concat(
            _windows(usage, target_rows=1, row_columns=row_columns, sort_key=sort_key)
        )

        assert actual.columns == row_columns
        assert actual.equals(_one_pass(usage, row_columns=row_columns, sort_key=sort_key))


class TestBillingPeriodBoundaries:
    def test_windows_never_cross_period_boundaries(self) -> None:
        # 20:00 on 31 January through 04:00 on 1 February: four rows in each month.
        start = T0 + timedelta(hours=20)
        end = start + timedelta(hours=8)
        usage = [_usage("r", start, end)]
        intervals = anchored_intervals(usage, _DTYPE)
        periods = calendar_billing_periods(start, end)
        assert periods == [(JAN, FEB), (FEB, MAR)]

        per_period = []
        for period_start, period_end in periods:
            # A width wider than the period must still be clipped at its end.
            windows = list(
                iter_hourly_windows(
                    intervals,
                    period_start,
                    period_end,
                    timedelta(days=365),
                    row_columns=_ROW_COLUMNS,
                    sort_key=_SORT_KEY,
                )
            )
            rows = pl.concat(windows) if windows else pl.DataFrame(schema=_DTYPE)
            assert rows.height == 4
            starts = rows["usage_start"].to_list()
            assert all(period_start <= value < period_end for value in starts)
            per_period.append(rows)

        combined = pl.concat(per_period)
        assert combined.equals(_one_pass(usage))
        assert combined["usage_start"].to_list() == [
            start + timedelta(hours=offset) for offset in range(8)
        ]


class TestRechunk:
    def test_equal_pieces_across_frame_boundaries(self) -> None:
        frames = [pl.DataFrame({"x": list(range(a, b))}) for a, b in ((0, 3), (3, 4), (4, 11))]
        pieces = list(rechunk(frames, 4))
        assert [p.height for p in pieces] == [4, 4, 3]
        assert pl.concat(pieces)["x"].to_list() == list(range(11))

    def test_exact_multiple_has_no_short_tail(self) -> None:
        pieces = list(rechunk([pl.DataFrame({"x": list(range(8))})], 4))
        assert [p.height for p in pieces] == [4, 4]

    def test_empty_input(self) -> None:
        assert list(rechunk([], 4)) == []
        assert list(rechunk([pl.DataFrame({"x": []})], 4)) == []


class TestBillingPeriods:
    @pytest.mark.parametrize(
        ("start", "end", "expected"),
        [
            (JAN, JAN + timedelta(hours=72), [(JAN, FEB)]),
            (JAN, FEB, [(JAN, FEB)]),
            (FEB - timedelta(hours=4), FEB + timedelta(hours=1), [(JAN, FEB), (FEB, MAR)]),
            (DEC, JAN + timedelta(hours=1), [(DEC, JAN), (JAN, FEB)]),
        ],
    )
    def test_calendar_billing_periods_matches_cur2(
        self, start: datetime, end: datetime, expected: list[tuple[datetime, datetime]]
    ) -> None:
        assert calendar_billing_periods(start, end) == expected
        assert cur2.calendar_billing_periods(start, end) == expected

    def test_naive_timestamps_are_interpreted_as_utc(self) -> None:
        naive_start = datetime(2024, 1, 31, 20)
        naive_end = datetime(2024, 2, 1, 4)
        assert calendar_billing_periods(naive_start, naive_end) == [
            (JAN, FEB),
            (FEB, MAR),
        ]

    def test_cur2_reexports_the_shared_functions(self) -> None:
        assert cur2.calendar_billing_periods is calendar_billing_periods
        assert cur2.invoice_id_for is invoice_id_for
        assert cur2.billing_period_partition is billing_period_partition
        assert cur2._ISO_FORMAT == ISO_FORMAT

    def test_invoice_id_for(self) -> None:
        assert invoice_id_for(42, JAN) == "curgen-42-202401"
        assert invoice_id_for(42, FEB) == "curgen-42-202402"
        assert cur2.invoice_id_for(42, JAN) == "curgen-42-202401"

    def test_billing_period_partition(self) -> None:
        assert billing_period_partition(JAN) == "BILLING_PERIOD=2024-01"
        assert billing_period_partition(DEC) == "BILLING_PERIOD=2023-12"
        assert cur2.billing_period_partition(JAN) == "BILLING_PERIOD=2024-01"

    def test_iso_format_is_utc_second_precision(self) -> None:
        assert JAN.strftime(ISO_FORMAT) == "2024-01-01T00:00:00Z"
