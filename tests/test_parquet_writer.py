"""Tests for the streaming Parquet writer (``src/curgen/parquet_writer.py``).

Coverage:
- Correctness: round-trips through both streaming paths, exact ``cur2_schema()``
  fidelity (names, order, types, MAP columns), row-group buffering, safe type
  casting, dictionary/compression settings verified via pyarrow parquet metadata.
- Memory ceiling (``slow``): 50M+ rows streamed through ``LazyFrame.sink_parquet()``
  in a fresh subprocess with a bounded Polars worker pool, asserting peak RSS
  (``resource.getrusage`` high-water mark) stays under 2 GiB. The pool
  is bounded (``POLARS_MAX_THREADS=4``) so the ceiling reflects the writer's
  streaming design rather than host core count — the streaming engine's morsel
  memory scales with worker parallelism (at this host's 12-worker default the
  same pipeline peaks around 2.7 GiB). Set ``CURGEN_MEMORY_TEST_ROWS``
  to override the row count; the committed default exercises 50M rows.
"""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import polars as pl
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from curgen.parquet_writer import (
    DEFAULT_ZSTD_LEVEL,
    ParquetTarget,
    ParquetWriteSettings,
    settings_for_compression,
    write_batches,
    write_batches_many,
    write_lazyframe,
    write_parquet,
)
from curgen.schemas import cur2_schema

_MEMORY_CEILING_BYTES = 2 * 1024**3
_MEMORY_TEST_ROWS_DEFAULT = 50_000_000
_MEMORY_TEST_ROWS_ENV = "CURGEN_MEMORY_TEST_ROWS"
_MEMORY_PROBE_THREADS = "4"

_CHILD_PROBE = '''
"""Memory-ceiling probe child: streams N rows via sink_parquet, reports RSS."""
import gc
import resource
import sys
from datetime import UTC, datetime
from pathlib import Path

import polars as pl
import pyarrow as pa
import pyarrow.parquet as pq

from curgen.parquet_writer import ParquetWriteSettings, write_lazyframe
from curgen.schemas import cur2_schema


def peak_rss_bytes() -> int:
    if sys.platform == "darwin":
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    # Linux carries ru_maxrss across fork+exec, so a child spawned by a long
    # pytest run would report the parent's high-water mark. VmHWM belongs to
    # this process's own address space and resets at exec.
    with open("/proc/self/status", encoding="ascii") as status:
        for line in status:
            if line.startswith("VmHWM:"):
                return int(line.split()[1]) * 1024
    raise RuntimeError("VmHWM missing from /proc/self/status")


def memory_test_schema() -> pa.Schema:
    """CUR 2.0-shaped subset selected from the pinned schema (10 str / 4 dbl / 2 ts)."""
    pinned = cur2_schema()
    fields = (
        [field for field in pinned if pa.types.is_string(field.type)][:10]
        + [field for field in pinned if pa.types.is_float64(field.type)][:4]
        + [field for field in pinned if pa.types.is_timestamp(field.type)][:2]
    )
    return pa.schema([pa.field(field.name, field.type, nullable=True) for field in fields])


def expression_for(field: pa.Field, index: int) -> pl.Expr:
    vocabularies = (10_000, 500, 40, 12, 8, 3)
    if pa.types.is_string(field.type):
        vocabulary = vocabularies[index % len(vocabularies)]
        return pl.format(
            "c{}-{}", pl.lit(f"s{index}"), (pl.col("i") % vocabulary).cast(pl.String)
        ).alias(field.name)
    if pa.types.is_float64(field.type):
        return ((pl.col("i") % 9973) * 0.0137 + index).alias(field.name)
    base = pl.lit(datetime(2026, 1, 1, tzinfo=UTC))
    return (base + pl.duration(hours=pl.col("i") % 8760 + index)).alias(field.name)


rows = int(sys.argv[1])
output = Path(sys.argv[2])
schema = memory_test_schema()
frame = (
    pl.select(i=pl.int_range(0, rows, dtype=pl.Int64))
    .lazy()
    .select([expression_for(field, index) for index, field in enumerate(schema)])
)
gc.collect()
baseline = peak_rss_bytes()
write_lazyframe(frame, output, schema=schema, settings=ParquetWriteSettings())
peak = peak_rss_bytes()
written = pq.ParquetFile(output).metadata.num_rows
print(f"RESULT rows={written} baseline_bytes={baseline} peak_bytes={peak}")
'''


