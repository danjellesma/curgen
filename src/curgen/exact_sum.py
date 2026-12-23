"""Exact fixed-point summation for rolled-up cost and quantity columns.

Collapsing a frame to one row per day (or per adjustment bucket) sums a
``Float64`` column, and f64 addition is not associative. Polars does not fix the
order of a grouped reduction, so two runs over identical rows can disagree in
the last bit. That stayed invisible while every hour of a day carried the same
quantity: equal addends round to the same f64 whatever order they are added in.
A demand curve makes the addends unequal, and the reduction order then shows up
as different Parquet bytes for the same scenario seed.

:func:`exact_sum` sums in fixed-point instead. The per-row value is cast to
``Decimal(38, <scale>)`` first -- rounding there is a single per-row operation,
not an order-dependent one -- and Decimal addition is exact, so the total cannot
depend on how Polars groups or reduces the rows. Casting the total back to
``Float64`` after the sum keeps every emitted column and pinned schema exactly
what it was, and any arithmetic downstream sees the same dtype it always did.

The scale is not just cosmetic. ``Decimal(38, 12)`` keeps 26 integer digits,
far more than any byte-derived quantity can reach (the worst case in the code
is ~1e11 bytes billed for every hour of a month, ~9e14), while 12 fractional
digits leave the rounding well below the 1e-9 relative tolerance the
hourly-vs-daily reconciliation uses. A coarser scale is visible there: a
GB-month quantity like ``100 / 730`` needs more than nine fractional digits
before 24 hourly rows reconcile to the hourly total.
"""

from __future__ import annotations

import polars as pl

__all__ = ["EXACT_SCALE", "exact_sum"]

#: Decimal scale every collapsed sum uses. See the module docstring for why 12
#: is the floor: 26 integer digits of headroom, and fractional rounding far
#: below the reconciliation tolerance.
EXACT_SCALE = 12


def exact_sum(expr: pl.Expr, *, scale: int = EXACT_SCALE, preserve_nulls: bool = False) -> pl.Expr:
    """Sum ``expr`` exactly in fixed-point and return the total as ``Float64``.

    Use this instead of ``expr.sum()`` for every ``group_by(...).agg(...)`` that
    totals money or a quantity. f64 sums depend on Polars' reduction order, so
    they can differ between two runs over the same rows once the addends are
    unequal (which a demand curve makes them). Decimal addition is exact, so the
    result is identical in any order.

    Polars sums an all-null group to ``0.0``. With ``preserve_nulls=True`` an
    all-null group yields ``null`` instead, matching the hourly rows it rolls up
    (the daily granularity path needs this). The default keeps the historical
    ``0.0`` result so existing aggregated output stays byte-identical.

    Args:
        expr: The per-row value to total, typically a per-row product such as
            ``pl.col("hourly_cost") * pl.col("hours")``.
        scale: Fractional digits kept by the fixed-point sum. The default keeps
            the values the hourly path produces; only change it with a reason
            that also rules out overflow, since ``Decimal(38, scale)`` holds
            ``38 - scale`` integer digits.
        preserve_nulls: Return ``null`` when every value in the group is null.

    Returns:
        An expression evaluating to the total as ``Float64``, the dtype the
        output schema expects.
    """
    total = expr.cast(pl.Decimal(38, scale)).sum().cast(pl.Float64)
    if not preserve_nulls:
        return total
    return pl.when(expr.count() > 0).then(total).otherwise(pl.lit(None, dtype=pl.Float64))
