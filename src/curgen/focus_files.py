"""Locate and read the FOCUS Parquet files of a finished run.

The one place that knows where :class:`~curgen.observers.focus.FocusObserver`
puts its files under a run directory. FOCUS is partitioned by calendar month,
exactly like CUR 2.0, and a run may write one file per requested spec version::

    focus/data/BILLING_PERIOD=YYYY-MM/curgen-focus-v1_5.zstd.parquet
    focus/metadata/BILLING_PERIOD=YYYY-MM/curgen-focus-Manifest-v1_5.json

The version in each filename is the FOCUS spec version it was rendered for, so
output for several versions from the same run can sit side by side. The token after
it is the Parquet codec (``output.focus.compression``). Everything that
reads FOCUS back -- the ``curgen query`` command and the test suite -- goes
through here, so the on-disk layout can change without hunting down hard-coded
paths.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pyarrow as pa
import pyarrow.parquet as pq

from curgen.parquet_writer import DEFAULT_COMPRESSION
from curgen.schemas import LATEST_FOCUS_VERSION, SUPPORTED_FOCUS_VERSIONS, focus_schema

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from curgen.parquet_writer import ParquetCompression

#: Name of the FOCUS directory directly under a run directory.
FOCUS_DIRNAME = "focus"


def _version_token(version: str) -> str:
    """Return the filename token for a FOCUS spec version (``"1.5"`` -> ``"1_5"``)."""
    return version.replace(".", "_")


def focus_filename(version: str, compression: ParquetCompression = DEFAULT_COMPRESSION) -> str:
    """Return the Parquet filename for one FOCUS spec version and codec.

    This is the single source of truth for the FOCUS data filenames the
    observer writes. Readers use :func:`focus_parquet_files`, which finds a
    version's files whatever codec they carry.

    Args:
        version: FOCUS spec version, e.g. ``"1.4"`` or ``"1.5"``.
        compression: The Parquet codec the file is written with.

    Returns:
        A filename such as ``curgen-focus-v1_5.zstd.parquet``.
    """
    return f"curgen-focus-v{_version_token(version)}.{compression}.parquet"


def manifest_filename(version: str) -> str:
    """Return the manifest filename for one FOCUS spec version.

    Args:
        version: FOCUS spec version, e.g. ``"1.4"`` or ``"1.5"``.

    Returns:
        A filename such as ``curgen-focus-Manifest-v1_5.json``.
    """
    return f"curgen-focus-Manifest-v{_version_token(version)}.json"


def focus_parquet_files(run_dir: Path, version: str | None = None) -> list[Path]:
    """Return a run's FOCUS Parquet files, in a stable order.

    The observer writes one data file per calendar-month billing period under
    ``run_dir/focus/data/BILLING_PERIOD=YYYY-MM/``. With no ``version`` this
    returns every FOCUS Parquet file the run wrote, whichever versions it
    selected. With a ``version`` it returns only that version's files, without
    scanning unrelated Parquet. Files are matched whatever their codec, including
    the codec-less ``curgen-focus-v1_5.parquet`` names that older releases wrote.

    Args:
        run_dir: A single run's output directory (the one containing ``focus/``).
        version: FOCUS spec version to select, or ``None`` for every version.

    Returns:
        The matching Parquet files, sorted by path. Empty if the directory is
        missing or holds no matching files.
    """
    focus_dir = run_dir / FOCUS_DIRNAME
    if version is None:
        return sorted(focus_dir.rglob("*.parquet"))
    pattern = f"BILLING_PERIOD=*/curgen-focus-v{_version_token(version)}.*parquet"
    return sorted((focus_dir / "data").glob(pattern))


def focus_versions_present(run_dir: Path) -> list[str]:
    """Return the FOCUS spec versions a run wrote, in canonical order.

    Args:
        run_dir: A single run's output directory (the one containing ``focus/``).

    Returns:
        The supported versions that have at least one data file under
        ``run_dir/focus``, oldest version first. Empty when the run
        wrote no FOCUS output.
    """
    return [
        version for version in SUPPORTED_FOCUS_VERSIONS if focus_parquet_files(run_dir, version)
    ]


def read_focus_table(
    run_dir: Path,
    columns: Sequence[str] | None = None,
    version: str = LATEST_FOCUS_VERSION,
) -> pa.Table:
    """Read one version of a run's FOCUS output as one table.

    Each monthly partition file is read on its own and the results
    concatenated in :func:`focus_parquet_files` order. Partition discovery is
    switched off (pyarrow otherwise turns a ``KEY=value`` directory into an
    extra column even for a single file), so the result has exactly the pinned
    schema for ``version``.

    Args:
        run_dir: A single run's output directory (the one containing ``focus/``).
        columns: Columns to read; all of them when ``None``.
        version: FOCUS spec version to read. Defaults to the latest version.

    Returns:
        The concatenated table. A run with no files for ``version`` yields an
        empty table with the requested columns of that version's pinned schema.
    """
    files = focus_parquet_files(run_dir, version)
    if not files:
        schema = focus_schema(version)
        if columns is not None:
            schema = pa.schema([schema.field(name) for name in columns])
        return schema.empty_table()
    cols = list(columns) if columns is not None else None
    return pa.concat_tables(
        [pq.read_table(path, columns=cols, partitioning=None) for path in files]
    )
