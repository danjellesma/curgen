"""pyarrow schemas for CUR 2.0 and FOCUS (v1.2 / v1.4 / v1.5), generated from the pinned columns.

The column
dictionaries pinned in ``schemas/*.json`` are the authoritative spec.
Every column name handled here is read from those files at load time — no
column name appears as a literal in this module. Renderers query the built
``pa.Schema`` by name and use the in-scope helpers to decide which columns to
populate; out-of-scope columns remain in the schema (CUR 2.0 consumers expect
the full data dictionary) but may be left null.

FOCUS records additionally carry the specification's requirement level
(``Mandatory``, ``Conditional``, ``Recommended`` or ``Optional``) in an optional
``level`` key. It is metadata only — it does not affect the built schema — and it
is optional so that ``schemas/cur2_columns.json``, which has no such notion, stays
valid without it.

Pinned ``type`` strings map explicitly and totally to pyarrow types; any
unmapped string raises :class:`UnknownColumnTypeError` rather than silently
defaulting:

=============================  =========================================
Pinned type string             pyarrow type
=============================  =========================================
``string`` / ``String``        ``pa.string()``
``double``                     ``pa.float64()``
``timestamp``                  ``pa.timestamp("us")``
``mapmap<string, string>``     ``pa.map_(pa.string(), pa.string())``
``mapmap<string, double>``     ``pa.map_(pa.string(), pa.float64())``
``Decimal``                    ``pa.decimal128(20, 10)``
``JSON``                       ``pa.string()``
``Date/Time``                  ``pa.timestamp("us", tz="UTC")``
``timestamp_milliseconds``     ``pa.timestamp("ms", tz="UTC")``
``map <string, string>``       ``pa.map_(pa.string(), pa.string())``
``map <string, double>``       ``pa.map_(pa.string(), pa.float64())``
=============================  =========================================

Rationale:

- CUR 2.0 data exports spell map columns as ``mapmap<...>`` (the AWS data
  dictionary prefixes the map marker onto the value type). Every pinned
  map column with string values must round-trip as ``MAP<string, string>``;
  their conformance is pinned by ``tests/test_schema_conformance.py``.
  ``mapmap<string, double>`` occurs once, on an out-of-scope column whose
  prose describes heterogeneous values; the pinned type wins per D-B.
- ``timestamp`` is CUR 2.0's type string only: CUR 2.0 writes Parquet
  ``INT64`` microsecond timestamps without a timezone annotation, holding the
  UTC wall-clock value. FOCUS's ``Date/Time`` and ``timestamp_milliseconds``
  columns keep the UTC timezone.
- FOCUS v1.2 is pinned from AWS's ``FOCUS_1_2_AWS`` export table rather than the
  specification (see :mod:`curgen.focus_aws`), so its type strings are AWS's own.
- FOCUS leaves ``Decimal`` precision to the data generator; the repo money
  convention is ``decimal128(20, 10)``.
- FOCUS ``JSON`` columns carry structured payloads as UTF-8 text; Parquet has
  no native JSON physical type and text round-trips losslessly.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

import pyarrow as pa

from curgen import data

# Re-exported from curgen.data so there is one resolution strategy for all bundled
# data. Kept module-level under their original names for existing importers.
CUR2_COLUMNS_JSON = data.CUR2_COLUMNS_JSON
FOCUS_V1_2_COLUMNS_JSON = data.FOCUS_V1_2_COLUMNS_JSON
FOCUS_V1_4_COLUMNS_JSON = data.FOCUS_V1_4_COLUMNS_JSON
FOCUS_V1_5_COLUMNS_JSON = data.FOCUS_V1_5_COLUMNS_JSON

#: Pinned FOCUS columns files, keyed by spec version, in canonical order.
FOCUS_COLUMNS_JSON: dict[str, Path] = {
    "1.2": FOCUS_V1_2_COLUMNS_JSON,
    "1.4": FOCUS_V1_4_COLUMNS_JSON,
    "1.5": FOCUS_V1_5_COLUMNS_JSON,
}

#: FOCUS spec versions this package can emit, in canonical order.
SUPPORTED_FOCUS_VERSIONS: tuple[str, ...] = tuple(FOCUS_COLUMNS_JSON)

#: The FOCUS version emitted unless a scenario or CLI flag selects another.
LATEST_FOCUS_VERSION = "1.5"

_REQUIRED_KEYS: tuple[str, ...] = (
    "column_name",
    "type",
    "nullable",
    "in_scope",
    "group",
    "description",
)

_PINNED_TYPE_MAP: dict[str, pa.DataType] = {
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


class UnknownColumnTypeError(ValueError):
    """Raised when a pinned column's ``type`` string has no pyarrow mapping."""


