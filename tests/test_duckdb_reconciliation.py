"""DuckDB-based reconciliation tests for CUR 2.0 output.

Closes an end-to-end verification gap: prior to this file, no test
ran a real ``FluxDirector`` simulation with ``output.cur.version: 2`` and
checked the resulting Parquet against ground truth — ``test_cur2_observer.py``
constructs ``CUR2Observer`` directly against a hand-built ``IntervalLedger``.
The fixtures in ``tests/conftest.py`` run the real director/CLI dispatch path
(``cost_change_detection.yaml``, seed 42) and these tests reconcile that real
output with analytical SQL instead of row-by-row Python assertions.

Ground truth writes summed per-resource-hour costs (state_change deltas +
hourly_checkpoint aggregates), not per-line-item rows, while CUR 2.0 renders
per-interval-hour rows — an expected shape difference, not a bug. Grouping by
resource and by hour (rather than a single global sum) is deliberate: a global
sum can hide per-resource or per-hour errors that cancel out.

**Real finding, since fixed:** these two headline reconciliation
tests originally caught a genuine CUR 2.0 correctness bug, not a fixture
problem. Root cause: ``_expand_to_hourly`` in ``src/curgen/observers/cur2.py``
bucketed each billing interval by ``start_hour = start_time.dt.truncate("1h")``
and then billed that *entire* truncated hour, even when the interval's real
``start_time`` fell partway through it. Every resource created via a
scripted event goes ``pending`` at the scenario hour boundary and only
transitions to ``running`` some seconds later (e.g. ``00:00:43`` in this
fixture's launch batch) — ground truth (the answer key, D-D) correctly
records $0 for that boundary hour because the resource wasn't yet billable
at the instant the hourly checkpoint was taken, but CUR 2.0 billed the whole
hour anyway. The result was a full extra hourly-rate line item per resource
per interval-start, confirmed both per-resource-hour and in the per-resource
lifetime total (no cancellation from a symmetric termination-side effect):
in this fixture, all 15 resources that start with the two launch batches
(10 x t3.micro at hour 0, 5 x m5.large at hour 12) were overbilled by exactly
one hourly rate — CUR2 total per t3.micro instance was $0.2496 vs ground
truth's $0.2392 (diff = $0.0104 = one t3.micro-hour); CUR2 total per
m5.large instance was $2.304 vs ground truth's $2.208 (diff = $0.096 = one
m5.large-hour). Fixed by anchoring hourly expansion at the first hour
boundary at or after ``start_time`` rather than the truncated hour it falls
in (``cur2.py`` and, since it had the identical pattern, ``expansion.py``'s
legacy expansion path).
"""

from __future__ import annotations

import duckdb


class TestHeadlineReconciliation:
    """sum(line_item_unblended_cost) must equal ground truth, per resource
    and by hour — not as a single global sum."""

    def test_per_resource_hour_costs_match_ground_truth(
        self, duckdb_conn: duckdb.DuckDBPyConnection
    ) -> None:
        """Every (resource, hour) CUR 2.0 total matches the reconstructed
        ground-truth rate for that resource-hour, and vice versa."""
        rows = duckdb_conn.execute(
            """
            WITH cur_totals AS (
                SELECT
                    line_item_resource_id AS resource_id,
                    usage_hour AS hour,
                    SUM(line_item_unblended_cost) AS cur_cost
                FROM cur2
                -- Credits, refunds and tax are not resource charges, so they
                -- have no resource-hour counterpart in the answer key.
                WHERE coalesce(line_item_line_item_type, '') NOT IN
                    ('Credit', 'Refund', 'Tax')
                GROUP BY line_item_resource_id, usage_hour
            )
            SELECT
                COALESCE(c.resource_id, g.resource_id) AS resource_id,
                COALESCE(c.hour, g.hour) AS hour,
                c.cur_cost,
                g.cost AS gt_cost
            FROM cur_totals c
            FULL OUTER JOIN ground_truth_resource_hourly g
                ON c.resource_id = g.resource_id AND c.hour = g.hour
            WHERE c.cur_cost IS NULL
               OR g.cost IS NULL
               OR abs(c.cur_cost - g.cost) > 1e-6
            """
        ).fetchall()

        assert rows == [], (
            f"{len(rows)} resource-hour mismatch(es) between CUR 2.0 and "
            f"reconstructed ground truth (resource_id, hour, cur_cost, "
            f"gt_cost): {rows[:20]}"
        )

    def test_per_hour_totals_match_ground_truth(
        self, duckdb_conn: duckdb.DuckDBPyConnection
    ) -> None:
        """Summed across all resources, each hour's CUR 2.0 total matches
        ground truth — a coarser slice than the per-resource check above,
        kept as an independent cross-check."""
        rows = duckdb_conn.execute(
            """
            WITH cur_hourly AS (
                SELECT usage_hour AS hour, SUM(line_item_unblended_cost) AS cur_cost
                FROM cur2
                WHERE coalesce(line_item_line_item_type, '') NOT IN
                    ('Credit', 'Refund', 'Tax')
                GROUP BY usage_hour
            ),
            gt_hourly AS (
                SELECT hour, SUM(cost) AS gt_cost
                FROM ground_truth_resource_hourly
                GROUP BY hour
            )
            SELECT
                COALESCE(c.hour, g.hour) AS hour,
                c.cur_cost,
                g.gt_cost
            FROM cur_hourly c
            FULL OUTER JOIN gt_hourly g ON c.hour = g.hour
            WHERE c.cur_cost IS NULL
               OR g.gt_cost IS NULL
               OR abs(c.cur_cost - g.gt_cost) > 1e-6
            """
        ).fetchall()

        assert rows == [], (
            f"{len(rows)} hour(s) with CUR 2.0 vs ground-truth total "
            f"mismatch (hour, cur_cost, gt_cost): {rows[:20]}"
        )

    def test_reconciliation_covers_a_nonempty_dataset(
        self, duckdb_conn: duckdb.DuckDBPyConnection
    ) -> None:
        """Guard against a vacuously-true reconciliation over empty tables."""
        (cur_rows,) = duckdb_conn.execute("SELECT COUNT(*) FROM cur2").fetchone()
        (gt_rows,) = duckdb_conn.execute(
            "SELECT COUNT(*) FROM ground_truth_resource_hourly"
        ).fetchone()
        assert cur_rows > 0, "CUR 2.0 Parquet produced no rows"
        assert gt_rows > 0, "Ground-truth reconstruction produced no resource-hours"