def _cur2_table(rows: int) -> pa.Table:
    """Build a small CUR 2.0 table from the pinned schema with every column populated."""
    schema = cur2_schema()
    records: list[dict[str, Any]] = []
    for i in range(rows):
        record: dict[str, Any] = {}
        for field in schema:
            if pa.types.is_map(field.type):
                if field.type.item_type == pa.float64():
                    record[field.name] = [(f"k{j}", float(i) + j) for j in range(2)]
                else:
                    record[field.name] = [(f"k{j}", f"v{i}-{j}") for j in range(2)]
            elif pa.types.is_string(field.type):
                record[field.name] = f"{field.name}-{i % 3}"
            elif pa.types.is_float64(field.type):
                record[field.name] = float(i) + 0.5
            elif pa.types.is_timestamp(field.type):
                record[field.name] = datetime(2026, 1, 1, tzinfo=UTC) + timedelta(hours=i)
            else:
                raise AssertionError(f"unexpected pinned type for {field.name}: {field.type}")
        records.append(record)
    return pa.Table.from_pylist(records, schema=schema)


def _leaf_columns(parquet_path: Path) -> dict[str, pq.ColumnChunkMetaData]:
    """Map leaf column path -> row-group-0 column chunk metadata."""
    metadata = pq.ParquetFile(parquet_path).metadata
    return {
        metadata.row_group(0).column(i).path_in_schema: metadata.row_group(0).column(i)
        for i in range(metadata.num_columns)
    }


def _assert_zstd_and_dictionaries(parquet_path: Path, schema: pa.Schema) -> None:
    """Every column is zstd; every string-typed column chunk is dictionary-encoded."""
    leaves = _leaf_columns(parquet_path)
    for column in leaves.values():
        assert column.compression == "ZSTD", column.path_in_schema
    for field in schema:
        if pa.types.is_string(field.type):
            assert "RLE_DICTIONARY" in leaves[field.name].encodings, field.name


def test_write_batches_round_trips_cur2_schema(tmp_path: Path) -> None:
    """The record-batch path preserves the pinned CUR 2.0 schema exactly, MAP columns included."""
    schema = cur2_schema()
    table = _cur2_table(5)
    path = tmp_path / "cur2.parquet"

    write_batches([table], path, schema, settings=ParquetWriteSettings(row_group_size=2))

    read_back = pq.read_table(path)
    assert read_back.num_rows == 5
    assert read_back.schema.equals(schema, check_metadata=False)
    assert read_back.equals(table, check_metadata=False)
    _assert_zstd_and_dictionaries(path, schema)


def test_write_batches_buffers_batches_into_row_groups(tmp_path: Path) -> None:
    """Small incoming batches accumulate and flush at the configured row-group size."""
    schema = cur2_schema()
    path = tmp_path / "buffered.parquet"
    full = _cur2_table(5)
    batches = [full.slice(i, 1) for i in range(5)]

    write_batches(batches, path, schema, settings=ParquetWriteSettings(row_group_size=2))

    metadata = pq.ParquetFile(path).metadata
    assert metadata.num_rows == 5
    assert [metadata.row_group(i).num_rows for i in range(metadata.num_row_groups)] == [2, 2, 1]


def test_write_batches_empty_iterable_with_schema(tmp_path: Path) -> None:
    """Zero batches produce a valid zero-row file carrying the target schema exactly."""
    schema = cur2_schema()
    path = tmp_path / "empty.parquet"

    write_batches([], path, schema)

    parquet_file = pq.ParquetFile(path)
    assert parquet_file.metadata.num_rows == 0
    assert parquet_file.schema_arrow.equals(schema, check_metadata=False)
    with pytest.raises(ValueError, match="schema is required"):
        write_batches([], tmp_path / "invalid.parquet", None)


def test_write_batches_rejects_mismatched_batches(tmp_path: Path) -> None:
    """Column order/name mismatches and unknown dictionary columns fail loudly."""
    schema = pa.schema([("s", pa.string()), ("d", pa.float64())])
    reversed_table = pa.Table.from_pydict({"d": [1.0], "s": ["a"]})
    path = tmp_path / "mismatch.parquet"

    with pytest.raises(ValueError, match="names must match"):
        write_batches([reversed_table], path, schema)
    with pytest.raises(ValueError, match="not present in target schema"):
        write_batches([], path, schema, settings=ParquetWriteSettings(dictionary_columns=("nope",)))


