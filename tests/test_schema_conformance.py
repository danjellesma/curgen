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
from datetime import datetime
from pathlib import Path
from typing import Any

import pyarrow as pa  # type: ignore[import-untyped]
import pyarrow.parquet as pq  # type: ignore[import-untyped]
import pytest

from curgen.schemas import (
    CUR2_COLUMNS_JSON,
    FOCUS_V1_2_COLUMNS_JSON,
    FOCUS_V1_4_COLUMNS_JSON,
    FOCUS_V1_5_COLUMNS_JSON,
    UnknownColumnTypeError,
    column_levels,
    cur2_in_scope_columns,
    cur2_schema,
    focus_in_scope_columns,
    focus_levels,
    focus_schema,
    in_scope_columns,
    schema_from_pinned_json,
)

FOCUS_SCHEMA_CASES = (
    pytest.param(lambda: focus_schema("1.2"), FOCUS_V1_2_COLUMNS_JSON, id="focus-1.2"),
    pytest.param(lambda: focus_schema("1.4"), FOCUS_V1_4_COLUMNS_JSON, id="focus-1.4"),
    pytest.param(lambda: focus_schema("1.5"), FOCUS_V1_5_COLUMNS_JSON, id="focus-1.5"),
)

EXPECTED_TYPES: dict[str, pa.DataType] = {
    "string": pa.string(),
    "double": pa.float64(),
    "timestamp": pa.timestamp("us"),
    "mapmap<string, string>": pa.map_(pa.string(), pa.string()),
    "mapmap<string, double>": pa.map_(pa.string(), pa.float64()),
    "String": pa.string(),
    "Decimal": pa.decimal128(20, 10),
    "JSON": pa.string(),
    "Date/Time": pa.timestamp("us", tz="UTC"),
    "timestamp_milliseconds": pa.timestamp("ms", tz="UTC"),
    "map <string, string>": pa.map_(pa.string(), pa.string()),
    "map <string, double>": pa.map_(pa.string(), pa.float64()),
}


def _read_pinned(path: Path) -> list[dict[str, Any]]:
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    ("schema_fn", "json_path"),
    [
        pytest.param(cur2_schema, CUR2_COLUMNS_JSON, id="cur2"),
        *FOCUS_SCHEMA_CASES,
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
        (lambda: focus_in_scope_columns("1.2"), FOCUS_V1_2_COLUMNS_JSON),
        (lambda: focus_in_scope_columns("1.4"), FOCUS_V1_4_COLUMNS_JSON),
        (lambda: focus_in_scope_columns("1.5"), FOCUS_V1_5_COLUMNS_JSON),
    ):
        pinned = _read_pinned(json_path)
        expected = tuple(column["column_name"] for column in pinned if column["in_scope"])
        assert in_scope_fn() == expected
        assert in_scope_columns(json_path) == expected