class TestMapColumnContents:
    """Validate the MAP<string,string> columns (product, resource_tags) by
    flattening them in SQL."""

    def test_product_map_has_sensible_instance_type_entries(
        self, duckdb_conn: duckdb.DuckDBPyConnection
    ) -> None:
        """The 'product' map's instanceType entries are non-null/non-empty
        for EC2 rows and match product_instance_type."""
        rows = duckdb_conn.execute(
            """
            SELECT t.value AS instance_type, COUNT(*) AS n
            FROM cur2 c, UNNEST(map_extract(c.product, 'instanceType')) AS t(value)
            WHERE c.line_item_product_code = 'AmazonEC2'
            GROUP BY t.value
            ORDER BY t.value
            """
        ).fetchall()

        assert rows, "No 'instanceType' entries found in the product map for EC2 rows"
        for instance_type, count in rows:
            assert instance_type, "Empty instanceType value in product map"
            assert count > 0

        mismatches = duckdb_conn.execute(
            """
            SELECT COUNT(*)
            FROM cur2 c, UNNEST(map_extract(c.product, 'instanceType')) AS t(value)
            WHERE c.line_item_product_code = 'AmazonEC2'
              AND t.value != c.product_instance_type
            """
        ).fetchone()
        assert mismatches is not None and mismatches[0] == 0, (
            "product['instanceType'] disagrees with product_instance_type for "
            f"{mismatches[0] if mismatches else '?'} row(s)"
        )

    def test_tag_based_allocation_query_returns_sensible_totals(
        self, duckdb_conn: duckdb.DuckDBPyConnection
    ) -> None:
        """A tag-based allocation query over resource_tags returns non-null,
        non-empty totals for tagged resources, and the allocated total does
        not exceed the grand total (tags are a subset of all spend)."""
        (grand_total,) = duckdb_conn.execute(
            "SELECT SUM(line_item_unblended_cost) FROM cur2"
        ).fetchone()
        assert grand_total is not None and grand_total > 0

        allocation_rows = duckdb_conn.execute(
            """
            SELECT entry.key AS tag_key, entry.value AS tag_value,
                   SUM(c.line_item_unblended_cost) AS total
            FROM cur2 c, UNNEST(map_entries(c.resource_tags)) AS t(entry)
            WHERE c.resource_tags IS NOT NULL
            GROUP BY entry.key, entry.value
            ORDER BY entry.key, entry.value
            """
        ).fetchall()

        assert allocation_rows, (
            "Tag-based allocation query returned no rows — resource_tags is "
            "empty or unpopulated across the whole run"
        )
        for tag_key, tag_value, total in allocation_rows:
            assert tag_key, "Empty tag key in resource_tags map"
            assert tag_value, "Empty tag value in resource_tags map"
            assert total is not None and total > 0, (
                f"Non-positive allocation total for tag {tag_key}={tag_value}: {total}"
            )
            assert total <= grand_total + 1e-6, (
                f"Allocated total for tag {tag_key}={tag_value} ({total}) exceeds "
                f"the grand total ({grand_total})"
            )

    def test_no_internal_tags_leak_into_resource_tags(
        self, duckdb_conn: duckdb.DuckDBPyConnection
    ) -> None:
        """Underscore-prefixed simulator plumbing tags (_cpu, _memory) must
        never appear in the customer-facing resource_tags map."""
        (leaked,) = duckdb_conn.execute(
            """
            SELECT COUNT(*)
            FROM cur2 c, UNNEST(map_keys(c.resource_tags)) AS t(key)
            WHERE t.key LIKE '\\_%' ESCAPE '\\'
            """
        ).fetchone()
        assert leaked == 0, f"{leaked} underscore-prefixed key(s) leaked into resource_tags"
