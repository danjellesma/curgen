"""CUR 2.0 reconciled against ground truth with SQL, per resource and hour.

``tests/conftest.py`` runs the real director on ``cost_change_detection.yaml``
and rebuilds a per-resource-hour answer key from ground truth's event deltas,
independently of the interval ledger CUR 2.0 renders from. The comparison is per
resource and hour because one global sum hides errors that cancel out.
"""

from __future__ import annotations

import re

import duckdb
import pytest

from curgen.schemas import cur2_schema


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

    def test_every_expected_resource_hour_is_covered(
        self, duckdb_conn: duckdb.DuckDBPyConnection
    ) -> None:
        """The reconciliation above would also pass on two empty tables.

        An instance launched at hour H is pending at that tick, so it bills from
        H+1: 5 t3.micro for 71 hours and 5 until hour 24, 3 m5.large from hour 13
        to the end and 2 until hour 36.
        """
        expected = 5 * 71 + 5 * 23 + 3 * 59 + 2 * 23
        assert duckdb_conn.execute(
            "SELECT COUNT(*), COUNT(DISTINCT (line_item_resource_id, usage_hour)) FROM cur2"
        ).fetchone() == (expected, expected)


class TestMapColumnContents:
    """Validate the MAP<string,string> columns (product, resource_tags) by
    flattening them in SQL."""

    def test_product_map_agrees_with_the_instance_type_column(
        self, duckdb_conn: duckdb.DuckDBPyConnection
    ) -> None:
        assert duckdb_conn.execute(
            """
            SELECT DISTINCT
                product['instance_type_family'],
                product_instance_family,
                split_part(product_instance_type, '.', 1)
            FROM cur2 ORDER BY 1
            """
        ).fetchall() == [
            ("m5", "General purpose", "m5"),
            ("t3", "General purpose", "t3"),
        ]

    def test_product_map_keys_are_snake_case_and_not_top_level_columns(
        self, duckdb_conn: duckdb.DuckDBPyConnection
    ) -> None:
        keys = [
            row[0]
            for row in duckdb_conn.execute(
                "SELECT DISTINCT unnest(map_keys(product)) AS key FROM cur2 ORDER BY 1"
            ).fetchall()
        ]
        assert keys
        top_level = {name for name in cur2_schema().names if name.startswith("product_")}
        for key in keys:
            assert key == key.lower(), f"{key} is camelCase"
            assert re.fullmatch(r"[a-z0-9_]+", key), f"{key} is not snake_case"
            assert f"product_{key}" not in top_level, f"{key} duplicates a top-level column"

    def test_every_aws_usage_row_has_region_and_product_name(
        self, duckdb_conn: duckdb.DuckDBPyConnection
    ) -> None:
        missing = duckdb_conn.execute(
            """
            SELECT
                count(*) FILTER (
                    WHERE line_item_line_item_type = 'Usage'
                      AND bill_billing_entity = 'AWS'
                      AND (product['region'] IS NULL
                           OR product['region'] != product_region_code)),
                count(*) FILTER (
                    WHERE line_item_line_item_type = 'Usage'
                      AND bill_billing_entity = 'AWS'
                      AND (product['product_name'] IS NULL
                           OR product['product_name'] = ''))
            FROM cur2
            """
        ).fetchone()
        assert missing == (0, 0)
        assert (
            duckdb_conn.execute(
                "SELECT count(*) FROM cur2 WHERE line_item_line_item_type = 'Usage' "
                "AND bill_billing_entity = 'AWS'"
            ).fetchone()[0]
            > 0
        )

    def test_every_emitted_product_code_has_a_family(
        self, duckdb_conn: duckdb.DuckDBPyConnection
    ) -> None:
        rows = duckdb_conn.execute(
            "SELECT DISTINCT line_item_product_code, product_product_family FROM cur2 ORDER BY 1"
        ).fetchall()
        assert rows
        assert all(family for _, family in rows), rows

    def test_a_tag_allocates_exactly_the_hours_it_was_attached(
        self, duckdb_conn: duckdb.DuckDBPyConnection
    ) -> None:
        """Hour 48 tags every surviving instance, so the tag holds all spend from then on."""
        ((tagged, untagged_after, first_hour),) = duckdb_conn.execute(
            """
            SELECT
                SUM(line_item_unblended_cost) FILTER (
                    WHERE resource_tags['user_environment'] = 'production'),
                COUNT(*) FILTER (
                    WHERE usage_hour >= 48 AND resource_tags['user_environment'] IS NULL),
                MIN(usage_hour) FILTER (
                    WHERE resource_tags['user_environment'] = 'production')
            FROM cur2
            """
        ).fetchall()
        assert first_hour == 48
        assert untagged_after == 0
        # 24 hours of 5 t3.micro and the 3 m5.large still running.
        assert tagged == pytest.approx(24 * (5 * 0.0104 + 3 * 0.096), abs=1e-6)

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