@pytest.mark.parametrize(
    ("json_path", "column_index"),
    [
        pytest.param(CUR2_COLUMNS_JSON, 0, id="cur2"),
        pytest.param(FOCUS_V1_2_COLUMNS_JSON, 0, id="focus-1.2"),
        pytest.param(FOCUS_V1_4_COLUMNS_JSON, 0, id="focus-1.4"),
        pytest.param(FOCUS_V1_5_COLUMNS_JSON, 0, id="focus-1.5"),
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
        elif not field.nullable:
            if pa.types.is_string(field.type):
                row[field.name] = ""
            elif pa.types.is_timestamp(field.type):
                row[field.name] = datetime(2024, 1, 1)
            else:
                row[field.name] = 0.0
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


def test_focus_v1_5_is_v1_4_plus_four_conditional_columns() -> None:
    """1.5 only adds the four pinned Conditional columns, all null and out of scope."""
    base = {column["column_name"]: column for column in _read_pinned(FOCUS_V1_4_COLUMNS_JSON)}
    added = {column["column_name"]: column for column in _read_pinned(FOCUS_V1_5_COLUMNS_JSON)}
    new_names = set(added) - set(base)
    assert new_names == {
        "AllocatedServiceName",
        "CredentialId",
        "PrincipalId",
        "RequesterDetails",
    }
    assert set(base) <= set(added)
    for name, column in base.items():
        assert added[name] == column, f"{name} changed between FOCUS v1.4 and v1.5"
    for name in new_names:
        assert added[name]["nullable"] is True
        assert added[name]["in_scope"] is (name == "AllocatedServiceName")
        assert added[name]["level"] == "Conditional"
        assert added[name]["group"] == "Dimension"
        assert added[name]["type"] in {"String", "JSON"}
    assert len(focus_schema("1.4")) == 65
    assert len(focus_schema("1.5")) == 69
    assert set(focus_schema("1.5").names) == set(focus_schema("1.4").names) | new_names
    assert len(focus_schema("1.5")) == len(focus_schema("1.4")) + 4


def test_focus_v1_2_is_the_aws_export_table() -> None:
    """1.2 has AWS's three columns and types, and none of the columns added later."""
    aws = focus_schema("1.2")
    newer = set(focus_schema("1.4").names)
    assert len(aws) == 60
    assert set(aws.names) - newer == {
        "ProviderName",
        "PublisherName",
        "x_Discounts",
        "x_Operation",
        "x_ServiceCode",
    }
    assert newer - set(aws.names) == {
        "AllocatedMethodDetails",
        "AllocatedMethodId",
        "AllocatedResourceId",
        "AllocatedResourceName",
        "AllocatedTags",
        "CommitmentProgramEligibilityDetails",
        "ContractApplied",
        "HostProviderName",
        "InvoiceDetailId",
        "ServiceProviderName",
    }
    assert not any(pa.types.is_decimal(field.type) for field in aws)


def test_focus_v1_2_levels_cover_every_specification_column() -> None:
    """AWS's own columns have no requirement level; every other column has one."""
    assert set(focus_schema("1.2").names) - set(focus_levels("1.2")) == {
        "x_Discounts",
        "x_Operation",
        "x_ServiceCode",
    }


def test_focus_schema_rejects_unknown_version() -> None:
    """An unknown FOCUS version fails loudly and names the supported versions."""
    with pytest.raises(ValueError, match="supported versions: 1.2, 1.4, 1.5"):
        focus_schema("9.9")
    with pytest.raises(ValueError, match="supported versions: 1.2, 1.4, 1.5"):
        focus_in_scope_columns("9.9")


FOCUS_LEVEL_COUNTS = {"Mandatory": 21, "Conditional": 40, "Recommended": 4, "Optional": 0}
FOCUS_V1_5_LEVEL_COUNTS = {"Mandatory": 21, "Conditional": 44, "Recommended": 4, "Optional": 0}


@pytest.mark.parametrize(
    ("json_path", "expected_counts"),
    [
        pytest.param(FOCUS_V1_4_COLUMNS_JSON, FOCUS_LEVEL_COUNTS, id="focus-1.4"),
        pytest.param(FOCUS_V1_5_COLUMNS_JSON, FOCUS_V1_5_LEVEL_COUNTS, id="focus-1.5"),
    ],
)
def test_focus_levels_cover_every_column_with_expected_counts(
    json_path: Path, expected_counts: dict[str, int]
) -> None:
    """Every FOCUS record declares a valid level, in the pinned per-version proportions."""
    pinned = _read_pinned(json_path)
    counts = dict.fromkeys(expected_counts, 0)
    for column in pinned:
        level = column.get("level")
        assert level in expected_counts, f"{column['column_name']!r} has invalid level {level!r}"
        counts[str(level)] += 1
    assert counts == expected_counts


@pytest.mark.parametrize(
    ("json_path", "version"),
    [
        pytest.param(FOCUS_V1_4_COLUMNS_JSON, "1.4", id="focus-1.4"),
        pytest.param(FOCUS_V1_5_COLUMNS_JSON, "1.5", id="focus-1.5"),
    ],
)
def test_focus_levels_helper_matches_pinned_json(json_path: Path, version: str) -> None:
    """``focus_levels(version)`` returns exactly the pinned mapping, in pinned order."""
    pinned = _read_pinned(json_path)
    expected = {column["column_name"]: column["level"] for column in pinned}
    levels = focus_levels(version)
    assert levels == expected
    assert list(levels) == [column["column_name"] for column in pinned]
    # The helper hands back a copy, so a caller cannot corrupt the cache.
    levels["BilledCost"] = "Optional"
    assert focus_levels(version) == expected


def test_cur2_records_have_no_level() -> None:
    """The optional ``level`` field did not leak into CUR 2.0 pinned data."""
    pinned = _read_pinned(CUR2_COLUMNS_JSON)
    assert all("level" not in column for column in pinned)
    assert column_levels(CUR2_COLUMNS_JSON) == {}
    assert focus_levels("1.5")


def test_invalid_level_raises_clear_error(tmp_path: Path) -> None:
    """An unrecognised level fails loudly, naming the column and the bad value."""
    pinned = _read_pinned(FOCUS_V1_5_COLUMNS_JSON)
    column_name = pinned[0]["column_name"]
    pinned[0]["level"] = "Bogus"
    mutated = tmp_path / FOCUS_V1_5_COLUMNS_JSON.name
    mutated.write_text(json.dumps(pinned), encoding="utf-8")
    with pytest.raises(ValueError, match=rf"{re.escape(column_name)}.*invalid level 'Bogus'"):
        schema_from_pinned_json(mutated)
