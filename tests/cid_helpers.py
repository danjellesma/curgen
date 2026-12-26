"""Translate the vendored Cloud Intelligence Dashboards Athena SQL for DuckDB.

The 14 ``.sql`` files under ``tests/fixtures/cid/queries`` are copied from AWS's
Cloud Intelligence Dashboards framework. They are Athena (Presto) SQL written
against an Athena table with partition and template placeholders; DuckDB is not
Athena. This module applies dialect-only rewrites and creates the views in
dependency order.

The rewrites below change syntax or function spelling only. They never decide
which columns or values a view matches on: no date literal is invented, no
filter is added or removed, and no comparison value is rewritten.

Template placeholders mirror the dashboard framework's own expansion rather than
being dialect rewrites:

* ``${cur2_database}.${cur2_table_name}`` (and the ``cur`` spellings used by
  ``account_map``) becomes the local view ``cur2`` over the scenario's CUR 2.0
  Parquet files.
* ``${cur_tags_json}`` becomes the row's ``resource_tags`` map serialized as
  JSON, with ``'{}'`` for an empty map. The framework generates a
  ``json_format(MAP_FROM_ENTRIES(...))`` expression from the tag list chosen in
  a dashboard; ``to_json`` of the CUR map is the direct DuckDB equivalent and
  keeps the selected column data-backed instead of a constant.
* ``${athena_database_name}`` becomes DuckDB's built-in ``main`` schema and
  ``${athena_view_name}`` becomes ``account_map``.
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

import duckdb

if TYPE_CHECKING:
    from collections.abc import Sequence

#: Directory holding the unmodified Athena query files.
CID_QUERIES_DIR = Path(__file__).parent / "fixtures" / "cid" / "queries"

#: View name and SQL file, in dependency order: kpi_instance_mapping is read by
#: kpi_instance_all; everything else is independent.
VIEW_SQL_FILES: tuple[tuple[str, str], ...] = (
    ("summary_view", "cid/summary_view.sql"),
    ("resource_view", "cudos/resource_view.sql"),
    ("hourly_view", "cudos/hourly_view.sql"),
    ("kpi_instance_mapping", "kpi/first_kpi_instance_mapping_view.sql"),
    ("kpi_instance_all", "kpi/kpi_instance_all_view.sql"),
    ("kpi_ebs_storage_all", "kpi/kpi_ebs_storage_view.sql"),
    ("kpi_ebs_snap", "kpi/kpi_ebs_snap_view.sql"),
    ("kpi_s3_storage_all", "kpi/kpi_s3_storage_view.sql"),
    ("ec2_running_cost", "cid/ec2_running_cost.sql"),
    ("compute_savings_plan_eligible_spend", "cid/compute_savings_plan_eligible_spend.sql"),
    ("ri_sp_mapping", "cid/ri_sp_mapping.sql"),
    ("s3_view", "cid/s3.sql"),
    ("account_map", "shared/account_map_cur2.sql"),
    ("scad_cca_summary_view", "scad_cca_summary_view.sql"),
)

#: ``"db"."table"`` (quoted or not) for either CUR template spelling.
_TABLE_REF = re.compile(
    r'"?\$\{(?:cur|cur1|cur2)_database\}"?\s*\.\s*"?\$\{(?:cur|cur1|cur2)_table_name\}"?'
)
#: Athena/Presto interval literal, e.g. ``INTERVAL '7' DAY``.
_INTERVAL = re.compile(r"\bINTERVAL\s+'(\d+)'\s+([A-Za-z]+)", flags=re.IGNORECASE)


def translate_sql(sql: str, *, end: datetime) -> str:
    """Rewrite one Athena view definition into DuckDB-dialect SQL.

    Args:
        sql: The vendored Athena ``CREATE OR REPLACE VIEW`` statement.
        end: End of the simulated window. Every ``current_timestamp`` and
            ``current_date`` is pinned to this instant so results never depend
            on the day the test runs.

    Returns:
        SQL DuckDB accepts, with the same columns, filters and compared values.
    """
    # CUR 2.0 table placeholders -> local view over the scenario's Parquet.
    sql = _TABLE_REF.sub("cur2", sql)

    # Dashboard tag placeholder -> JSON text built from the row's tag map.
    # DuckDB's to_json takes a MAP directly; cannot use Athena's json_format.
    sql = sql.replace(
        "${cur_tags_json}",
        "coalesce(CAST(to_json(resource_tags) AS VARCHAR), '{}')",
    )

    # Athena template names for the account_map view and its schema.
    sql = sql.replace("${athena_view_name}", "account_map")
    sql = sql.replace("${athena_database_name}", "main")

    # Pin wall-clock functions to the end of the simulated window. The views
    # ask for "the last N months/days"; leaving them tied to today would make
    # the fixture expire or pass by accident.
    end_ts = end.strftime("%Y-%m-%d %H:%M:%S")
    end_date = end.strftime("%Y-%m-%d")
    sql = re.sub(
        r"\bcurrent_timestamp\b",
        f"TIMESTAMP '{end_ts}'",
        sql,
        flags=re.IGNORECASE,
    )
    sql = re.sub(
        r"\bcurrent_date\b",
        f"DATE '{end_date}'",
        sql,
        flags=re.IGNORECASE,
    )

    # Athena's approx_distinct -> DuckDB's approx_count_distinct (the quoted
    # spelling also appears in summary_view).
    sql = re.sub(r'"?\bapprox_distinct\b"?', "approx_count_distinct", sql)

    # Athena's from_iso8601_timestamp -> macro registered by build_connection.
    sql = re.sub(r'"?\bfrom_iso8601_timestamp\b"?', "cid_iso8601_timestamp", sql)

    # Athena's ARBITRARY aggregate -> DuckDB's any_value.
    sql = re.sub(r"\bARBITRARY\b", "any_value", sql)

    # DuckDB's VALUES rows are bare tuples. Athena's ``ROW(...)`` constructor
    # inside VALUES is not parsed by DuckDB; strip only the ROW keyword.
    sql = re.sub(r"\bROW\s*\(", "(", sql)

    # Athena allows the reserved words ``year`` and ``month`` as unquoted
    # column aliases; DuckDB rejects them, so quote those two aliases.
    sql = re.sub(r"(-',\s*1\))\s+year\b", r'\1 AS "year"', sql)
    sql = re.sub(r"(-',\s*2\))\s+month\b", r'\1 AS "month"', sql)

    # Athena accepts INTERVAL '1' DAY; DuckDB wants the number unquoted.
    sql = _INTERVAL.sub(r"INTERVAL \1 \2", sql)

    return sql


def _parquet_relation(parquet_paths: Sequence[Path]) -> str:
    """Build the DuckDB ``read_parquet`` call over the scenario's files."""
    paths_sql = ", ".join("'" + str(path).replace("'", "''") + "'" for path in parquet_paths)
    # CUR 2.0 Parquet sits under BILLING_PERIOD=YYYY-MM/ directories and has no
    # billing_period column of its own; hive partitioning supplies the
    # partition column the Athena views select and filter on.
    return (
        f"read_parquet([{paths_sql}], hive_partitioning=true, "
        "hive_types={'BILLING_PERIOD': 'VARCHAR'})"
    )


