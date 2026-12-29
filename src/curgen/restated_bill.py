"""Helpers for opt-in "restated bill" CUR 2.0 output.

A restated bill writes several dated restatement executions of each billing
period, mirroring AWS's "create new" CUR 2.0 export layout: each execution gets
its own folder under ``cur2/data/BILLING_PERIOD=YYYY-MM/`` and
``cur2/metadata/BILLING_PERIOD=YYYY-MM/``, and the top-level per-period
manifest under ``cur2/metadata/BILLING_PERIOD=YYYY-MM/`` points at the final,
invoiced execution. This module owns the snapshot schedule, visibility rules,
layout paths and manifest builders; the observer owns rendering and writing.

Nothing here imports :mod:`curgen.scenario` at runtime, so the observer and
scenario modules can depend on this module without a cycle.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from curgen.billing_periods import ISO_FORMAT, billing_period_partition
from curgen.parquet_writer import write_batches

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence
    from pathlib import Path

    from curgen.parquet_writer import ParquetWriteSettings

__all__ = [
    "CUR2_BUCKET_URI",
    "EXPORT_NAME",
    "FOLDER_TIME_FORMAT",
    "MANIFEST_FILENAME",
    "RestatedSnapshot",
    "build_manifest",
    "build_period_manifest",
    "data_file_uri",
    "execution_id",
    "execution_uuid",
    "export_arn",
    "filter_snapshot_table",
    "latest_manifest_path",
    "manifest_columns",
    "manifest_type",
    "snapshot_data_path",
    "snapshot_folder",
    "snapshot_manifest_path",
    "snapshot_schedule",
    "write_manifest",
    "write_restated_versions",
]

#: Export name prefixed onto CUR 2.0 data files and manifests.
EXPORT_NAME = "curgen-cur2"
#: Base URI the manifests use for data files. Everything after the export name
#: (``curgen-cur2/``) is the path under the run's ``cur2/`` directory.
CUR2_BUCKET_URI = f"s3://curgen-example-bucket/{EXPORT_NAME}"
#: Manifest file name inside each execution folder and at the latest pointer.
MANIFEST_FILENAME = "curgen-cur2-Manifest.json"
#: UTC timestamp format used in each execution's folder name.
FOLDER_TIME_FORMAT = "%Y%m%dT%H%M%SZ"

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_MICROSECONDS_PER_HOUR = 3_600_000_000


@dataclass(frozen=True)
class RestatedSnapshot:
    """One dated restatement execution of a billing period.

    Attributes:
        index: Zero-based position in the period's sorted, deduplicated
            snapshot schedule.
        time: Snapshot timestamp, normalized to UTC.
        final: Whether this is the final (post-close, fully restated) snapshot.
        invoiced: Whether this snapshot is invoiced; true only for the final
            snapshot.
        execution_id: Deterministic short hash identifying this execution.
    """

    index: int
    time: datetime
    final: bool
    invoiced: bool
    execution_id: str


def _as_utc(timestamp: datetime) -> datetime:
    """Return ``timestamp`` as an aware UTC datetime (naive means UTC)."""
    if timestamp.tzinfo is None:
        return timestamp.replace(tzinfo=UTC)
    return timestamp.astimezone(UTC)


def _microseconds_since_epoch(timestamp: datetime) -> int:
    """Convert an aware/naive datetime exactly to int64 epoch microseconds."""
    delta = _as_utc(timestamp) - _EPOCH
    return (delta.days * 86_400 + delta.seconds) * 1_000_000 + delta.microseconds


def execution_id(seed: int, period_start: datetime, index: int) -> str:
    """Return a deterministic 8-character execution ID for a snapshot.

    Uses SHA-256 rather than Python's builtin ``hash()``, whose salt changes
    between processes.

    Args:
        seed: The scenario seed.
        period_start: Start of the billing period (first of the month).
        index: Zero-based snapshot index within the period.

    Returns:
        The first 8 hex characters of the SHA-256 hash.
    """
    period_month = _as_utc(period_start).strftime("%Y-%m")
    digest = hashlib.sha256(f"{seed}:{period_month}:{index}".encode()).hexdigest()
    return digest[:8]


def snapshot_schedule(
    period: tuple[datetime, datetime],
    *,
    sim_start: datetime,
    sim_end: datetime,
    seed: int,
    interval_hours: int,
    post_close_days: int,
) -> list[RestatedSnapshot]:
    """Build a period's sorted, deduplicated restatement snapshot schedule.

    The schedule starts at ``max(period_start, sim_start)``, so no snapshot is
    ever emitted before the simulation starts. Intra-period snapshots are
    spaced every ``interval_hours`` strictly after that clamped start while
    strictly before the effective period end: the snapshot at the boundary
    itself is omitted, so the first intra-period snapshot is the first
    scheduled time after the clamped start (for the first partial month, or a
    full month starting at/after ``sim_start``, the boundary snapshot is not
    emitted). The effective end is the calendar month end, or ``sim_end`` for
    the last partial period. A close snapshot is emitted at the effective end,
    and a final, invoiced snapshot ``post_close_days`` later. If a non-final
    snapshot and the final one collide (``post_close_days == 0``), one snapshot
    is emitted at that time with ``final=True``.

    Args:
        period: The billing period's ``(month_start, next_month_start)``.
        sim_start: Inclusive simulation start; clamps the schedule start.
        sim_end: Exclusive simulation end; clamps the final partial period.
        seed: The scenario seed, used to derive execution IDs.
        interval_hours: Spacing between intra-period snapshots, in hours.
        post_close_days: Days after close for the final snapshot.

    Returns:
        Snapshots in ascending time order with zero-based indices.
    """
    if interval_hours <= 0:
        raise ValueError(f"interval_hours must be positive, got {interval_hours}")
    period_start = _as_utc(period[0])
    period_end = min(_as_utc(period[1]), _as_utc(sim_end))
    schedule_start = max(period_start, _as_utc(sim_start))
    close_time = period_end
    final_time = close_time + timedelta(days=post_close_days)

    times: list[datetime] = []
    step = timedelta(hours=interval_hours)
    current = schedule_start + step
    while current < period_end:
        times.append(current)
        current += step
    times.append(close_time)
    times.append(final_time)

    ordered = sorted(set(times))
    return [
        RestatedSnapshot(
            index=index,
            time=time,
            final=time == final_time,
            invoiced=time == final_time,
            execution_id=execution_id(seed, period_start, index),
        )
        for index, time in enumerate(ordered)
    ]


def snapshot_folder(snapshot: RestatedSnapshot) -> str:
    """Return one snapshot's execution folder name: ``<time>-<execution_id>``."""
    return f"{snapshot.time.strftime(FOLDER_TIME_FORMAT)}-{snapshot.execution_id}"