def test_write_batches_casts_compatible_batch_types(tmp_path: Path) -> None:
    """Polars-originated batches (large_string) are safely cast to the target types."""
    target = pa.schema([("s", pa.string()), ("d", pa.float64())])
    polars_table = pl.DataFrame({"s": ["a", "b"], "d": [1.0, 2.0]}).to_arrow()
    assert polars_table.schema.field("s").type == pa.large_string()
    path = tmp_path / "cast.parquet"

    write_batches([polars_table], path, target)

    read_back = pq.read_table(path)
    assert read_back.schema.equals(target, check_metadata=False)
    assert read_back.to_pylist() == [{"s": "a", "d": 1.0}, {"s": "b", "d": 2.0}]


def test_write_batches_rejects_uncastable_types(tmp_path: Path) -> None:
    """A batch whose values cannot become the target type fails instead of writing nulls."""
    target = pa.schema([("d", pa.float64())])
    with pytest.raises(ValueError):
        write_batches([pa.table({"d": ["not a number"]})], tmp_path / "bad.parquet", target)


def _two_targets(tmp_path: Path) -> dict[str, ParquetTarget]:
    """Two files with different columns, as the two FOCUS versions are."""
    return {
        "narrow": ParquetTarget(tmp_path / "narrow.parquet", pa.schema([("i", pa.int64())])),
        "wide": ParquetTarget(
            tmp_path / "wide.parquet", pa.schema([("i", pa.int64()), ("s", pa.string())])
        ),
    }


def test_write_batches_many_keeps_every_row_in_every_target(tmp_path: Path) -> None:
    """Each target gets all rows in order, whether flushed mid-stream or at the end."""
    targets = _two_targets(tmp_path)
    chunks = [
        {"narrow": pa.table({"i": [i]}), "wide": pa.table({"i": [i], "s": [f"r{i}"]})}
        for i in range(5)
    ]

    write_batches_many(chunks, targets, settings=ParquetWriteSettings(row_group_size=2))

    assert pq.read_table(targets["narrow"].path).to_pylist() == [{"i": i} for i in range(5)]
    assert pq.read_table(targets["wide"].path).to_pylist() == [
        {"i": i, "s": f"r{i}"} for i in range(5)
    ]
    for target in targets.values():
        metadata = pq.ParquetFile(target.path).metadata
        assert [metadata.row_group(i).num_rows for i in range(metadata.num_row_groups)] == [2, 2, 1]


@pytest.mark.parametrize("names", [("narrow",), ("narrow", "wide", "other")])
def test_write_batches_many_rejects_a_chunk_for_the_wrong_targets(
    tmp_path: Path, names: tuple[str, ...]
) -> None:
    """A chunk missing a target would silently drop its rows from that file."""
    chunk = {name: pa.table({"i": [1]}) for name in names}
    with pytest.raises(ValueError, match="do not match the targets"):
        write_batches_many([chunk], _two_targets(tmp_path))


def test_write_batches_dictionary_override(tmp_path: Path) -> None:
    """An explicit dictionary_columns tuple overrides the all-string-columns default."""
    schema = pa.schema([("s1", pa.string()), ("s2", pa.string())])
    table = pa.Table.from_pydict({"s1": ["a", "b"], "s2": ["x", "y"]})
    path = tmp_path / "override.parquet"
    write_batches([table], path, schema, settings=ParquetWriteSettings(dictionary_columns=("s1",)))

    leaves = _leaf_columns(path)
    assert "RLE_DICTIONARY" in leaves["s1"].encodings
    assert "RLE_DICTIONARY" not in leaves["s2"].encodings


@pytest.mark.parametrize("compression", ["uncompressed", "snappy", "zstd"])
def test_write_batches_accepts_every_shared_compression_spelling(
    tmp_path: Path, compression: Any
) -> None:
    """write_batches accepts ParquetCompression values, including Polars' "uncompressed"."""
    schema = pa.schema([("s", pa.string())])
    table = pa.Table.from_pydict({"s": ["a", "b"]})
    path = tmp_path / f"{compression}.parquet"
    settings = ParquetWriteSettings(compression=compression, compression_level=None)

    write_batches([table], path, schema, settings=settings)

    assert pq.read_table(path).equals(table)


