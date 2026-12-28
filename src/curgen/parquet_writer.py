"""Schema-driven streaming Parquet writer with bounded memory.

Streams a Polars
:class:`~polars.LazyFrame` or an iterator of pyarrow record batches/tables to
Parquet without ever materializing the full dataset, under the
requirement of **< 2 GB peak RSS at 50M+ rows**.

Two streaming paths share one :class:`ParquetWriteSettings`:

1. **LazyFrame path** (:func:`write_lazyframe`) — delegates to
   ``LazyFrame.sink_parquet()`` with the tuned write settings. The Polars
   streaming engine spills nothing and holds only bounded morsels, so memory
   is independent of row count. Note that Polars has no MAP logical dtype: a
   ``MAP<string, string>`` target column is written as a
   ``list<struct<key, value>>``. Callers that need byte-exact schema fidelity
   (e.g. CUR 2.0 map columns validated by ``tests/test_schema_conformance.py``)
   must use the record-batch path.
2. **Record-batch path** (:func:`write_batches`) — batches are coerced to the
   target ``pa.Schema`` (names and order must match exactly; types are safely
   cast when they differ), buffered until ``row_group_size`` rows are
   pending, and handed to ``pyarrow.parquet.ParquetWriter``. This preserves
   the target schema exactly — including MAP logical types and nullability —
   and applies per-column dictionary encoding. Memory is bounded by
   ``row_group_size`` rows plus the largest incoming batch.

Tuned write settings (each chosen by benchmark):

- **Compression**: zstd. The level is benchmark-chosen
  (:data:`DEFAULT_ZSTD_LEVEL`), not the library default.
  :func:`settings_for_compression` builds matching settings for any other
  codec a caller selects (no level for snappy/lz4/uncompressed, library
  default for gzip/brotli).
- **Row-group size**: explicit (:data:`DEFAULT_ROW_GROUP_SIZE`). Larger row
  groups amortize per-group metadata and make whole-group column scans faster
  for DuckDB/Athena; smaller ones bound writer-side memory tighter and allow
  finer row-level pruning. The chosen value trades write throughput and
  writer memory against scan speed for the DuckDB reconciliation queries and
  ``curgen query``.
- **Dictionary encoding**: enabled on the string-typed columns of the target
  schema (see :class:`ParquetWriteSettings`) — resource-id and
  usage-type-like columns repeat heavily per row in CUR-shaped data and
  compress to a small fraction of plain encoding. pyarrow falls back to plain
  encoding per chunk when a dictionary would exceed the page-size limit, so
  near-unique columns are not pessimized. ``dictionary_columns`` narrows this
  to an explicit set; the Polars path enables dictionaries on string columns
  automatically (it has no per-column override).

Column names are never literal here: everything is taken from the caller's
target schema (e.g. :func:`curgen.schemas.cur2_schema`).
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from itertools import chain
from pathlib import Path
from typing import Literal

import polars as pl
import pyarrow as pa
import pyarrow.parquet as pq

__all__ = [
    "DEFAULT_COMPRESSION",
    "DEFAULT_ROW_GROUP_SIZE",
    "DEFAULT_ZSTD_LEVEL",
    "ParquetCompression",
    "ParquetTarget",
    "ParquetWriteSettings",
    "settings_for_compression",
    "write_batches",
    "write_batches_many",
    "write_lazyframe",
    "write_parquet",
]

#: Compression codecs accepted by both streaming paths, spelled the way
#: Polars' ``sink_parquet`` wants them. pyarrow's ``ParquetWriter`` accepts
#: the same codec set but spells no-compression "none", not "uncompressed",
#: and rejects "uncompressed" outright -- :func:`_pyarrow_compression`
#: translates for the record-batch (pyarrow) path.
ParquetCompression = Literal["lz4", "uncompressed", "snappy", "gzip", "brotli", "zstd"]

#: pyarrow's spelling of :data:`ParquetCompression` (only "none" differs).
_PyarrowCompression = Literal["lz4", "none", "snappy", "gzip", "brotli", "zstd"]

#: Compression codec for every written file.
DEFAULT_COMPRESSION: ParquetCompression = "zstd"

#: Benchmark-chosen zstd compression level (library default is 3). Higher
#: levels shrink files and DuckDB scan I/O at near-linear write-cost growth;
#: 7 sits at the knee of the size-vs-write-time curve measured in the write-settings
#: write-settings benchmark.
DEFAULT_ZSTD_LEVEL: int = 7

#: Benchmark-chosen row-group size in rows (DuckDB scans and ``curgen query``
#: reads consume these files). Bounds writer-side buffering in the
#: record-batch path to roughly this many rows per pending flush.
DEFAULT_ROW_GROUP_SIZE: int = 262_144

_ZSTD_MIN_LEVEL: int = 1
_ZSTD_MAX_LEVEL: int = 22

#: Codecs whose writer APIs accept a ``compression_level``. The others
#: (snappy, lz4, uncompressed) reject one outright, so
#: :class:`ParquetWriteSettings` refuses to carry a level for them.
_LEVELED_CODECS: frozenset[ParquetCompression] = frozenset({"zstd", "gzip", "brotli"})


@dataclass(frozen=True)
class ParquetWriteSettings:
    """Tuned write settings shared by both streaming paths.

    Attributes:
        compression: Parquet compression codec. Defaults to zstd per the
            benchmark.
        compression_level: Codec compression level. ``None`` lets the writing
            library choose; the default is the benchmark-chosen zstd level.
        row_group_size: Target row-group size in rows. Also bounds how many
            rows the record-batch path buffers before flushing a row group.
        dictionary_columns: Explicit columns to dictionary-encode. ``None``
            (default) means "every string-typed top-level column of the
            target schema", which covers the heavily repeating resource-id /
            usage-type-like CUR columns without naming them here.

    Raises:
        ValueError: If constructed with a non-positive ``row_group_size``, an
            out-of-range zstd ``compression_level``, or a
            ``compression_level`` for a codec that does not support levels
            (snappy, lz4 and uncompressed).
    """

    compression: ParquetCompression = DEFAULT_COMPRESSION
    compression_level: int | None = DEFAULT_ZSTD_LEVEL
    row_group_size: int = DEFAULT_ROW_GROUP_SIZE
    dictionary_columns: tuple[str, ...] | None = None

    def __post_init__(self) -> None:
        if self.row_group_size <= 0:
            raise ValueError(f"row_group_size must be positive, got {self.row_group_size}")
        if self.compression_level is not None and self.compression not in _LEVELED_CODECS:
            raise ValueError(
                f"compression codec {self.compression!r} does not support "
                f"compression_level; set compression_level=None"
            )
        if self.compression == "zstd" and self.compression_level is not None:
            level = self.compression_level
            if not _ZSTD_MIN_LEVEL <= level <= _ZSTD_MAX_LEVEL:
                raise ValueError(
                    f"zstd compression_level must be in "
                    f"[{_ZSTD_MIN_LEVEL}, {_ZSTD_MAX_LEVEL}], got {level}"
                )


def settings_for_compression(compression: ParquetCompression) -> ParquetWriteSettings:
    """Build write settings for a caller-chosen Parquet codec.

    zstd-7 is the benchmark-chosen level (see ``docs/benchmarks.md``); the
    other codecs that accept a level (gzip, brotli) are left at the library
    default, and snappy/lz4/uncompressed take none.

    Args:
        compression: The Parquet codec to write with.

    Returns:
        Settings carrying ``compression`` and the level appropriate to it.
    """
    return ParquetWriteSettings(
        compression=compression,
        compression_level=DEFAULT_ZSTD_LEVEL if compression == "zstd" else None,
    )


def _pyarrow_compression(compression: ParquetCompression) -> _PyarrowCompression:
    """Translate a :data:`ParquetCompression` value to pyarrow's spelling.

    Both libraries pin the same codec set but disagree on "no compression":
    Polars wants "uncompressed", pyarrow's ``ParquetWriter`` wants "none"
    and raises ``ArrowInvalid: Unsupported compression`` on "uncompressed".
    This is the one place :func:`write_batches` talks to pyarrow directly.
    """
    if compression == "uncompressed":
        return "none"
    return compression


def _open_writer(path: Path, schema: pa.Schema, settings: ParquetWriteSettings) -> pq.ParquetWriter:
    """Open a pyarrow Parquet writer with the shared tuning settings."""
    return pq.ParquetWriter(
        path,
        schema,
        compression=_pyarrow_compression(settings.compression),
        compression_level=settings.compression_level,
        # pyarrow-stubs types use_dictionary as bool only; pyarrow itself
        # accepts a column-name list to dictionary-encode a subset (used
        # and tested here via _resolve_dictionary_columns).
        use_dictionary=_resolve_dictionary_columns(settings, schema),  # type: ignore[arg-type]
        version="2.6",
        write_statistics=True,
    )


@dataclass(frozen=True)
class ParquetTarget:
    """One output file of a multi-target write.

    Attributes:
        path: Destination Parquet file path.
        schema: Exact target schema for this file.
    """

    path: Path
    schema: pa.Schema


def _resolve_dictionary_columns(settings: ParquetWriteSettings, schema: pa.Schema) -> list[str]:
    """Resolve the ``use_dictionary`` column list for the record-batch path.

    Args:
        settings: Write settings; ``dictionary_columns`` overrides the default.
        schema: Target schema supplying the default (all string-typed columns).

    Returns:
        Column names pyarrow should dictionary-encode.

    Raises:
        ValueError: If an explicit ``dictionary_columns`` entry is not a
            top-level column of ``schema``.
    """
    if settings.dictionary_columns is not None:
        known = set(schema.names)
        unknown = [name for name in settings.dictionary_columns if name not in known]
        if unknown:
            raise ValueError(
                f"dictionary_columns not present in target schema: {unknown}; "
                f"known columns: {schema.names}"
            )
        return list(settings.dictionary_columns)
    return [field.name for field in schema if pa.types.is_string(field.type)]


def _coerce_table(item: pa.RecordBatch | pa.Table, schema: pa.Schema) -> pa.Table:
    """Coerce one incoming batch/table to the target schema.

    Args:
        item: A record batch or table from the caller's iterator.
        schema: Target schema; names and order must match ``item`` exactly.

    Returns:
        The item as a ``pa.Table`` whose schema equals ``schema`` (up to
        metadata).

    Raises:
        ValueError: If column names/order differ, or the type cast is not
            supported. MAP-typed columns must arrive as arrow MAP arrays —
            Polars-originated ``list<struct<key, value>>`` data is not
            castable to MAP by pyarrow; build those columns natively (e.g.
            via ``pa.Table.from_pylist(..., schema=...)``) or use the
            LazyFrame path.
    """
    table = item if isinstance(item, pa.Table) else pa.Table.from_batches([item])
    if table.schema.equals(schema, check_metadata=True):
        return table
    if table.schema.names != schema.names:
        raise ValueError(
            "Batch schema does not match target schema (names must match exactly "
            f"and in order).\n  target: {schema.names}\n  batch:  {table.schema.names}"
        )
    try:
        return table.cast(schema)
    except (pa.ArrowInvalid, pa.ArrowNotImplementedError, pa.ArrowTypeError) as exc:
        raise ValueError(
            "Batch columns are not castable to the target schema types; MAP-typed "
            "columns must arrive as arrow MAP arrays.\n"
            f"  target: {schema}\n  batch:  {table.schema}"
        ) from exc


def write_batches(
    batches: Iterable[pa.RecordBatch | pa.Table],
    path: str | Path,
    schema: pa.Schema | None = None,
    *,
    settings: ParquetWriteSettings | None = None,
    mkdir: bool = False,
) -> None:
    """Stream an iterable of record batches/tables to Parquet with a fixed row-group size.

    Batches are buffered until ``row_group_size`` rows are pending, then
    written as one or more row groups, so peak memory is bounded by the
    buffered rows plus the largest single batch regardless of total row
    count. The file's schema is the target schema exactly (names, order,
    types, nullability), so MAP columns survive as MAP.

    Args:
        batches: Iterable of ``pa.RecordBatch`` or ``pa.Table`` in the target
            schema (or safely castable to it).
        path: Output Parquet file path.
        schema: Target schema. Required when ``batches`` is empty or may be
            empty; otherwise inferred from the first item.
        settings: Tuned write settings; defaults to :class:`ParquetWriteSettings`.
        mkdir: Create ``path``'s parent directory if missing.

    Raises:
        ValueError: If batches carry mismatched column names/order or
            uncastable types, if ``schema`` is required but missing, or if an
            explicit ``dictionary_columns`` entry is unknown.
    """
    resolved = settings if settings is not None else ParquetWriteSettings()
    items: Iterator[pa.RecordBatch | pa.Table] = iter(batches)
    first = next(items, None)
    if schema is None:
        if first is None:
            raise ValueError(
                "schema is required when batches may be empty; nothing to infer it from"
            )
        schema = first.schema
    if mkdir:
        Path(path).parent.mkdir(parents=True, exist_ok=True)

    writer = _open_writer(Path(path), schema, resolved)
    buffer: list[pa.Table] = []
    buffered_rows = 0
    try:
        for item in chain(() if first is None else (first,), items):
            table = _coerce_table(item, schema)
            buffer.append(table)
            buffered_rows += table.num_rows
            if buffered_rows >= resolved.row_group_size:
                writer.write_table(pa.concat_tables(buffer), row_group_size=resolved.row_group_size)
                buffer = []
                buffered_rows = 0
        if buffer:
            writer.write_table(pa.concat_tables(buffer), row_group_size=resolved.row_group_size)
    finally:
        writer.close()


def write_batches_many(
    batches: Iterable[Mapping[str, pa.RecordBatch | pa.Table]],
    targets: Mapping[str, ParquetTarget],
    *,
    settings: ParquetWriteSettings | None = None,
    mkdir: bool = False,
) -> None:
    """Stream one chunk at a time to several Parquet files with fixed row-group sizes.

    Each item of ``batches`` is a mapping from target name to that target's
    slice of the chunk, already carrying the target's columns and schema. The
    tables are coerced and buffered independently per target, so the writer
    reuses the same row-group, compression and dictionary-encoding rules as
    :func:`write_batches`. Peak memory is bounded by one incoming chunk plus at
    most one pending row group per target.

    Args:
        batches: Iterable of ``{target_name: record batch or table}``. Every
            mapping must name exactly the keys of ``targets``.
        targets: Target name to :class:`ParquetTarget` (path and schema).
        settings: Tuned write settings; defaults to :class:`ParquetWriteSettings`.
        mkdir: Create each target's parent directory if missing.

    Raises:
        ValueError: If a batch mapping's keys differ from ``targets``, if a
            batch's column names/order do not match its target schema, if its
            types are not castable, or if an explicit ``dictionary_columns``
            entry is unknown.
    """
    resolved = settings if settings is not None else ParquetWriteSettings()
    if not targets:
        return
    expected = set(targets)
    writers: dict[str, pq.ParquetWriter] = {}
    buffers: dict[str, list[pa.Table]] = {name: [] for name in targets}
    buffered_rows: dict[str, int] = dict.fromkeys(targets, 0)
    try:
        for name, target in targets.items():
            path = Path(target.path)
            if mkdir:
                path.parent.mkdir(parents=True, exist_ok=True)
            writers[name] = _open_writer(path, target.schema, resolved)
        for batch in batches:
            if set(batch) != expected:
                raise ValueError(
                    "Multi-target batch keys do not match the targets "
                    f"(missing: {sorted(expected - set(batch))}, "
                    f"unknown: {sorted(set(batch) - expected)})"
                )
            for name, target in targets.items():
                table = _coerce_table(batch[name], target.schema)
                if not table.num_rows:
                    # A chunk may have rows for only some targets.
                    continue
                buffers[name].append(table)
                buffered_rows[name] += table.num_rows
                if buffered_rows[name] >= resolved.row_group_size:
                    writers[name].write_table(
                        pa.concat_tables(buffers[name]),
                        row_group_size=resolved.row_group_size,
                    )
                    buffers[name] = []
                    buffered_rows[name] = 0
        for name in targets:
            if buffers[name]:
                writers[name].write_table(
                    pa.concat_tables(buffers[name]),
                    row_group_size=resolved.row_group_size,
                )
    finally:
        for writer in writers.values():
            writer.close()


def write_lazyframe(
    frame: pl.LazyFrame,
    path: str | Path,
    schema: pa.Schema | None = None,
    *,
    settings: ParquetWriteSettings | None = None,
    mkdir: bool = False,
) -> None:
    """Stream a LazyFrame to Parquet via ``sink_parquet()`` with bounded memory.

    Uses the Polars streaming engine: memory stays flat in the row count, so
    this is the path for very large frame pipelines. When ``schema`` is
    given, column names and order are validated against the frame and every
    column is cast to the schema's Polars dtype before sinking. MAP-typed
    target columns are written as ``list<struct<key, value>>`` (Polars has no
    MAP logical dtype); use :func:`write_batches` for exact MAP fidelity.

    Args:
        frame: The lazy frame to stream out.
        path: Output Parquet file path.
        schema: Target schema for name/order validation and dtype alignment;
            ``None`` writes the frame's own schema untouched.
        settings: Tuned write settings; defaults to :class:`ParquetWriteSettings`.
        mkdir: Create ``path``'s parent directory if missing.

    Raises:
        ValueError: If ``schema`` names do not match the frame exactly and in
            order.
    """
    resolved = settings if settings is not None else ParquetWriteSettings()
    target_frame = frame
    if schema is not None:
        frame_schema = frame.collect_schema()
        if list(frame_schema) != list(schema.names):
            raise ValueError(
                "LazyFrame schema does not match target schema (names must match "
                f"exactly and in order).\n  target: {list(schema.names)}\n"
                f"  frame:  {list(frame_schema)}"
            )
        target = pl.Schema(schema)
        target_frame = frame.select(pl.col(name).cast(dtype) for name, dtype in target.items())
    target_frame.sink_parquet(
        path,
        compression=resolved.compression,
        compression_level=resolved.compression_level,
        row_group_size=resolved.row_group_size,
        statistics=True,
        maintain_order=True,
        mkdir=mkdir,
    )


def write_parquet(
    source: pl.LazyFrame | pa.Table | Iterable[pa.RecordBatch | pa.Table],
    path: str | Path,
    schema: pa.Schema | None = None,
    *,
    settings: ParquetWriteSettings | None = None,
    mkdir: bool = False,
) -> None:
    """Write a LazyFrame or arrow batches/tables to Parquet, dispatching on type.

    Dispatches to :func:`write_lazyframe` for Polars LazyFrames and to
    :func:`write_batches` for record-batch/table iterables (a bare
    ``pa.Table`` is written as a single item). See those functions for the
    streaming, schema-fidelity, and dictionary-encoding guarantees of each
    path.

    Args:
        source: A ``pl.LazyFrame``, or an iterable of ``pa.RecordBatch`` /
            ``pa.Table`` (a bare table is accepted as a one-item iterable).
        path: Output Parquet file path.
        schema: Target schema. Optional for LazyFrames; required for batch
            iterables that may be empty (otherwise inferred from the first
            item).
        settings: Tuned write settings; defaults to :class:`ParquetWriteSettings`.
        mkdir: Create ``path``'s parent directory if missing.

    Raises:
        ValueError: On schema mismatches per the dispatched path.
    """
    if isinstance(source, pl.LazyFrame):
        write_lazyframe(source, path, schema, settings=settings, mkdir=mkdir)
        return
    if isinstance(source, pa.Table):
        write_batches((source,), path, schema, settings=settings, mkdir=mkdir)
        return
    write_batches(source, path, schema, settings=settings, mkdir=mkdir)
