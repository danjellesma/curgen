"""A reviewable text sidecar for the golden FOCUS v1.4 fixture.

The FOCUS counterpart of :mod:`tests.golden_summary`: the golden fixture is
binary Parquet, so this module derives a small, deterministic summary from it
that is committed beside the Parquet and asserted by
``tests/test_golden_focus.py``. A regeneration diff then names the service,
date or charge shape that moved instead of showing an opaque byte change.

FOCUS cost columns are ``decimal128(20, 10)``, so the sums here are exact
:class:`~decimal.Decimal` arithmetic and are written as strings. Unlike the
CUR 2.0 sidecar, no rounding is needed for them to be stable across
environments, and the sections add up to the totals exactly.
"""

from __future__ import annotations

import json
from collections import Counter
from decimal import Decimal
from pathlib import Path
from typing import Any

from curgen.focus_files import read_focus_table
from curgen.schemas import focus_v1_4_schema

#: Cost columns summed in every bucket. ``BilledCost`` is what is invoiced and
#: ``EffectiveCost`` is the amortized view; the two diverge exactly on commitment
#: rows, which is what makes the pair worth tracking. ``ListCost`` and
#: ``ContractedCost`` are totalled only, which keeps the per-bucket sections short.
BUCKET_COSTS = ("BilledCost", "EffectiveCost")
TOTAL_COSTS = ("BilledCost", "EffectiveCost", "ListCost", "ContractedCost")

#: Keyed sections of the FOCUS sidecar, in diff order, with their key columns.
FOCUS_SECTIONS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("by_service_date", ("service", "date")),
    ("by_charge_shape", ("category", "frequency", "commitment_status")),
    ("column_population", ("column",)),
    ("tag_key_counts", ("key",)),
)

_NONE = "(none)"


class _Bucket:
    """Mutable accumulator for one grouping key."""

    __slots__ = ("costs", "resource_ids", "rows")

    def __init__(self, cost_columns: tuple[str, ...]) -> None:
        self.rows = 0
        self.resource_ids: set[str] = set()
        self.costs = dict.fromkeys(cost_columns, Decimal(0))

    def add(self, row: dict[str, Any]) -> None:
        self.rows += 1
        if row["ResourceId"] is not None:
            self.resource_ids.add(str(row["ResourceId"]))
        for column in self.costs:
            value = row[column]
            if value is not None:
                self.costs[column] += value

    def as_dict(self) -> dict[str, Any]:
        return {
            "rows": self.rows,
            "distinct_resource_ids": len(self.resource_ids),
            **{column: str(total) for column, total in self.costs.items()},
        }


def _label(value: Any) -> str:
    return _NONE if value is None else str(value)


def summarize_focus(run_dir: Path) -> dict[str, Any]:
    """Summarize a run's FOCUS output into a reviewable dict.

    Args:
        run_dir: A run directory (the one containing ``focus/``).

    Returns:
        A JSON-serializable dict with these sections:

        - ``totals`` -- row count, distinct ``ResourceId`` count and the
          :data:`TOTAL_COSTS` sums.
        - ``by_service_date`` -- one entry per ``(ServiceName, UTC date of
          ChargePeriodStart)``.
        - ``by_charge_shape`` -- one entry per ``(ChargeCategory,
          ChargeFrequency, CommitmentDiscountStatus)``, so a regeneration that
          adds, drops or reprices a commitment charge shape is visible on its own.
        - ``column_population`` -- non-null row count for every pinned FOCUS
          column, so starting or stopping a column is visible even when rows and
          cost do not move.
        - ``tag_key_counts`` -- row count per key of the ``Tags`` JSON object.

        The result depends only on row content, never on row order or on
        Parquet encoding.
    """
    table = read_focus_table(run_dir)
    totals = _Bucket(TOTAL_COSTS)
    by_service_date: dict[tuple[str, ...], _Bucket] = {}
    by_charge_shape: dict[tuple[str, ...], _Bucket] = {}
    tag_keys: Counter[str] = Counter()

    for row in table.to_pylist():
        start = row["ChargePeriodStart"]
        date = _NONE if start is None else start.date().isoformat()
        totals.add(row)
        by_service_date.setdefault((_label(row["ServiceName"]), date), _Bucket(BUCKET_COSTS)).add(
            row
        )
        by_charge_shape.setdefault(
            (
                _label(row["ChargeCategory"]),
                _label(row["ChargeFrequency"]),
                _label(row["CommitmentDiscountStatus"]),
            ),
            _Bucket(BUCKET_COSTS),
        ).add(row)
        if row["Tags"]:
            tag_keys.update(json.loads(row["Tags"]).keys())

    def _render(
        buckets: dict[tuple[str, ...], _Bucket], key_names: tuple[str, ...]
    ) -> list[dict[str, Any]]:
        return [
            {**dict(zip(key_names, key, strict=True)), **bucket.as_dict()}
            for key, bucket in sorted(buckets.items())
        ]

    return {
        "totals": totals.as_dict(),
        "by_service_date": _render(by_service_date, FOCUS_SECTIONS[0][1]),
        "by_charge_shape": _render(by_charge_shape, FOCUS_SECTIONS[1][1]),
        "column_population": [
            {"column": name, "non_null_rows": table.num_rows - table.column(name).null_count}
            for name in focus_v1_4_schema().names
        ],
        "tag_key_counts": [{"key": key, "rows": rows} for key, rows in sorted(tag_keys.items())],
    }