def build_connection(
    parquet_paths: Sequence[Path],
    *,
    end: datetime,
    cur2_select: str | None = None,
) -> duckdb.DuckDBPyConnection:
    """Open an in-memory DuckDB connection with every CID view created.

    Args:
        parquet_paths: CUR 2.0 Parquet files from one simulated run.
        end: End of the simulated window, used to pin current_timestamp/date.
        cur2_select: Optional SQL selecting from ``raw_cur`` to use as the
            ``cur2`` view. The sensitivity tests pass a mutating SELECT to
            model a regression in CURGen's output; ``None`` uses the rows as-is.

    Returns:
        A connection with ``raw_cur`` (the partitioned Parquet file view) and
        every view in :data:`VIEW_SQL_FILES`.
    """
    conn = duckdb.connect()
    conn.execute("SET TimeZone = 'UTC'")
    # One thread keeps this small fixture deterministic and avoids per-query
    # scheduler overhead.
    conn.execute("SET threads = 1")

    # Athena's from_iso8601_timestamp parses ISO-8601 UTC timestamps; CUR 2.0
    # writes UTC strings ending in Z and DuckDB's CAST accepts the remainder.
    conn.execute("CREATE MACRO cid_iso8601_timestamp(x) AS CAST(replace(x, 'Z', '') AS TIMESTAMP)")

    conn.execute(f"CREATE VIEW raw_cur AS SELECT * FROM {_parquet_relation(parquet_paths)}")
    select_sql = cur2_select or "SELECT * FROM raw_cur"
    conn.execute(f"CREATE VIEW cur2 AS {select_sql}")

    for _view_name, relative_path in VIEW_SQL_FILES:
        source = (CID_QUERIES_DIR / relative_path).read_text(encoding="utf-8")
        conn.execute(translate_sql(source, end=end))
    return conn