def test_write_lazyframe_round_trip_and_settings(tmp_path: Path) -> None:
    """The sink path streams to Parquet with the target schema, zstd, and row-group size."""
    target = pa.schema(
        [
            ("s", pa.string()),
            ("d", pa.float64()),
            ("ts", pa.timestamp("us", tz="UTC")),
        ]
    )
    frame = (
        pl.select(i=pl.int_range(0, 7, dtype=pl.Int64))
        .lazy()
        .select(
            pl.format("r-{}", (pl.col("i") % 3).cast(pl.String)).alias("s"),
            ((pl.col("i") % 5) * 1.5).alias("d"),
            (pl.lit(datetime(2026, 1, 1, tzinfo=UTC)) + pl.duration(hours=pl.col("i"))).alias("ts"),
        )
    )
    path = tmp_path / "sink.parquet"

    write_lazyframe(frame, path, target, settings=ParquetWriteSettings(row_group_size=3))

    read_back = pq.read_table(path)
    expected_polars_schema = pl.Schema(target)
    assert pl.from_arrow(read_back).collect_schema() == expected_polars_schema
    assert read_back.column("s").to_pylist() == ["r-0", "r-1", "r-2", "r-0", "r-1", "r-2", "r-0"]
    assert read_back.column("d").to_pylist() == [0.0, 1.5, 3.0, 4.5, 6.0, 0.0, 1.5]
    expected_ts = [datetime(2026, 1, 1, tzinfo=UTC) + timedelta(hours=i) for i in range(7)]
    assert read_back.column("ts").to_pylist() == expected_ts
    metadata = pq.ParquetFile(path).metadata
    assert [metadata.row_group(i).num_rows for i in range(metadata.num_row_groups)] == [3, 3, 1]
    _assert_zstd_and_dictionaries(path, target)


def test_write_lazyframe_rejects_schema_mismatch(tmp_path: Path) -> None:
    """Name/order mismatches between frame and target schema fail before writing."""
    target = pa.schema([("s", pa.string()), ("d", pa.float64())])
    frame = pl.select(d=pl.lit(1.0), s=pl.lit("a")).lazy()
    path = tmp_path / "mismatch.parquet"

    with pytest.raises(ValueError, match="names must match"):
        write_lazyframe(frame, path, target)


def test_write_lazyframe_writes_map_shaped_columns(tmp_path: Path) -> None:
    """Map-shaped frame columns sink and round-trip their values. The file layout depends on
    the Polars version (Polars 1 stores list<struct<key, value>>, Polars 2 a true MAP), so
    compare values only; the record-batch path is the one that guarantees MAP exactly."""
    target = pa.schema([("s", pa.string()), ("m", pa.map_(pa.string(), pa.string()))])
    frame = pl.DataFrame(
        {"s": ["a", "b"], "m": [[{"key": "k", "value": "v"}], [{"key": "k2", "value": "v2"}]]}
    ).lazy()
    path = tmp_path / "map_shaped.parquet"

    write_lazyframe(frame, path, target)

    read_back = pq.read_table(path)
    assert read_back.column("s").to_pylist() == ["a", "b"]
    entries = [
        [(e["key"], e["value"]) if isinstance(e, dict) else tuple(e) for e in row]
        for row in read_back.column("m").to_pylist()
    ]
    assert entries == [[("k", "v")], [("k2", "v2")]]


def test_write_parquet_dispatches_on_source_type(tmp_path: Path) -> None:
    """LazyFrames, bare tables and batch iterables all route through a working path."""
    schema = pa.schema([("s", pa.string()), ("d", pa.float64())])
    table = pa.Table.from_pydict({"s": ["a", "b", "c"], "d": [1.0, 2.0, 3.0]}, schema=schema)
    lazy = pl.from_arrow(table).lazy()
    generator = iter([table.slice(0, 2), table.slice(2, 1)])

    for name, source in (("lazy", lazy), ("table", table), ("gen", generator)):
        path = tmp_path / f"{name}.parquet"
        write_parquet(source, path, schema)
        read_back = pq.read_table(path)
        assert read_back.num_rows == 3
        if name == "lazy":
            # The sink path preserves Polars dtypes; arrow-type exactness is the
            # record-batch path's guarantee (large_string on read-back is expected).
            assert pl.from_arrow(read_back).collect_schema() == pl.Schema(schema)
        else:
            assert read_back.schema.equals(schema, check_metadata=False)