def snapshot_data_path(
    cur2_dir: Path,
    period_start: datetime,
    snapshot: RestatedSnapshot,
    filename: str,
) -> Path:
    """Path of one snapshot's data file under ``cur2/data``."""
    return (
        cur2_dir
        / "data"
        / billing_period_partition(period_start)
        / snapshot_folder(snapshot)
        / filename
    )


def snapshot_manifest_path(
    cur2_dir: Path,
    period_start: datetime,
    snapshot: RestatedSnapshot,
) -> Path:
    """Path of one snapshot's manifest under ``cur2/metadata``."""
    return (
        cur2_dir
        / "metadata"
        / billing_period_partition(period_start)
        / snapshot_folder(snapshot)
        / MANIFEST_FILENAME
    )


def latest_manifest_path(cur2_dir: Path, period_start: datetime) -> Path:
    """Path of a billing period's latest-pointer manifest under ``cur2/metadata``."""
    return cur2_dir / "metadata" / billing_period_partition(period_start) / MANIFEST_FILENAME


def execution_uuid(seed: int, period_start: datetime, *, snapshot_index: int | None = None) -> str:
    """Return the deterministic UUID identifying an export execution.

    Args:
        seed: The scenario seed.
        period_start: Start of the billing period (first of the month).
        snapshot_index: Snapshot index for a restated-bill execution, or
            ``None`` for the single execution of a default run.

    Returns:
        A lowercase RFC 4122 UUID string derived from the seed and billing
        period (and snapshot index, when given).
    """
    month = _as_utc(period_start).strftime("%Y-%m")
    name = f"curgen:execution:{seed}:{month}"
    if snapshot_index is not None:
        name = f"{name}:{snapshot_index}"
    return str(uuid.uuid5(uuid.NAMESPACE_URL, name))


def export_arn(seed: int, payer_account_id: str) -> str:
    """Return the deterministic Data Exports export ARN for a run.

    Args:
        seed: The scenario seed.
        payer_account_id: Payer account of the run's first declared account.

    Returns:
        The export ARN naming the deterministic export UUID.
    """
    export_uuid = uuid.uuid5(uuid.NAMESPACE_URL, f"curgen:export:{seed}")
    return (
        f"arn:aws:bcm-data-exports:us-east-1:{payer_account_id}:export/{EXPORT_NAME}-{export_uuid}"
    )