#: Requirement levels a pinned record may declare in its optional ``level`` key.
COLUMN_LEVELS: frozenset[str] = frozenset({"Mandatory", "Conditional", "Recommended", "Optional"})


@dataclass(frozen=True)
class PinnedColumn:
    """One pinned column record from a ``schemas/*_columns.json`` file."""

    name: str
    type: str
    nullable: bool
    in_scope: bool
    group: str
    description: str
    level: str | None = None


def _parse_columns(raw: Any) -> tuple[PinnedColumn, ...]:
    """Validate a parsed pinned-columns JSON document.

    Args:
        raw: The ``json.loads`` result of a pinned columns file.

    Returns:
        One :class:`PinnedColumn` per record, in file order.

    Raises:
        ValueError: If the document shape or any record is malformed.
    """
    if not isinstance(raw, list):
        raise ValueError(f"Pinned columns file must be a JSON array, got {type(raw).__name__}")
    columns: list[PinnedColumn] = []
    seen: set[str] = set()
    for index, entry in enumerate(raw):
        if not isinstance(entry, dict):
            raise ValueError(
                f"Pinned column #{index} must be a JSON object, got {type(entry).__name__}"
            )
        missing = [key for key in _REQUIRED_KEYS if key not in entry]
        if missing:
            raise ValueError(f"Pinned column #{index} is missing keys: {missing}")
        name = entry["column_name"]
        if not isinstance(name, str) or not name:
            raise ValueError(f"Pinned column #{index} has an empty or non-string column_name")
        if name in seen:
            raise ValueError(f"Duplicate pinned column name: {name!r}")
        seen.add(name)
        for key in ("type", "group", "description"):
            if not isinstance(entry[key], str):
                raise ValueError(f"Pinned column {name!r} has a non-string {key!r}")
        for key in ("nullable", "in_scope"):
            if not isinstance(entry[key], bool):
                raise ValueError(f"Pinned column {name!r} has a non-boolean {key!r}")
        level = entry.get("level")
        if level is not None:
            if not isinstance(level, str):
                raise ValueError(f"Pinned column {name!r} has a non-string 'level'")
            if level not in COLUMN_LEVELS:
                raise ValueError(
                    f"Pinned column {name!r} has invalid level {level!r}; "
                    f"expected one of {sorted(COLUMN_LEVELS)}"
                )
        columns.append(
            PinnedColumn(
                name=name,
                type=entry["type"],
                nullable=entry["nullable"],
                in_scope=entry["in_scope"],
                group=entry["group"],
                description=entry["description"],
                level=level,
            )
        )
    return tuple(columns)


@cache
def _load_columns(path: Path) -> tuple[PinnedColumn, ...]:
    """Load and validate a pinned columns file, cached per resolved path."""
    return _parse_columns(json.loads(path.read_text(encoding="utf-8")))


def _build_schema(columns: tuple[PinnedColumn, ...]) -> pa.Schema:
    """Build a pyarrow schema from pinned columns, preserving pinned order.

    Raises:
        UnknownColumnTypeError: If a column's type string is unmapped.
    """
    fields: list[pa.Field[pa.DataType]] = []
    for column in columns:
        try:
            arrow_type = _PINNED_TYPE_MAP[column.type]
        except KeyError:
            raise UnknownColumnTypeError(
                f"Unknown pinned column type {column.type!r} for column "
                f"{column.name!r}; known types: {sorted(_PINNED_TYPE_MAP)}"
            ) from None
        fields.append(pa.field(column.name, arrow_type, nullable=column.nullable))
    return pa.schema(fields)


@cache
def _schema_for(path: Path) -> pa.Schema:
    """Cached schema per resolved pinned-columns path."""
    return _build_schema(_load_columns(path))


@cache
def _in_scope_for(path: Path) -> tuple[str, ...]:
    """Cached in-scope column names per resolved pinned-columns path."""
    return tuple(column.name for column in _load_columns(path) if column.in_scope)