def test_settings_validate_inputs() -> None:
    """Invalid row-group sizes and out-of-range zstd levels are rejected."""
    with pytest.raises(ValueError, match="row_group_size"):
        ParquetWriteSettings(row_group_size=0)
    with pytest.raises(ValueError, match="compression_level"):
        ParquetWriteSettings(compression_level=23)
    with pytest.raises(ValueError, match="compression_level"):
        ParquetWriteSettings(compression_level=0)
    assert ParquetWriteSettings(compression_level=None).compression_level is None


@pytest.mark.parametrize("compression", ["snappy", "uncompressed"])
def test_settings_reject_level_for_level_less_codec(compression: str) -> None:
    """A level for a codec that has none fails here, not mid-write in pyarrow."""
    with pytest.raises(ValueError, match=compression):
        ParquetWriteSettings(compression=compression)  # type: ignore[arg-type]
    no_level = ParquetWriteSettings(
        compression=compression,  # type: ignore[arg-type]
        compression_level=None,
    )
    assert no_level.compression_level is None


def test_settings_for_compression_picks_the_level() -> None:
    """zstd keeps the benchmark level; level-less codecs carry none."""
    assert settings_for_compression("snappy").compression == "snappy"
    assert settings_for_compression("snappy").compression_level is None
    assert settings_for_compression("zstd").compression_level == DEFAULT_ZSTD_LEVEL
    assert settings_for_compression("uncompressed").compression_level is None


def test_write_batches_snappy_compresses_and_round_trips(tmp_path: Path) -> None:
    """A snappy write records SNAPPY in the metadata and reads back unchanged."""
    schema = cur2_schema()
    table = _cur2_table(5)
    path = tmp_path / "snappy.parquet"

    write_batches([table], path, schema, settings=settings_for_compression("snappy"))

    for column in _leaf_columns(path).values():
        assert column.compression == "SNAPPY", column.path_in_schema
    assert pq.read_table(path).equals(table, check_metadata=False)


@pytest.mark.slow
def test_memory_ceiling_50m_rows(tmp_path: Path) -> None:
    """Peak RSS stays under 2 GiB streaming 50M+ rows through sink_parquet.

    Runs the probe in a fresh subprocess so ru_maxrss measures exactly this
    workload, with POLARS_MAX_THREADS bounded so the ceiling reflects the
    streaming design rather than host parallelism. The committed default
    exercises 50M rows; set CURGEN_MEMORY_TEST_ROWS to override.
    """
    rows = int(os.environ.get(_MEMORY_TEST_ROWS_ENV, str(_MEMORY_TEST_ROWS_DEFAULT)))
    output = tmp_path / "memory_ceiling.parquet"
    probe = tmp_path / "memory_probe_child.py"
    probe.write_text(_CHILD_PROBE, encoding="utf-8")
    env = dict(os.environ)
    env["POLARS_MAX_THREADS"] = _MEMORY_PROBE_THREADS

    completed = subprocess.run(
        [sys.executable, str(probe), str(rows), str(output)],
        capture_output=True,
        text=True,
        env=env,
        timeout=240,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    result_line = next(line for line in completed.stdout.splitlines() if line.startswith("RESULT "))
    fields = dict(part.split("=", 1) for part in result_line.split()[1:])
    written = int(fields["rows"])
    baseline = int(fields["baseline_bytes"])
    peak = int(fields["peak_bytes"])
    if _MEMORY_TEST_ROWS_ENV not in os.environ:
        assert written >= 50_000_000
    assert written == rows
    assert peak - baseline < _MEMORY_CEILING_BYTES, (
        f"streaming delta peaked at {(peak - baseline) / 2**30:.2f} GiB for {written} rows"
    )
    assert peak < _MEMORY_CEILING_BYTES, (
        f"absolute peak RSS {peak / 2**30:.2f} GiB exceeded the 2 GiB ceiling for {written} rows"
    )