def manifest_type(arrow_type: pa.DataType) -> str:
    """Return the manifest type name for one CUR 2.0 column type.

    Raises:
        ValueError: If the type is not one of the four CUR 2.0 manifest types.
    """
    if pa.types.is_string(arrow_type):
        return "string"
    if pa.types.is_floating(arrow_type):
        return "double"
    if pa.types.is_timestamp(arrow_type):
        return "timestamp"
    if pa.types.is_map(arrow_type):
        return "map"
    raise ValueError(f"CUR 2.0 manifest has no type name for {arrow_type}")


def manifest_columns(schema: pa.Schema) -> list[dict[str, str]]:
    """Return the manifest's ``columns`` list in file order."""
    return [{"name": field.name, "type": manifest_type(field.type)} for field in schema]


def data_file_uri(relative_path: str) -> str:
    """Return the manifest URI for a path relative to the run's ``cur2/``."""
    return f"{CUR2_BUCKET_URI}/{relative_path.lstrip('/')}"


def _manifest_base(
    *,
    seed: int,
    period_start: datetime,
    payer_account_id: str,
    schema: pa.Schema,
    data_files: Sequence[str],
    row_count: int,
    snapshot_index: int | None = None,
) -> dict[str, Any]:
    return {
        "executionId": execution_uuid(seed, period_start, snapshot_index=snapshot_index),
        "exportArn": export_arn(seed, payer_account_id),
        "columns": manifest_columns(schema),
        "dataFiles": [data_file_uri(path) for path in data_files],
        "additionalOutputFiles": [],
        "additionalInfo": {"rowCount": row_count},
    }


def build_period_manifest(
    *,
    seed: int,
    period_start: datetime,
    payer_account_id: str,
    schema: pa.Schema,
    data_files: Sequence[str],
    row_count: int,
) -> dict[str, Any]:
    """Build the manifest for a default (non-restated) billing period.

    Args:
        seed: The scenario seed.
        period_start: Start of the billing period (first of the month).
        payer_account_id: Payer account of the run's first declared account.
        schema: The pinned CUR 2.0 schema.
        data_files: Data-file paths relative to ``cur2/``, in order.
        row_count: Number of rows in this period's data files.

    Returns:
        The manifest dictionary with exactly the CUR 2.0 manifest keys.
    """
    return _manifest_base(
        seed=seed,
        period_start=period_start,
        payer_account_id=payer_account_id,
        schema=schema,
        data_files=data_files,
        row_count=row_count,
    )


def build_manifest(
    period: tuple[datetime, datetime],
    schema: pa.Schema,
    snapshot: RestatedSnapshot,
    data_files: Sequence[str],
    row_count: int,
    *,
    seed: int,
    payer_account_id: str,
) -> dict[str, Any]:
    """Build a restatement manifest mapping for one snapshot.

    Args:
        period: The billing period's full calendar-month ``(start, end)``.
        schema: The pinned CUR 2.0 schema.
        snapshot: The snapshot this manifest describes.
        data_files: Data-file paths relative to ``cur2/``, in order.
        row_count: Number of rows in this snapshot's data file.
        seed: The scenario seed.
        payer_account_id: Payer account of the run's first declared account.

    Returns:
        The manifest dictionary with the standard keys plus execution metadata.
    """
    manifest = _manifest_base(
        seed=seed,
        period_start=period[0],
        payer_account_id=payer_account_id,
        schema=schema,
        data_files=data_files,
        row_count=row_count,
        snapshot_index=snapshot.index,
    )
    manifest.update(
        {
            "snapshotTime": snapshot.time.strftime(ISO_FORMAT),
            "final": snapshot.final,
            "invoiced": snapshot.invoiced,
        }
    )
    return manifest


