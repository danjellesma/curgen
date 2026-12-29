"""Shared hourly expansion (``curgen.hourly``) and billing periods (``curgen.billing_periods``).

CUR 2.0 and FOCUS both stream through these helpers. Windows must concatenate to
exactly the one-pass expand-and-sort result, whatever their width, and must
honour the caller's row columns and sort key.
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
    @pytest.mark.parametrize("seed", range(5))
    def test_many_small_windows_equal_one_pass(self, seed: int) -> None:
        usage = _random_usage(seed, 25)
        expected = _one_pass(usage)
        assert expected.height > 100
        for target_rows in (1, 7, 50, 10_000):
            assert pl.concat(_windows(usage, target_rows)).equals(expected), target_rows
        # One row per window at average density: many windows, or nothing was split.
        assert len(_windows(usage, 1)) > 20

    def test_period_end_cuts_rows(self) -> None:
        """Rows at or after the period end belong to the next period's file."""
        usage = [_usage("r", T0, T0 + timedelta(hours=30))]
        cut = T0 + timedelta(hours=24)
        rows = pl.concat(_windows(usage, target_rows=5, end=cut))
        assert rows["usage_start"].to_list() == [T0 + timedelta(hours=h) for h in range(24)]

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
                _usage("ends-mid-hour", T0, T0 + timedelta(hours=2, minutes=1)),
            ],
            _DTYPE,
        )
        by_id = {row["resource_id"]: row for row in anchored.iter_rows(named=True)}
        assert by_id["boundary"]["start_hour"] == T0
        assert by_id["boundary"]["n_hours"] == 2
        assert by_id["mid-hour"]["start_hour"] == T0 + timedelta(hours=1)
        assert by_id["mid-hour"]["n_hours"] == 2
        # Running at the 02:00 tick bills that whole hour.
        assert by_id["ends-mid-hour"]["n_hours"] == 3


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
    def test_calendar_billing_periods(
        self, start: datetime, end: datetime, expected: list[tuple[datetime, datetime]]
    ) -> None:
        assert calendar_billing_periods(start, end) == expected

    def test_naive_timestamps_are_interpreted_as_utc(self) -> None:
        assert calendar_billing_periods(datetime(2024, 1, 31, 20), datetime(2024, 2, 1, 4)) == [
            (JAN, FEB),
            (FEB, MAR),
        ]

    def test_period_identifiers(self) -> None:
        invoice = invoice_id_for(42, JAN)
        assert len(invoice) == 10 and invoice.isdigit() and invoice[0] != "0"
        assert invoice == invoice_id_for(42, JAN)
        assert invoice != invoice_id_for(42, FEB)
        assert invoice != invoice_id_for(43, JAN)
        assert billing_period_partition(DEC) == "BILLING_PERIOD=2023-12"
        assert JAN.strftime(ISO_FORMAT) == "2024-01-01T00:00:00Z"
