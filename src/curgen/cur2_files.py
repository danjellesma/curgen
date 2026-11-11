"""Locate and read the CUR 2.0 Parquet files of a finished run.

The one place that knows where :class:`~curgen.observers.cur2.CUR2Observer`
puts its files under a run directory. Everything that reads CUR back -- the
``curgen query`` command and the test suite -- goes through here, so the
on-disk layout can change without hunting down hard-coded paths.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pyarrow as pa
import pyarrow.parquet as pq

from curgen.schemas import cur2_schema

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

#: Name of the CUR 2.0 directory directly under a run directory.
CUR2_DIRNAME = "cur2"


def cur2_parquet_files(run_dir: Path) -> list[Path]:
    """Return every CUR 2.0 Parquet file of a run, in a stable order.

    Args:
        run_dir: A single run's output directory (the one containing ``cur2/``).

    Returns:
        The Parquet files under ``run_dir/cur2``, sorted by path. Empty if the
        directory is missing or holds no Parquet.
    """
    return sorted((run_dir / CUR2_DIRNAME).rglob("*.parquet"))


def read_cur2_table(run_dir: Path, columns: Sequence[str] | None = None) -> pa.Table:
    """Read a run's CUR 2.0 output as one table.

    Each file is read on its own and the results concatenated in
    :func:`cur2_parquet_files` order. Partition discovery is switched off
    (pyarrow otherwise turns a ``KEY=value`` directory into an extra column
    even for a single file), so the result has exactly the pinned CUR 2.0
    schema.

    Args:
        run_dir: A single run's output directory (the one containing ``cur2/``).
        columns: Columns to read; all of them when ``None``.

    Returns:
        The concatenated table. A run with no CUR files yields an empty table
        with the requested columns of the pinned schema.
    """
    files = cur2_parquet_files(run_dir)
    if not files:
        schema = cur2_schema()
        if columns is not None:
            schema = pa.schema([schema.field(name) for name in columns])
        return schema.empty_table()
    cols = list(columns) if columns is not None else None
    return pa.concat_tables(
        [pq.read_table(path, columns=cols, partitioning=None) for path in files]
    )