@cache
def _levels_for(path: Path) -> tuple[tuple[str, str], ...]:
    """Cached ``(column_name, level)`` pairs per resolved pinned-columns path.

    Columns whose record carries no ``level`` key are omitted.
    """
    pairs: list[tuple[str, str]] = []
    for column in _load_columns(path):
        if column.level is not None:
            pairs.append((column.name, column.level))
    return tuple(pairs)


def schema_from_pinned_json(path: str | Path) -> pa.Schema:
    """Build a pyarrow schema from any pinned columns JSON file.

    Args:
        path: Path to a ``schemas/*_columns.json`` file.

    Returns:
        A schema with one field per pinned record, in pinned order, including
        out-of-scope columns.
    """
    return _schema_for(Path(path).resolve())


def in_scope_columns(path: str | Path) -> tuple[str, ...]:
    """Return the names of columns marked ``in_scope`` in a pinned JSON file.

    Args:
        path: Path to a ``schemas/*_columns.json`` file.

    Returns:
        In-scope column names in pinned order. Renderers populate exactly
        these; the schema still carries every pinned column.
    """
    return _in_scope_for(Path(path).resolve())


def cur2_schema() -> pa.Schema:
    """Return the full CUR 2.0 schema built from ``schemas/cur2_columns.json``.

    Returns:
        One field per pinned CUR 2.0 column, in pinned order, including
        out-of-scope columns.
    """
    return _schema_for(CUR2_COLUMNS_JSON.resolve())


def _focus_columns_json(version: str) -> Path:
    """Return the pinned columns file for a FOCUS spec version.

    Raises:
        ValueError: If ``version`` is not a supported FOCUS version.
    """
    try:
        return FOCUS_COLUMNS_JSON[version]
    except KeyError:
        raise ValueError(
            f"Unknown FOCUS version {version!r}; supported versions: "
            f"{', '.join(SUPPORTED_FOCUS_VERSIONS)}"
        ) from None


def focus_schema(version: str = LATEST_FOCUS_VERSION) -> pa.Schema:
    """Return a FOCUS schema built from that version's pinned columns file.

    Args:
        version: FOCUS spec version, one of :data:`SUPPORTED_FOCUS_VERSIONS`.
            Defaults to :data:`LATEST_FOCUS_VERSION`.

    Returns:
        One field per pinned column for that version, in pinned order.

    Raises:
        ValueError: If ``version`` is not a supported FOCUS version.
    """
    return _schema_for(_focus_columns_json(version).resolve())


def cur2_in_scope_columns() -> tuple[str, ...]:
    """Return the in-scope CUR 2.0 column names in pinned order.

    Returns:
        Names of CUR 2.0 columns renderers are expected to populate.
    """
    return _in_scope_for(CUR2_COLUMNS_JSON.resolve())


def focus_in_scope_columns(version: str = LATEST_FOCUS_VERSION) -> tuple[str, ...]:
    """Return the in-scope FOCUS column names for a spec version, in pinned order.

    Args:
        version: FOCUS spec version, one of :data:`SUPPORTED_FOCUS_VERSIONS`.
            Defaults to :data:`LATEST_FOCUS_VERSION`.

    Returns:
        Names of FOCUS columns renderers are expected to populate.

    Raises:
        ValueError: If ``version`` is not a supported FOCUS version.
    """
    return _in_scope_for(_focus_columns_json(version).resolve())


def column_levels(path: str | Path) -> dict[str, str]:
    """Return ``column_name -> requirement level`` for a pinned JSON file.

    Only columns whose record declares the optional ``level`` key appear in the
    mapping, so files without requirement levels (CUR 2.0) yield an empty dict.

    Args:
        path: Path to a ``schemas/*_columns.json`` file.

    Returns:
        A mapping from column name to one of :data:`COLUMN_LEVELS`.
    """
    return dict(_levels_for(Path(path).resolve()))


def focus_levels(version: str = LATEST_FOCUS_VERSION) -> dict[str, str]:
    """Return ``column_name -> FOCUS requirement level`` for a spec version.

    Cached through :func:`_levels_for`; the returned dict is a fresh copy, so
    callers cannot corrupt the cache.

    Args:
        version: FOCUS spec version, one of :data:`SUPPORTED_FOCUS_VERSIONS`.
            Defaults to :data:`LATEST_FOCUS_VERSION`.

    Returns:
        A mapping from FOCUS column name to one of :data:`COLUMN_LEVELS`.

    Raises:
        ValueError: If ``version`` is not a supported FOCUS version.
    """
    return column_levels(_focus_columns_json(version))
