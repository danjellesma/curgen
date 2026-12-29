"""``curgen.cur2_files``: the single place that knows where a run's CUR 2.0 lives."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

import pyarrow as pa
import pyarrow.parquet as pq

from curgen.cur2_files import cur2_parquet_files, read_cur2_table
from curgen.schemas import cur2_schema

if TYPE_CHECKING:
    from pathlib import Path


def _fill(field: pa.Field[pa.DataType], rows: int) -> pa.Array:
    if field.nullable:
        return pa.nulls(rows, type=field.type)
    if pa.types.is_string(field.type):
        return pa.array([""] * rows, type=field.type)
    if pa.types.is_timestamp(field.type):
        return pa.array([datetime(2024, 1, 1)] * rows, type=field.type)
    return pa.array([0.0] * rows, type=field.type)


def _write(path: Path, resource_ids: list[str]) -> None:
    schema = cur2_schema()
    n = len(resource_ids)
    data = {field.name: _fill(field, n) for field in schema}
    data["line_item_resource_id"] = pa.array(resource_ids, type=pa.string())
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.Table.from_pydict(data, schema=schema), path)


def test_missing_cur2_dir_is_empty(tmp_path: Path) -> None:
    assert cur2_parquet_files(tmp_path) == []
    table = read_cur2_table(tmp_path, columns=["line_item_resource_id"])
    assert table.num_rows == 0
    assert table.schema.names == ["line_item_resource_id"]


def test_nested_files_are_found_in_path_order(tmp_path: Path) -> None:
    _write(tmp_path / "cur2" / "b" / "x.parquet", ["b1"])
    _write(tmp_path / "cur2" / "a" / "x.parquet", ["a1", "a2"])
    (tmp_path / "cur2" / "summary.json").write_text("{}")

    files = cur2_parquet_files(tmp_path)

    assert [p.relative_to(tmp_path).as_posix() for p in files] == [
        "cur2/a/x.parquet",
        "cur2/b/x.parquet",
    ]
    assert read_cur2_table(tmp_path).column("line_item_resource_id").to_pylist() == [
        "a1",
        "a2",
        "b1",
    ]


def test_partition_directory_does_not_add_a_column(tmp_path: Path) -> None:
    """A ``KEY=value`` directory must not surface as a hive partition column."""
    _write(tmp_path / "cur2" / "data" / "BILLING_PERIOD=2024-01" / "x.parquet", ["r1"])

    assert read_cur2_table(tmp_path).schema.names == cur2_schema().names
