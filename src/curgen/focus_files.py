"""Locate and read the FOCUS v1.4 Parquet files of a finished run.

The one place that knows where :class:`~curgen.observers.focus.FocusObserver`
puts its files under a run directory. FOCUS is partitioned by calendar month,
exactly like CUR 2.0::

    focus/data/BILLING_PERIOD=YYYY-MM/curgen-focus-v1_4.parquet
    focus/metadata/BILLING_PERIOD=YYYY-MM/curgen-focus-Manifest.json

Everything that reads FOCUS back -- the ``curgen query`` command and the test
suite -- goes through here, so the on-disk layout can change without hunting
down hard-coded paths.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pyarrow as pa
import pyarrow.parquet as pq

from curgen.schemas import focus_v1_4_schema

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

#: Name of the FOCUS directory directly under a run directory.
FOCUS_DIRNAME = "focus"


def focus_parquet_files(run_dir: Path) -> list[Path]:
    """Return every FOCUS Parquet file of a run, in a stable order.

    The observer writes one data file per calendar-month billing period under
    ``run_dir/focus/data/BILLING_PERIOD=YYYY-MM/``; this returns all of them.

    Args:
        run_dir: A single run's output directory (the one containing ``focus/``).

    Returns:
        The Parquet files under ``run_dir/focus``, sorted by path. Empty if the
        directory is missing or holds no Parquet.
    """
    return sorted((run_dir / FOCUS_DIRNAME).rglob("*.parquet"))


def read_focus_table(run_dir: Path, columns: Sequence[str] | None = None) -> pa.Table:
    """Read a run's FOCUS output as one table.

    Each monthly partition file is read on its own and the results
    concatenated in :func:`focus_parquet_files` order. Partition discovery is
    switched off (pyarrow otherwise turns a ``KEY=value`` directory into an
    extra column even for a single file), so the result has exactly the pinned
    FOCUS v1.4 schema.

    Args:
        run_dir: A single run's output directory (the one containing ``focus/``).
        columns: Columns to read; all of them when ``None``.

    Returns:
        The concatenated table. A run with no FOCUS files yields an empty table
        with the requested columns of the pinned schema.
    """
    files = focus_parquet_files(run_dir)
    if not files:
        schema = focus_v1_4_schema()
        if columns is not None:
            schema = pa.schema([schema.field(name) for name in columns])
        return schema.empty_table()
    cols = list(columns) if columns is not None else None
    return pa.concat_tables(
        [pq.read_table(path, columns=cols, partitioning=None) for path in files]
    )
