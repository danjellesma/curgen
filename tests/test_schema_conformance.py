"""Conformance tests for ``src/curgen/schemas.py`` against the pinned JSON.

The pinned JSON in ``schemas/`` is the authoritative spec.
These tests read ``schemas/*_columns.json`` directly, so they fail if the
pinned data and the type mapping in ``src/curgen/schemas.py`` ever diverge
in either direction.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pyarrow as pa  # type: ignore[import-untyped]
import pyarrow.parquet as pq  # type: ignore[import-untyped]
import pytest

from curgen.schemas import (
    CUR2_COLUMNS_JSON,
    FOCUS_V1_4_COLUMNS_JSON,
    UnknownColumnTypeError,
    column_levels,
    cur2_in_scope_columns,
    cur2_schema,
    focus_v1_4_in_scope_columns,
    focus_v1_4_levels,
    focus_v1_4_schema,
    in_scope_columns,
    schema_from_pinned_json,
)

CUR2_MAP_COLUMNS: tuple[str, ...] = ("product", "resource_tags", "cost_category")

EXPECTED_TYPES: dict[str, pa.DataType] = {
    "string": pa.string(),
    "double": pa.float64(),
    "timestamp": pa.timestamp("us", tz="UTC"),
    "mapmap<string, string>": pa.map_(pa.string(), pa.string()),
    "mapmap<string, double>": pa.map_(pa.string(), pa.float64()),
    "String": pa.string(),
    "Decimal": pa.decimal128(20, 10),
    "JSON": pa.string(),
    "Date/Time": pa.timestamp("us", tz="UTC"),
}


def _read_pinned(path: Path) -> list[dict[str, Any]]:
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    ("schema_fn", "json_path"),
    [
        pytest.param(cur2_schema, CUR2_COLUMNS_JSON, id="cur2"),
        pytest.param(focus_v1_4_schema, FOCUS_V1_4_COLUMNS_JSON, id="focus"),
    ],
)
def test_schema_matches_pinned_json(schema_fn: Callable[[], pa.Schema], json_path: Path) -> None:
    """Column count, order, names, nullability and types mirror the JSON."""
    pinned = _read_pinned(json_path)
    schema = schema_fn()
    assert len(schema) == len(pinned)
    assert schema.names == [column["column_name"] for column in pinned]
    for field, column in zip(schema, pinned, strict=True):
        assert field.nullable == column["nullable"]
        assert field.type == EXPECTED_TYPES[column["type"]]


def test_in_scope_columns_match_pinned_json() -> None:
    """In-scope helpers and the generic path-based API agree with the JSON."""
    for in_scope_fn, json_path in (
        (cur2_in_scope_columns, CUR2_COLUMNS_JSON),
        (focus_v1_4_in_scope_columns, FOCUS_V1_4_COLUMNS_JSON),
    ):
        pinned = _read_pinned(json_path)
        expected = tuple(column["column_name"] for column in pinned if column["in_scope"])
        assert in_scope_fn() == expected
        assert in_scope_columns(json_path) == expected


def test_schema_includes_out_of_scope_columns() -> None:
    """Out-of-scope CUR 2.0 columns stay in the schema for data-dictionary parity."""
    pinned = _read_pinned(CUR2_COLUMNS_JSON)
    out_of_scope = {column["column_name"] for column in pinned if not column["in_scope"]}
    assert out_of_scope
    assert out_of_scope <= set(cur2_schema().names)


def test_cur2_map_columns_are_map_string_string() -> None:
    """Every pinned string-valued map column builds as MAP<string, string>."""
    schema = cur2_schema()
    expected = pa.map_(pa.string(), pa.string())
    for name in CUR2_MAP_COLUMNS:
        assert schema.field(name).type == expected
    pinned_map_columns = [
        column["column_name"]
        for column in _read_pinned(CUR2_COLUMNS_JSON)
        if column["type"] == "mapmap<string, string>"
    ]
    assert set(CUR2_MAP_COLUMNS) <= set(pinned_map_columns)
    for name in pinned_map_columns:
        map_type = schema.field(name).type
        assert pa.types.is_map(map_type)
        assert map_type.key_type == pa.string()
        assert map_type.item_type == pa.string()


@pytest.mark.parametrize(
    ("json_path", "column_index"),
    [
        pytest.param(CUR2_COLUMNS_JSON, 0, id="cur2"),
        pytest.param(FOCUS_V1_4_COLUMNS_JSON, 0, id="focus"),
    ],
)
def test_unknown_type_string_raises_clear_error(
    tmp_path: Path, json_path: Path, column_index: int
) -> None:
    """An unmapped pinned type string fails loudly, naming column and type."""
    pinned = _read_pinned(json_path)
    pinned[column_index]["type"] = "money"
    mutated = tmp_path / json_path.name
    mutated.write_text(json.dumps(pinned), encoding="utf-8")
    with pytest.raises(UnknownColumnTypeError, match="money"):
        schema_from_pinned_json(mutated)


def test_cur2_schema_parquet_round_trip_preserves_map_types(tmp_path: Path) -> None:
    """A one-row table with populated map columns round-trips MAP types via Parquet."""
    schema = cur2_schema()
    row: dict[str, Any] = dict.fromkeys(schema.names)
    for field in schema:
        if pa.types.is_map(field.type):
            row[field.name] = (
                [("enabled", "true")] if field.type.item_type == pa.string() else [("weight", 1.0)]
            )
    table = pa.Table.from_pylist([row], schema=schema)

    parquet_path = tmp_path / "cur2_roundtrip.parquet"
    pq.write_table(table, parquet_path)
    read_back = pq.read_table(parquet_path)

    assert read_back.num_rows == 1
    assert read_back.schema.equals(schema, check_metadata=False)
    for index, field in enumerate(schema):
        if pa.types.is_map(field.type):
            assert read_back.schema.field(index).type == field.type
            assert read_back.column(index).to_pylist() == table.column(index).to_pylist()


FOCUS_LEVEL_COUNTS = {"Mandatory": 21, "Conditional": 40, "Recommended": 4, "Optional": 0}


def test_focus_levels_cover_every_column_with_expected_counts() -> None:
    """Every FOCUS record declares a valid level, in the pinned v1.4 proportions."""
    pinned = _read_pinned(FOCUS_V1_4_COLUMNS_JSON)
    counts = dict.fromkeys(FOCUS_LEVEL_COUNTS, 0)
    for column in pinned:
        level = column.get("level")
        assert level in FOCUS_LEVEL_COUNTS, f"{column['column_name']!r} has invalid level {level!r}"
        counts[str(level)] += 1
    assert counts == FOCUS_LEVEL_COUNTS


def test_focus_v1_4_levels_helper_matches_pinned_json() -> None:
    """``focus_v1_4_levels()`` returns exactly the pinned mapping, in pinned order."""
    pinned = _read_pinned(FOCUS_V1_4_COLUMNS_JSON)
    expected = {column["column_name"]: column["level"] for column in pinned}
    levels = focus_v1_4_levels()
    assert levels == expected
    assert list(levels) == [column["column_name"] for column in pinned]
    # The helper hands back a copy, so a caller cannot corrupt the cache.
    levels["BilledCost"] = "Optional"
    assert focus_v1_4_levels() == expected


def test_cur2_records_have_no_level() -> None:
    """The optional ``level`` field did not leak into CUR 2.0 pinned data."""
    pinned = _read_pinned(CUR2_COLUMNS_JSON)
    assert all("level" not in column for column in pinned)
    assert column_levels(CUR2_COLUMNS_JSON) == {}
    assert focus_v1_4_levels()


def test_invalid_level_raises_clear_error(tmp_path: Path) -> None:
    """An unrecognised level fails loudly, naming the column and the bad value."""
    pinned = _read_pinned(FOCUS_V1_4_COLUMNS_JSON)
    column_name = pinned[0]["column_name"]
    pinned[0]["level"] = "Bogus"
    mutated = tmp_path / FOCUS_V1_4_COLUMNS_JSON.name
    mutated.write_text(json.dumps(pinned), encoding="utf-8")
    with pytest.raises(ValueError, match=rf"{re.escape(column_name)}.*invalid level 'Bogus'"):
        schema_from_pinned_json(mutated)
