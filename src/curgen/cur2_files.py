"""Locate and read the CUR 2.0 Parquet files of a finished run.

The one place that knows where :class:`~curgen.observers.cur2.CUR2Observer`
puts its files under a run directory. Everything that reads CUR back -- the
``curgen query`` command and the test suite -- goes through here, so the
on-disk layout can change without hunting down hard-coded paths.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pyarrow as pa
import pyarrow.parquet as pq

from curgen.schemas import cur2_schema

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

#: Name of the CUR 2.0 directory directly under a run directory.
CUR2_DIRNAME = "cur2"
#: Name of the CUR 2.0 manifest inside a billing-period metadata directory.
_MANIFEST_FILENAME = "curgen-cur2-Manifest.json"
#: Export name; everything after it in a data-file URI (``curgen-cur2/``) is
#: the path under the run's ``cur2/`` directory.
_EXPORT_NAME = "curgen-cur2"


def _manifest_data_files(cur2_dir: Path, manifest_path: Path) -> list[Path]:
    """Read and validate a manifest's ``dataFiles`` list, resolved under ``cur2/``.

    Entries are full ``s3://curgen-example-bucket/curgen-cur2/...`` URIs, whose
    part after ``curgen-cur2/`` is the path under ``cur2/``. Older manifests
    that stored paths relative to ``cur2/`` are accepted too.
    """
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    data_files = manifest.get("dataFiles", [])
    if not isinstance(data_files, list):
        raise ValueError(f"Manifest {manifest_path} has non-list dataFiles: {data_files!r}")
    files: list[Path] = []
    marker = f"{_EXPORT_NAME}/"
    for entry in data_files:
        if not isinstance(entry, str):
            raise ValueError(f"Manifest {manifest_path} has non-string data file entry: {entry!r}")
        index = entry.find(marker)
        relative = entry[index + len(marker) :] if index >= 0 else entry
        files.append(cur2_dir / relative)
    return files


def cur2_parquet_files(run_dir: Path) -> list[Path]:
    """Return the CUR 2.0 Parquet files of a run, in a stable order.

    Inspects each ``cur2/data/BILLING_PERIOD=*`` partition in sorted order and
    decides per period:

    * **Restated layout** (the period's data directory contains execution
      subdirectories): reads only the files named by that period's top-level
      latest-pointer manifest at
      ``cur2/metadata/BILLING_PERIOD=.../curgen-cur2-Manifest.json``. A missing
      pointer is an error rather than a fallback to every snapshot execution.
    * **Default layout** (no execution subdirectories): uses the period's
      metadata manifest's ``dataFiles`` when present, otherwise globs
      ``*.parquet`` under that period's data directory.

    If there are no ``BILLING_PERIOD=*`` data partitions at all (older or
    synthetic layouts such as ``cur2/a/x.parquet``), preserves the previous
    behavior: use top-level metadata manifests when any exist, else every
    ``*.parquet`` under ``cur2/`` sorted by path.

    Args:
        run_dir: A single run's output directory (the one containing ``cur2/``).

    Returns:
        The selected data files in sorted-period and manifest ``dataFiles``
        order. Empty if the directory is missing or holds no files.

    Raises:
        ValueError: If a restated-layout period has no latest manifest, or any
            manifest has malformed ``dataFiles``.
    """
    cur2_dir = run_dir / CUR2_DIRNAME
    data_dir = cur2_dir / "data"
    partition_dirs = sorted(path for path in data_dir.glob("BILLING_PERIOD=*") if path.is_dir())
    if not partition_dirs:
        manifests = sorted((cur2_dir / "metadata").glob(f"BILLING_PERIOD=*/{_MANIFEST_FILENAME}"))
        if not manifests:
            return sorted(cur2_dir.rglob("*.parquet"))
        files: list[Path] = []
        for manifest_path in manifests:
            files.extend(_manifest_data_files(cur2_dir, manifest_path))
        return files

    files = []
    for partition_dir in partition_dirs:
        partition = partition_dir.name
        manifest_path = cur2_dir / "metadata" / partition / _MANIFEST_FILENAME
        has_execution_folders = any(child.is_dir() for child in partition_dir.iterdir())
        if has_execution_folders:
            if not manifest_path.is_file():
                raise ValueError(
                    "incomplete restated-bill output; latest manifest missing for "
                    f"{partition}: {manifest_path}"
                )
            files.extend(_manifest_data_files(cur2_dir, manifest_path))
        elif manifest_path.is_file():
            files.extend(_manifest_data_files(cur2_dir, manifest_path))
        else:
            files.extend(sorted(partition_dir.rglob("*.parquet")))
    return files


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