def write_manifest(path: Path, manifest: Mapping[str, Any]) -> None:
    """Write a manifest JSON file, creating parent directories as needed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(manifest, indent=2) + "\n")


def _filter_snapshot_rows(
    table: pa.Table,
    *,
    snapshot_time: datetime,
    close_time: datetime,
    tail_start_row: int | None,
    late_arrival_lag_hours: int,
    service_lag_hours: Mapping[str, int],
    row_offset: int,
) -> pa.Table:
    """Filter one table/batch chunk, with ``row_offset`` giving its global start.

    Shared by :func:`filter_snapshot_table` (``row_offset=0``) and the
    streaming snapshot writer, which filters Parquet batches one at a time and
    tracks the global source-row offset so tail rows are detected across batch
    boundaries.
    """
    snapshot_us = _microseconds_since_epoch(snapshot_time)
    end_us: Any = pc.cast(table.column("line_item_usage_end_date"), pa.int64())
    if {"bill_bill_type", "line_item_usage_start_date"} <= set(table.column_names):
        # A purchase's interval is the period or term it buys, not when it was
        # charged: it arrives one hour after its start, when it is billed.
        start_us = pc.cast(table.column("line_item_usage_start_date"), pa.int64())
        is_purchase = pc.fill_null(
            pc.equal(table.column("bill_bill_type"), pa.scalar("Purchase", type=pa.string())),
            pa.scalar(False, type=pa.bool_()),
        )
        end_us = pc.if_else(
            is_purchase,
            pc.add(start_us, pa.scalar(_MICROSECONDS_PER_HOUR, type=pa.int64())),
            end_us,
        )
    lag_us: Any = pa.scalar(late_arrival_lag_hours * _MICROSECONDS_PER_HOUR, type=pa.int64())
    if service_lag_hours:
        product_codes = table.column("line_item_product_code")
        for product_code, hours in sorted(service_lag_hours.items()):
            # Null product codes do not match an override: turn the null
            # comparison into False so they keep the default lag.
            matches = pc.fill_null(
                pc.equal(product_codes, pa.scalar(product_code, type=pa.string())),
                pa.scalar(False, type=pa.bool_()),
            )
            lag_us = pc.if_else(
                matches,
                pa.scalar(hours * _MICROSECONDS_PER_HOUR, type=pa.int64()),
                lag_us,
            )
    visible = pc.less_equal(pc.add(end_us, lag_us), pa.scalar(snapshot_us, type=pa.int64()))
    mask: Any = pc.fill_null(visible, False)
    if tail_start_row is not None:
        local_tail_start = tail_start_row - row_offset
        row_indices = pa.array(range(table.num_rows), type=pa.int64())
        is_tail = pc.greater_equal(row_indices, pa.scalar(local_tail_start, type=pa.int64()))
        if _as_utc(snapshot_time) >= _as_utc(close_time):
            mask = pc.or_(mask, is_tail)
        else:
            mask = pc.and_(mask, pc.invert(is_tail))
    filtered = table.filter(mask)
    invoice_index = filtered.schema.get_field_index("bill_invoice_id")
    null_invoice_ids = pa.nulls(filtered.num_rows, type=pa.string())
    if invoice_index >= 0:
        filtered = filtered.set_column(
            invoice_index, filtered.schema.field(invoice_index), null_invoice_ids
        )
    else:
        filtered = filtered.append_column("bill_invoice_id", null_invoice_ids)
    return filtered


def filter_snapshot_table(
    table: pa.Table,
    *,
    snapshot_time: datetime,
    close_time: datetime,
    tail_start_row: int | None,
    late_arrival_lag_hours: int,
    service_lag_hours: Mapping[str, int],
) -> pa.Table:
    """Filter a final period table to the rows visible at a non-final snapshot.

    A usage row is visible at snapshot time ``T`` when
    ``line_item_usage_end_date + lag(product_code) <= T``; a ``Purchase`` row,
    whose interval is what it buys, when
    ``line_item_usage_start_date + 1 hour + lag(product_code) <= T``. The lag defaults to
    ``late_arrival_lag_hours`` and is overridden per ``line_item_product_code``
    by ``service_lag_hours``; rows with a null product code always use the
    default lag. Rows at positions ``>= tail_start_row`` are tail rows
    (credits, refunds, tax, support fees) and are included only once
    ``snapshot_time >= close_time``. Non-final snapshots have no invoice ID yet,
    so ``bill_invoice_id`` is set to an all-null string column.

    Args:
        table: The final period table.
        snapshot_time: Timestamp of the non-final snapshot.
        close_time: Effective period end (the close snapshot time).
        tail_start_row: First tail-row position, or ``None`` when there are no
            tail rows.
        late_arrival_lag_hours: Default visibility lag in hours.
        service_lag_hours: Per-product-code lag overrides in hours.

    Returns:
        The filtered table with an all-null ``bill_invoice_id`` column.
    """
    return _filter_snapshot_rows(
        table,
        snapshot_time=snapshot_time,
        close_time=close_time,
        tail_start_row=tail_start_row,
        late_arrival_lag_hours=late_arrival_lag_hours,
        service_lag_hours=service_lag_hours,
        row_offset=0,
    )


def write_restated_versions(
    cur2_dir: Path,
    period: tuple[datetime, datetime],
    sim_end: datetime,
    seed: int,
    final_data_path: Path,
    final_row_count: int,
    schema: pa.Schema,
    tail_start_row: int | None,
    schedule: Sequence[RestatedSnapshot],
    late_arrival_lag_hours: int,
    service_lag_hours: Mapping[str, int],
    settings: ParquetWriteSettings,
    payer_account_id: str = "",
) -> None:
    """Write every non-final snapshot plus the final and latest manifests.

    The final snapshot's data file has already been written by the caller
    through the streaming path. This function writes its manifest, then for
    each non-final snapshot in ascending order streams the final Parquet file
    batch by batch through the visibility filter, writes the filtered data file
    and its manifest, and finally writes the top-level latest pointer manifest,
    mirroring the final snapshot manifest.

    Args:
        cur2_dir: The run's ``cur2/`` directory.
        period: The billing period's full calendar-month ``(start, end)``.
        sim_end: Exclusive simulation end, used to clamp a partial last period.
        seed: The scenario seed (matches the schedule's execution IDs).
        final_data_path: Already-written final snapshot data file.
        final_row_count: Row count of the final data file.
        schema: The pinned CUR 2.0 schema.
        tail_start_row: First tail-row position, or ``None`` when there are no
            tail rows.
        schedule: The period's snapshot schedule, oldest first.
        late_arrival_lag_hours: Default visibility lag in hours.
        service_lag_hours: Per-product-code lag overrides in hours.
        settings: Parquet write settings for the snapshot data files.
        payer_account_id: Payer account of the run's first declared account.
    """
    close_time = min(_as_utc(period[1]), _as_utc(sim_end))
    final_snapshot = schedule[-1]
    if not final_snapshot.final:
        raise ValueError("the last snapshot in the schedule must be the final one")

    final_relative = final_data_path.relative_to(cur2_dir).as_posix()
    final_manifest = build_manifest(
        period=period,
        schema=schema,
        snapshot=final_snapshot,
        data_files=[final_relative],
        row_count=final_row_count,
        seed=seed,
        payer_account_id=payer_account_id,
    )
    write_manifest(snapshot_manifest_path(cur2_dir, period[0], final_snapshot), final_manifest)

    parquet_file = pq.ParquetFile(final_data_path)
    non_final = sorted((s for s in schedule if not s.final), key=lambda s: s.index)
    for snapshot in non_final:
        data_path = snapshot_data_path(cur2_dir, period[0], snapshot, filename=final_data_path.name)
        source_row_offset = 0
        filtered_row_count = 0

        def filtered_batches(snapshot_time: datetime) -> Iterator[pa.Table]:
            nonlocal source_row_offset, filtered_row_count
            pending: list[pa.Table] = []
            pending_rows = 0
            yielded_any = False
            for batch in parquet_file.iter_batches():
                batch_table = pa.Table.from_batches([batch])
                filtered = _filter_snapshot_rows(
                    batch_table,
                    snapshot_time=snapshot_time,
                    close_time=close_time,
                    tail_start_row=tail_start_row,
                    late_arrival_lag_hours=late_arrival_lag_hours,
                    service_lag_hours=service_lag_hours,
                    row_offset=source_row_offset,
                )
                source_row_offset += batch.num_rows
                if filtered.num_rows:
                    pending.append(filtered)
                    pending_rows += filtered.num_rows
                while pending_rows >= settings.row_group_size:
                    combined = (
                        pending[0]
                        if len(pending) == 1
                        else pa.concat_tables(pending).combine_chunks()
                    )
                    if combined.num_rows > settings.row_group_size:
                        emit = combined.slice(0, settings.row_group_size)
                        remainder = combined.slice(settings.row_group_size)
                    else:
                        emit = combined
                        remainder = None
                    filtered_row_count += emit.num_rows
                    yielded_any = True
                    yield emit
                    pending = [remainder] if remainder is not None else []
                    pending_rows = remainder.num_rows if remainder is not None else 0
            if pending_rows:
                combined = (
                    pending[0] if len(pending) == 1 else pa.concat_tables(pending).combine_chunks()
                )
                filtered_row_count += combined.num_rows
                yielded_any = True
                yield combined
            if not yielded_any:
                yield schema.empty_table()

        write_batches(
            filtered_batches(snapshot.time), data_path, schema=schema, settings=settings, mkdir=True
        )
        manifest = build_manifest(
            period=period,
            schema=schema,
            snapshot=snapshot,
            data_files=[data_path.relative_to(cur2_dir).as_posix()],
            row_count=filtered_row_count,
            seed=seed,
            payer_account_id=payer_account_id,
        )
        write_manifest(snapshot_manifest_path(cur2_dir, period[0], snapshot), manifest)

    write_manifest(latest_manifest_path(cur2_dir, period[0]), final_manifest)
