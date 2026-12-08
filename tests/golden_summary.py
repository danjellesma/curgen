"""A reviewable text sidecar for the golden CUR 2.0 fixture.

The golden fixture is binary Parquet, so a regeneration diff is unreadable in
review: the reviewer sees "44K of bytes changed" and rubber-stamps it. This
module derives a small, deterministic, human-readable summary from that Parquet
-- per-service and per-date row counts, total cost and distinct resource IDs,
plus per-column population counts and per-key map counts -- which is committed
next to the binary fixture and asserted by ``tests/test_golden.py``.

Two properties make the sidecar trustworthy rather than decorative:

* **It is recomputed, never hand-written.** ``tests/test_golden.py`` recomputes
  it from the committed Parquet (catching a hand-edited sidecar) *and* from a
  fresh director run (so an intentional regeneration that forgets the sidecar
  fails loudly instead of silently going stale).
* **Cost sums are order-independent.** ``math.fsum`` is exact, so the totals do
  not depend on the order pyarrow happens to yield rows in. Combined with
  bucketing, that keeps the sidecar stable across the pyarrow version bumps
  that ``compare_cur2_outputs`` (tests/test_golden.py) already tolerates.

Cost is rounded to :data:`COST_DECIMALS` decimal places (sub-micro-dollar). The
raw double sums are not reproducible across environments; the rounded values
are what a reviewer should be comparing.
"""

from __future__ import annotations

import json
import math
from collections import Counter
from pathlib import Path
from typing import Any

from curgen.cur2_files import read_cur2_table
from curgen.schemas import cur2_in_scope_columns

#: Cost values are rounded to this many decimal places before being compared or
#: written. Micro-dollar granularity is well below any real billing difference
#: and well above float64 accumulation noise.
COST_DECIMALS = 6

#: Columns the row/cost sections need. The column-population and map-key
#: sections read the rest of the in-scope columns too; they stay independent of
#: out-of-scope columns, which are always null by contract.
_SUMMARY_COLUMNS = (
    "line_item_product_code",
    "line_item_usage_type",
    "line_item_usage_start_date",
    "line_item_resource_id",
    "line_item_unblended_cost",
    "line_item_blended_cost",
)

ServiceDateKey = tuple[str, str]


class _Bucket:
    """Mutable accumulator for one grouping key."""

    __slots__ = ("rows", "resource_ids", "unblended", "blended")

    def __init__(self) -> None:
        self.rows = 0
        self.resource_ids: set[str] = set()
        self.unblended: list[float] = []
        self.blended: list[float] = []

    def add(self, resource_id: str, unblended: float, blended: float) -> None:
        self.rows += 1
        self.resource_ids.add(resource_id)
        self.unblended.append(unblended)
        self.blended.append(blended)

    def as_dict(self) -> dict[str, Any]:
        return {
            "rows": self.rows,
            "distinct_resource_ids": len(self.resource_ids),
            "unblended_cost": round(math.fsum(self.unblended), COST_DECIMALS),
            "blended_cost": round(math.fsum(self.blended), COST_DECIMALS),
        }


def _round_cost(value: float) -> float:
    return round(value, COST_DECIMALS)


def summarize_cur2(run_dir: Path) -> dict[str, Any]:
    """Summarize a run's CUR 2.0 output into a reviewable dict.

    Args:
        run_dir: A run directory (the one containing ``cur2/``).

    Returns:
        A JSON-serializable dict with these sections:

        - ``totals`` -- whole-file row count, distinct resource ID count and
          unblended/blended cost totals.
        - ``by_service_date`` -- one entry per ``(service, UTC date)``,
          sorted, so a regeneration diff shows which service on which day moved.
        - ``by_service_usage_type`` -- one entry per
          ``(service, usage type)``, which is the granularity that actually
          distinguishes billing components in single-service scenarios.
        - ``column_population`` -- non-null row count for every in-scope
          column, so a regeneration that starts or stops populating a column is
          visible even when row counts and cost do not move.
        - ``tag_key_counts`` -- row count per key in ``resource_tags`` and
          ``tags``, which makes a tag-prefix change reviewable.
        - ``product_map_key_counts`` -- row count per key in the ``product``
          map, which makes an attribute-map change reviewable.

        Every cost is rounded to :data:`COST_DECIMALS`. The result depends only
        on row *content*, never on row order or on Parquet encoding.
    """
    columns = list(dict.fromkeys((*_SUMMARY_COLUMNS, *cur2_in_scope_columns())))
    table = read_cur2_table(run_dir, columns=columns)

    products = table.column("line_item_product_code").to_pylist()
    usage_types = table.column("line_item_usage_type").to_pylist()
    start_dates = table.column("line_item_usage_start_date").to_pylist()
    resource_ids = table.column("line_item_resource_id").to_pylist()
    unblended_costs = table.column("line_item_unblended_cost").to_pylist()
    blended_costs = table.column("line_item_blended_cost").to_pylist()

    by_service_date: dict[ServiceDateKey, _Bucket] = {}
    by_service_usage_type: dict[ServiceDateKey, _Bucket] = {}
    totals = _Bucket()

    for product, usage_type, start, resource_id, unblended, blended in zip(
        products,
        usage_types,
        start_dates,
        resource_ids,
        unblended_costs,
        blended_costs,
        strict=True,
    ):
        unblended_value = float(unblended or 0.0)
        blended_value = float(blended or 0.0)
        resource_id_value = "" if resource_id is None else str(resource_id)
        service = "(none)" if product is None else str(product)
        usage_type_value = "(none)" if usage_type is None else str(usage_type)
        date = start.date().isoformat() if start is not None else "(none)"

        totals.add(resource_id_value, unblended_value, blended_value)
        by_service_date.setdefault((service, date), _Bucket()).add(
            resource_id_value, unblended_value, blended_value
        )
        by_service_usage_type.setdefault((service, usage_type_value), _Bucket()).add(
            resource_id_value, unblended_value, blended_value
        )

    def _render(
        buckets: dict[ServiceDateKey, _Bucket], key_names: tuple[str, str]
    ) -> list[dict[str, Any]]:
        return [
            {
                key_names[0]: key[0],
                key_names[1]: key[1],
                **bucket.as_dict(),
            }
            for key, bucket in sorted(buckets.items())
        ]

    return {
        "totals": totals.as_dict(),
        "by_service_date": _render(by_service_date, ("service", "date")),
        "by_service_usage_type": _render(by_service_usage_type, ("service", "usage_type")),
        "column_population": [
            {"column": name, "non_null_rows": table.num_rows - table.column(name).null_count}
            for name in columns
        ],
        "tag_key_counts": [
            {"column": column, "key": key, "rows": rows}
            for (column, key), rows in sorted(
                _map_key_counts(table, ("resource_tags", "tags")).items()
            )
        ],
        "product_map_key_counts": [
            {"key": key, "rows": rows}
            for (_column, key), rows in sorted(_map_key_counts(table, ("product",)).items())
        ],
    }


def _map_key_counts(table: Any, columns: tuple[str, ...]) -> Counter[tuple[str, str]]:
    """Count the rows in which each key appears in each map column."""
    counts: Counter[tuple[str, str]] = Counter()
    for column in columns:
        for entries in table.column(column).to_pylist():
            if entries:
                for key, _value in entries:
                    counts[(column, key)] += 1
    return counts


def render_summary(summary: dict[str, Any]) -> str:
    """Render a summary as the canonical text committed to the repository."""
    return json.dumps(summary, indent=2, sort_keys=False) + "\n"


#: Keyed sections of the CUR 2.0 sidecar, in diff order, with their key columns.
CUR2_SECTIONS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("by_service_date", ("service", "date")),
    ("by_service_usage_type", ("service", "usage_type")),
    ("column_population", ("column",)),
    ("tag_key_counts", ("column", "key")),
    ("product_map_key_counts", ("key",)),
)


def diff_summaries(
    expected: dict[str, Any],
    actual: dict[str, Any],
    sections: tuple[tuple[str, tuple[str, ...]], ...] = CUR2_SECTIONS,
) -> list[str]:
    """Describe how ``actual`` differs from ``expected``, bucket by bucket.

    This is the payoff of the sidecar: a regeneration that moves 693 rows by a
    few cents reports as one line per affected service and day, rather than as
    an opaque binary diff.

    Args:
        expected: The committed summary.
        actual: The summary recomputed from a fresh run.
        sections: The keyed sections to compare, with their key columns.
            ``totals`` is always compared first.

    Returns:
        Human-readable difference lines. Empty if the two agree.
    """
    lines: list[str] = []
    lines.extend(_diff_section("totals", (), expected, actual))

    for section, key_names in sections:
        lines.extend(_diff_section(section, key_names, expected, actual))
    return lines


def _diff_section(
    section: str,
    key_names: tuple[str, ...],
    expected: dict[str, Any],
    actual: dict[str, Any],
) -> list[str]:
    """Diff one section of two summaries, keyed by ``key_names``."""
    expected_rows = _keyed(section, key_names, expected)
    actual_rows = _keyed(section, key_names, actual)

    lines: list[str] = []
    for key in sorted(set(expected_rows) | set(actual_rows)):
        label = f"{section}[{', '.join(f'{n}={v}' for n, v in zip(key_names, key, strict=True))}]"
        if key not in actual_rows:
            lines.append(f"{label}: removed")
            continue
        if key not in expected_rows:
            lines.append(f"{label}: added {json.dumps(actual_rows[key], sort_keys=True)}")
            continue
        for field, expected_value in expected_rows[key].items():
            actual_value = actual_rows[key][field]
            if expected_value != actual_value:
                lines.append(f"{label}: {field} {expected_value} -> {actual_value}")
    return lines


def _keyed(
    section: str,
    key_names: tuple[str, ...],
    summary: dict[str, Any],
) -> dict[tuple[str, ...], dict[str, Any]]:
    """Index one summary section by its key columns.

    ``totals`` has no key columns, so it is keyed by an empty tuple and treated
    as a single row.
    """
    rows = summary.get(section, [])
    if not key_names:
        return {(): dict(rows)}
    return {
        tuple(str(row[name]) for name in key_names): {
            field: value for field, value in row.items() if field not in key_names
        }
        for row in rows
    }
