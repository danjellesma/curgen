"""CUR 2.0 renderer observer.

Renders the billing-interval ledger into CUR 2.0-shaped Parquet using
the pinned schema built from ``schemas/cur2_columns.json``.

This started
as a new observer alongside the legacy CUR 1.0 CSV writer
(``observers/cur.py``), selected via ``output.cur.version``, so existing
scenario output was untouched during the transition. Later work completed that
transition: the legacy writer and its ``output.cur.version`` switch are gone,
and this is now the only CUR observer.

Semantics inherited from the billing-interval ledger and not re-derived here: every billable
billing interval covers ``[start_time, end_time)`` where the interval start is
the event timestamp, and rendering splits it into hourly rows over
``[usage_start, usage_end)`` with ``usage_end`` exclusive.

Column population policy: the pinned schema carries all 131 CUR 2.0 data
dictionary columns; only in-scope columns for which this simulator has data
are populated, and every out-of-scope column (``reservation_*``,
``savings_plan_*``, ``discount*``, ``capacity_reservation_*``, ...) is left
null. Commitment-shaped line item types are deferred, so
``line_item_line_item_type`` is always ``"Usage"``.

Trap guarded here: the legacy observer smuggles ``_cpu`` and ``_memory``
through ``resource.tags`` for ECS sizing. Underscore-prefixed keys are
simulator plumbing, not customer allocation data, and are filtered out before
``resource_tags`` is populated.

Output follows the AWS CUR 2.0 export layout: one data file per calendar
month under ``cur2/data/BILLING_PERIOD=YYYY-MM/`` and a manifest per month
under ``cur2/metadata/BILLING_PERIOD=YYYY-MM/``, written by
:meth:`CUR2Observer._write_period`.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import polars as pl
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from curgen.billing_interval import BillingInterval, IntervalLedger, filter_customer_tags
from curgen.cur2_files import CUR2_DIRNAME
from curgen.expansion import (
    get_interval_cur_metadata,
    get_interval_line_items,
    hourly_expansion_anchor_expr,
)
from curgen.observers.base import Observer
from curgen.parquet_writer import DEFAULT_ROW_GROUP_SIZE, write_batches
from curgen.scenario import resolve_payer_account_ids
from curgen.schemas import cur2_schema
from curgen.usage_types import S3_STORAGE_USAGE

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Mapping, Sequence

    from curgen.models import Resource, ResourceState
    from curgen.pricing import PricingLoader
    from curgen.scenario import ScenarioConfig
    from curgen.world import WorldState

_CUR2_OUTPUT_DIRNAME = CUR2_DIRNAME
#: AWS calls this the export name: it prefixes data files and manifests.
_EXPORT_NAME = "curgen-cur2"
#: AWS names a Parquet chunk ``<export-name>-<NNNNN>.snappy.parquet``. CURGen
#: writes zstd, so the codec in the name says zstd; one chunk per period.
_DATA_FILENAME = f"{_EXPORT_NAME}-00001.zstd.parquet"
_MANIFEST_FILENAME = f"{_EXPORT_NAME}-Manifest.json"
_DEFAULT_BILL_TYPE = "Anniversary"
_DEFAULT_BILLING_ENTITY = "AWS"
_DEFAULT_INVOICING_ENTITY = "AWS"
_DEFAULT_CURRENCY = "USD"
_DEFAULT_LINE_ITEM_TYPE = "Usage"
_DEFAULT_PRICING_TERM = "On-Demand"
_DEFAULT_LEGAL_ENTITY = "Amazon Web Services, Inc."
_DEFAULT_LOCATION_TYPE = "AWS Region"

#: Product codes whose line items are tied to an Availability Zone. AWS leaves
#: ``line_item_availability_zone`` null for regional and global products, so
#: this set decides where the simulated zone (always ``a``) is emitted.
_ZONAL_PRODUCT_CODES = frozenset(
    {"AmazonEC2", "AmazonEBS", "AmazonRDS", "AmazonElastiCache", "AmazonES", "AmazonRedshift"}
)

#: CUR 2.0 ``product_product_family`` labels for the simulated products. These
#: are display categories that group spend the way AWS's family field does; no
#: consumer is expected to parse their exact wording.
_PRODUCT_FAMILY_BY_PRODUCT_CODE: dict[str, str] = {
    "AmazonEC2": "Compute Instance",
    "AmazonEBS": "Storage",
    "AWSELB": "Load Balancer",
    "AWSLambda": "Lambda",
    "AmazonDynamoDB": "Database",
    "AmazonEKS": "Container Service",
    "AmazonECS": "Container Service",
    "AmazonElastiCache": "Cache",
    "AmazonRedshift": "Database",
    "AmazonES": "Search Engine",
    "AmazonRDS": "Database",
    "AmazonS3": "Storage",
    "AWSQueueService": "Queue",
    "AmazonSNS": "Notification",
    "AmazonCloudFront": "CDN",
    "AmazonCloudWatch": "Log Management",
    "AWSKMS": "Key Management",
    "AmazonApiGateway": "API Gateway",
    "AWSSecretsManager": "Secrets Manager",
    "AmazonBedrock": "Amazon Bedrock",
}

#: CUR 2.0 ``product.storageClass`` value per CURGen S3 storage class (carried in
#: the interval's ``volume_type``).
_S3_STORAGE_CLASS: dict[str, str] = {
    name: attribute for name, (_, attribute) in S3_STORAGE_USAGE.items()
}

_INTERVAL_USAGE_DTYPE: dict[str, Any] = {
    "resource_id": pl.String,
    "account_id": pl.String,
    "region": pl.String,
    "start_time": pl.Datetime("us", "UTC"),
    "end_time": pl.Datetime("us", "UTC"),
    "product_code": pl.String,
    "usage_type": pl.String,
    "operation": pl.String,
    "quantity": pl.Float64,
    "rate": pl.Float64,
    "pricing_unit": pl.String,
    "hourly_cost": pl.Float64,
    "instance_type": pl.String,
    "volume_type": pl.String,
    "memory_size": pl.String,
    "billing_mode": pl.String,
    "lb_type": pl.String,
    "interval_idx": pl.Int64,
}


@dataclass(frozen=True)
class _IntervalUsage:
    """Resolved CUR 2.0 attributes and hourly cost for one billing interval.

    Attributes:
        resource_id: Unique identifier of the resource.
        account_id: AWS account ID owning the resource.
        region: AWS region of the resource.
        start_time: Interval start (UTC), equal to the event timestamp.
        end_time: Interval end (UTC), exclusive.
        product_code: CUR product code (e.g. ``AmazonEC2``).
        usage_type: CUR usage type (e.g. ``BoxUsage:m5.large``), taken from
            this row's line item -- distinct line items of the same interval
            (e.g. RDS instance vs. storage vs. IOPS) carry different values.
        operation: CUR operation (e.g. ``RunInstances``), from the line item.
        quantity: Real usage quantity for this line item (e.g. GB-month,
            request count) -- ``1.0`` only for genuinely per-hour items.
        rate: Per-unit rate for this line item. ``hourly_cost == quantity * rate``.
        pricing_unit: Unit the quantity/rate are denominated in (e.g. ``GB-Mo``).
        hourly_cost: Unblended cost for one hour of this line item.
        instance_type: Instance type from the pricing metadata, or ``""``.
        volume_type: Volume/storage type from the pricing metadata, or ``""``.
        memory_size: Memory attribute from the pricing metadata, or ``""``.
        billing_mode: Billing-mode attribute from the pricing metadata, or ``""``.
        lb_type: Load balancer type from the pricing metadata, or ``""``.
        interval_idx: Position of the source interval in the finalize-time
            ``intervals`` list. Threaded through the Polars expansion so each
            hourly row can be traced back to the interval's tags (a plain
            scalar column survives explode/sort unlike a variable-length tag
            tuple would), rather than a resource-id lookup, since one
            resource can carry different tags across different intervals.
    """

    resource_id: str
    account_id: str
    region: str
    start_time: datetime
    end_time: datetime
    product_code: str
    usage_type: str
    operation: str
    quantity: float
    rate: float
    pricing_unit: str
    hourly_cost: float
    instance_type: str
    volume_type: str
    memory_size: str
    billing_mode: str
    lb_type: str
    interval_idx: int


def _ensure_utc(timestamp: datetime) -> datetime:
    """Return the timestamp as an aware UTC datetime.

    Naive timestamps (scenario YAMLs without an explicit offset) are
    interpreted as UTC, matching the director's simulation clock.

    Args:
        timestamp: The timestamp to normalize.

    Returns:
        An equivalent timezone-aware UTC datetime.
    """
    if timestamp.tzinfo is None:
        return timestamp.replace(tzinfo=UTC)
    return timestamp.astimezone(UTC)


def customer_tags(resource: Resource | None) -> dict[str, str]:
    """Return a resource's customer-facing tags, excluding internal keys.

    Underscore-prefixed keys (``_cpu``, ``_memory``) are simulator sizing
    plumbing smuggled through tags by the legacy ECS path, not customer
    allocation data; they must never reach the bill. Delegates to
    :func:`curgen.billing_interval.filter_customer_tags`, the same filter the
    interval ledger uses to decide whether a tag mutation splits an interval,
    so both places agree on what counts as a customer tag.

    Args:
        resource: The resource whose tags to read, or ``None``.

    Returns:
        A new dict containing only non-underscore-prefixed tags.
    """
    if resource is None:
        return {}
    return filter_customer_tags(resource.tags)


def _interval_usage_items(
    interval: BillingInterval, pricing_loader: PricingLoader, interval_idx: int
) -> list[_IntervalUsage]:
    """Resolve one CUR usage row per decomposed line item for a billing interval.

    Combines two independent resolvers over the same interval:
    :func:`~curgen.expansion.get_interval_cur_metadata` for the *descriptive*
    attributes (product code, instance type, ...), which are constant across
    an interval's line items, and
    :func:`~curgen.expansion.get_interval_line_items` for the *priced* side
    (real quantity/unit/rate per component, e.g. RDS instance + storage +
    IOPS + backup). One :class:`_IntervalUsage` is emitted per line item, all
    sharing this interval's descriptive metadata and ``interval_idx`` (so
    they gather the same tags after expansion).

    Args:
        interval: The closed billing interval to resolve.
        pricing_loader: Loader for AWS pricing data.
        interval_idx: This interval's position in the finalize-time
            ``intervals`` list, threaded through so hourly rows can be traced
            back to the interval's tags after expansion.

    Returns:
        One resolved per-interval usage record per line item, in UTC.
    """
    meta = get_interval_cur_metadata(interval, pricing_loader)
    line_items = get_interval_line_items(interval, pricing_loader)
    start_time = _ensure_utc(interval.start_time)
    end_time = _ensure_utc(interval.end_time)
    return [
        _IntervalUsage(
            resource_id=interval.resource_id,
            account_id=interval.account_id,
            region=interval.region,
            start_time=start_time,
            end_time=end_time,
            product_code=meta.product_code,
            usage_type=item.usage_type,
            operation=item.operation,
            quantity=float(item.quantity),
            rate=float(item.rate),
            pricing_unit=item.unit,
            hourly_cost=float(item.cost),
            instance_type=meta.instance_type,
            volume_type=meta.volume_type,
            memory_size=meta.memory_size,
            billing_mode=meta.billing_mode,
            lb_type=meta.lb_type,
            interval_idx=interval_idx,
        )
        for item in line_items
    ]


_HOUR = timedelta(hours=1)

#: Rows rendered into one pyarrow table at a time. Rendering builds every
#: column of the 131-column schema, so it costs far more per row than the
#: hourly frame it reads; a quarter of a row group keeps that transient small
#: (measured on ``scale/10k_resources``: peak RSS 1.21 GB rendering whole
#: 262,144-row groups vs 0.72 GB at 65,536). It divides the row-group size, so
#: the writer still emits full row groups (see :func:`_rechunk`).
_RENDER_CHUNK_ROWS = DEFAULT_ROW_GROUP_SIZE // 4
_HOURLY_SORT_KEY = ["usage_start", "resource_id", "usage_type", "product_code"]
#: Columns of every block of rows handed to rendering, hourly or daily, in
#: one order so blocks can be concatenated.
_ROW_COLUMNS = [
    *(name for name in _INTERVAL_USAGE_DTYPE if name not in ("start_time", "end_time")),
    "usage_start",
    "usage_end",
]


def _anchored_intervals(usage: Sequence[_IntervalUsage]) -> pl.DataFrame:
    """Tabulate resolved intervals with their first billed hour.

    ``start_hour`` is the first hour boundary at or after ``start_time``. A
    mid-hour ``start_time`` (e.g. a resource going ``pending`` -> ``running``
    seconds after the hour tick) never bills the hour it lands in -- ground
    truth's hourly checkpoint takes a state snapshot at the boundary itself,
    before the transition, so that partial hour is dropped rather than
    prorated. Boundary-exact starts are unaffected. ``n_hours`` is the number
    of hourly rows the interval expands to; intervals that bill no hour at all
    (including one that starts and ends inside the same partial hour) are
    dropped here.

    Args:
        usage: Resolved interval usage records.

    Returns:
        One row per interval line item that bills at least one hour.
    """
    billable = [u for u in usage if u.start_time < u.end_time]
    df = pl.DataFrame([asdict(u) for u in billable], schema=_INTERVAL_USAGE_DTYPE)
    return (
        df.with_columns(start_hour=hourly_expansion_anchor_expr())
        .filter(pl.col("start_hour") < pl.col("end_time"))
        .with_columns(
            # Hour starts h with start_hour <= h < end_time: ceil((end - start_hour) / 1h).
            n_hours=(
                (pl.col("end_time") - pl.col("start_hour")).dt.total_microseconds()
                + (3_600_000_000 - 1)
            )
            // 3_600_000_000
        )
    )


def _window_width(intervals: pl.DataFrame, target_rows: int = DEFAULT_ROW_GROUP_SIZE) -> timedelta:
    """Width of an expansion window holding about ``target_rows`` rows at average density.

    Args:
        intervals: Anchored intervals from :func:`_anchored_intervals`.
        target_rows: Approximate rows per window.

    Returns:
        A whole number of hours, at least one.
    """
    if intervals.height == 0:
        return _HOUR
    first = cast("datetime", intervals["start_hour"].min())
    last = cast("datetime", intervals["end_time"].max())
    total_rows = cast("int", intervals["n_hours"].sum())
    span_hours = -(-(last - first) // _HOUR)
    return timedelta(hours=max(1, (target_rows * span_hours) // total_rows))


def _iter_hourly_windows(
    intervals: pl.DataFrame, start: datetime, end: datetime, width: timedelta
) -> Iterator[pl.DataFrame]:
    """Expand anchored intervals into the hourly rows of ``[start, end)``, one window at a time.

    Each interval bills the hours ``[start_hour, end_time)`` (see
    :func:`_anchored_intervals`). Rows are ordered by ``usage_start`` first,
    so splitting the timeline into consecutive windows and sorting each one
    gives exactly the rows, in exactly the order, of expanding and sorting
    everything at once -- without ever holding more than one window.
    Expanding the whole ledger in one go peaked at roughly six times the size
    of its own result (1.4 GB for 1.58M rows on ``scale/10k_resources``),
    which made it the run's memory ceiling. ``[start, end)`` is a billing
    period: windows never cross its edges, so each period's rows can be
    written to their own file.

    Args:
        intervals: Anchored intervals from :func:`_anchored_intervals`.
        start: First hour to emit (on the hour).
        end: Exclusive end of the hours to emit (on the hour).
        width: Window width, from :func:`_window_width`.

    Yields:
        Hourly rows for consecutive windows, each sorted by
        ``(usage_start, resource_id, usage_type, product_code)``. Empty
        windows are skipped.
    """
    window_start = start
    while window_start < end:
        window_end = min(window_start + width, end)
        lo = pl.lit(window_start, dtype=pl.Datetime("us", "UTC"))
        hi = pl.lit(window_end, dtype=pl.Datetime("us", "UTC"))
        rows = (
            intervals.lazy()
            .filter((pl.col("start_hour") < hi) & (pl.col("end_time") > lo))
            .with_columns(
                usage_start=pl.datetime_ranges(
                    pl.max_horizontal("start_hour", lo),
                    pl.min_horizontal("end_time", hi),
                    interval="1h",
                    closed="left",
                )
            )
            .explode("usage_start", empty_as_null=False)
            .drop_nulls("usage_start")
            .with_columns(usage_end=pl.col("usage_start") + pl.duration(hours=1))
            .select(_ROW_COLUMNS)
            .sort(_HOURLY_SORT_KEY)
            .collect()
        )
        if rows.height:
            yield rows
        window_start = window_end


_DAY = timedelta(days=1)

#: Columns a daily row is grouped by: every attribute that reaches a CUR
#: column, plus ``tag_set``. Grouping by ``rate`` keeps a mid-day price change
#: as two rows, each with ``cost == amount * rate``; grouping by ``tag_set``
#: keeps a mid-day tag change as two rows, each with its own tags.
_DAILY_GROUP_KEY = [
    "resource_id",
    "account_id",
    "region",
    "product_code",
    "usage_type",
    "operation",
    "rate",
    "pricing_unit",
    "instance_type",
    "volume_type",
    "memory_size",
    "billing_mode",
    "lb_type",
    "tag_set",
    "day",
]
#: Daily rows can share ``_HOURLY_SORT_KEY`` (a tag or rate change mid-day), so
#: their sort carries tie-breakers that make the order total, and with it
#: ``identity_line_item_id`` deterministic.
_DAILY_SORT_KEY = [*_HOURLY_SORT_KEY, "operation", "rate", "tag_set", "interval_idx"]


def _daily_rows(intervals: pl.DataFrame, start: datetime, end: datetime) -> pl.DataFrame:
    """Roll the hours ``[start, end)`` up into one row per day, without expanding to hours.

    Each interval's billed hours on each UTC day are counted directly:
    ``ceil((min(end_time, day_end) - max(start_hour, day)) / 1h)``, the same
    hours :func:`_iter_hourly_windows` would emit. Rows that share
    :data:`_DAILY_GROUP_KEY` are summed. ``usage_start`` / ``usage_end`` are
    clamped to the hours actually billed, not the whole day, so a partial day
    (a run starting at 20:00, a resource that lived four hours) never claims
    hours outside the simulation or the resource's life.

    Args:
        intervals: Anchored intervals from :func:`_anchored_intervals`, with
            a ``tag_set`` column.
        start: First hour to roll up (midnight, or the period start).
        end: Exclusive end (midnight).

    Returns:
        Daily rows, sorted by :data:`_DAILY_SORT_KEY`. ``quantity`` and
        ``hourly_cost`` hold the day's totals.
    """
    lo = pl.lit(start, dtype=pl.Datetime("us", "UTC"))
    hi = pl.lit(end, dtype=pl.Datetime("us", "UTC"))
    first = pl.max_horizontal("start_hour", lo)
    last = pl.min_horizontal("end_time", hi)
    return (
        intervals.lazy()
        .filter((pl.col("start_hour") < hi) & (pl.col("end_time") > lo))
        .with_columns(
            day=pl.datetime_ranges(first.dt.truncate("1d"), last, interval="1d", closed="left")
        )
        .explode("day", empty_as_null=False)
        .drop_nulls("day")
        .with_columns(
            day_lo=pl.max_horizontal(first, "day"),
            day_hi=pl.min_horizontal(last, pl.col("day") + pl.duration(days=1)),
        )
        .with_columns(
            hours=(
                (pl.col("day_hi") - pl.col("day_lo")).dt.total_microseconds() + (3_600_000_000 - 1)
            )
            // 3_600_000_000
        )
        .filter(pl.col("hours") > 0)
        .with_columns(day_end=pl.col("day_lo") + pl.duration(hours=1) * pl.col("hours"))
        .group_by(_DAILY_GROUP_KEY)
        .agg(
            quantity=(pl.col("quantity") * pl.col("hours")).sum(),
            hourly_cost=(pl.col("hourly_cost") * pl.col("hours")).sum(),
            interval_idx=pl.col("interval_idx").min(),
            usage_start=pl.col("day_lo").min(),
            usage_end=pl.col("day_end").max(),
        )
        .sort(_DAILY_SORT_KEY)
        .select(_ROW_COLUMNS)
        .collect()
    )


def hourly_cutoff(sim_end: datetime, hourly_window_days: int) -> datetime:
    """Start of the hourly-detail window when aggregation is on.

    The last ``hourly_window_days`` UTC days before the simulation ends stay
    hourly. Everything earlier is rolled up to daily rows. The rule is the one
    the pre-CUR 2.0 writer used.

    Args:
        sim_end: Exclusive simulation end.
        hourly_window_days: Days of hourly detail to keep.

    Returns:
        Midnight UTC; rows starting before it are rolled up.
    """
    end = _ensure_utc(sim_end)
    return end.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(
        days=hourly_window_days
    )


def calendar_billing_periods(start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
    """Calendar months overlapping the simulation window ``[start, end)``.

    AWS bills by calendar month, and CUR 2.0 partitions its export by that
    billing period. A run ending exactly at a month boundary does not touch
    the next month.

    Args:
        start: Simulation start.
        end: Exclusive simulation end.

    Returns:
        ``(month_start, next_month_start)`` pairs in order, full calendar
        months even when the run covers only part of one. At least one pair.
    """
    month = _ensure_utc(start).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    end = _ensure_utc(end)
    periods: list[tuple[datetime, datetime]] = []
    while True:
        following = month.replace(year=month.year + month.month // 12, month=month.month % 12 + 1)
        periods.append((month, following))
        if following >= end:
            return periods
        month = following


def invoice_id_for(seed: int, period_start: datetime) -> str:
    """Deterministic invoice ID for one billing period: AWS invoices monthly.

    Shared by the CUR 2.0 and FOCUS renderers so the same month carries the
    same invoice in both.

    Args:
        seed: The scenario seed.
        period_start: Start of the billing period (first of the month).

    Returns:
        ``curgen-<seed>-<YYYYMM>``.
    """
    return f"curgen-{seed}-{period_start:%Y%m}"


def billing_period_partition(period_start: datetime) -> str:
    """The CUR 2.0 partition directory name for a billing period, e.g. ``BILLING_PERIOD=2024-01``."""
    return f"BILLING_PERIOD={period_start:%Y-%m}"


_ISO_FORMAT = "%Y-%m-%dT%H:%M:%SZ"

# The physical layout of a CUR 2.0 ``mapmap<string, string>`` column: pyarrow
# has no direct list<struct> -> map cast (raises ArrowNotImplementedError).
# ``resource_tags`` is built in this list<struct<key, value>> shape and
# reinterpreted via :func:`_map_array_from_struct_list` (``product`` is built
# a different, cheaper way -- see :func:`_product_map_column`).
_MAP_VALUE_TYPE = pa.map_(pa.string(), pa.string())
_TAG_LIST_STRUCT_TYPE = pa.list_(
    pa.struct([pa.field("key", pa.string(), nullable=False), pa.field("value", pa.string())])
)

# Candidate (map key, source column) pairs for the ``product`` column, in the
# fixed order CUR 2.0 consumers see the attributes in. Order matters for
# equivalence: a map column is logically an ordered list of entries.
_PRODUCT_MAP_FIELDS: tuple[tuple[str, str], ...] = (
    ("instanceType", "instance_type"),
    ("instanceFamily", "product_instance_family"),
    ("instanceSKU", "product_instance_sku"),
    ("regionCode", "region"),
    ("location", "product_location"),
    ("locationType", "product_location_type"),
    ("servicecode", "product_code"),
    ("sku", "product_sku"),
    ("operation", "product_operation"),
    ("usagetype", "usage_type"),
    ("pricingUnit", "product_pricing_unit"),
    ("productFamily", "product_product_family"),
    ("loadbalancerType", "lb_type"),
    ("volumeType", "volume_type"),
    ("storageClass", "product_storage_class"),
    ("memory", "memory_size"),
    ("billingMode", "billing_mode"),
)


def _map_array_from_struct_list(column: pa.Array[Any] | pa.ChunkedArray[Any]) -> pa.Array[Any]:
    """Reinterpret a list<struct<key, value>> array as a pyarrow ``map`` array.

    pyarrow's ``cast`` does not support list<struct> -> map directly, so this
    threads the list array's offsets/keys/items through :class:`pyarrow.MapArray`
    by hand. A *null* list entry survives as a null map (not an empty one) --
    this is what lets :func:`_resource_tags_column`, the only caller, encode
    "no tags" as a null map, matching the pre-Polars ``list(tags) or None``.
    (``_product_map_column`` needs the opposite behavior -- a row with no
    applicable attributes must stay an empty, valid map, matching the
    pre-Polars ``[(name, value) for ... if value]`` which returned ``[]`` --
    so it builds its map array directly instead of routing through here.)

    Args:
        column: A list<struct<key, value>> array (or chunked array).

    Returns:
        The equivalent ``map<string, string>`` array.
    """
    combined = column.combine_chunks() if isinstance(column, pa.ChunkedArray) else column
    # pyarrow-stubs types Array.cast()'s return as a generic Array, never the
    # concrete subclass the target type implies -- it is a ListArray here
    # because _TAG_LIST_STRUCT_TYPE is a list type.
    listlike = cast("pa.ListArray[Any]", combined.cast(_TAG_LIST_STRUCT_TYPE))
    # Same stub limitation: ListArray.values is typed as a bare Array, but a
    # list<struct<...>> array's flattened values are always a StructArray.
    flat = cast(pa.StructArray, listlike.values)
    # Both from_arrays overloads require Int64Array offsets; pyarrow actually
    # accepts the Int32Array that ListArray.offsets returns (verified at
    # runtime -- pyarrow.MapArray.from_arrays(pa.array([0, 1, 3], type=pa.int32()), ...)
    # succeeds), so no overload can match this call in the stubs.
    map_array = cast(
        "pa.Array[Any]",
        pa.MapArray.from_arrays(  # type: ignore[call-overload]
            listlike.offsets,
            flat.field("key"),
            flat.field("value"),
        ),
    )
    if listlike.null_count:
        # if_else's stub return type is bare Any (ArrayLike/ScalarLike are
        # both `TypeAlias = Any`), so this needs the same explicit cast.
        map_array = cast(
            "pa.Array[Any]",
            pc.if_else(listlike.is_null(), pa.scalar(None, type=_MAP_VALUE_TYPE), map_array),
        )
    return map_array


def _product_map_column(hourly: pl.DataFrame) -> pa.Array[Any]:
    """Vectorized replacement for the old per-row ``_product_map_entries``.

    Only attributes with a non-empty value appear in the map, matching CUR 2.0
    map semantics ("a product attribute only appears ... if it has a value
    that applies to the specific line item"). Builds one optional key and one
    optional value per candidate attribute (present only when that row's
    source column is non-empty), concatenates each side in
    :data:`_PRODUCT_MAP_FIELDS` order, and constructs the ``map`` array
    directly from the resulting parallel keys/values list columns' flat
    values and shared offsets -- entirely in Polars/pyarrow expressions, with
    no per-row Python work.

    Building this as two parallel ``list[str]`` columns (rather than one
    ``list[struct{key, value}]`` column processed by
    :func:`_map_array_from_struct_list`) is a deliberate, measured choice:
    struct construction under ``pl.concat_list`` benchmarked roughly 6x
    slower here (list<struct> forces Polars off its columnar fast path),
    while the two-list form keeps every step columnar. The two list columns
    are guaranteed row-for-row length-parallel because both are built from
    the exact same non-empty predicate, in the same field order, so slicing
    the values array by the keys array's offsets is safe.

    Args:
        hourly: The hourly rows chunk, with the product-attribute columns
            from :data:`_PRODUCT_MAP_FIELDS` (including the derived ones).

    Returns:
        The ``product`` column as a ``map<string, string>`` pyarrow array.
    """
    key_lists = [
        pl.when(pl.col(source) != "").then(pl.lit(key)).otherwise(None)
        for key, source in _PRODUCT_MAP_FIELDS
    ]
    value_lists = [
        pl.when(pl.col(source) != "").then(pl.col(source)).otherwise(None)
        for _, source in _PRODUCT_MAP_FIELDS
    ]
    out = hourly.select(
        keys=pl.concat_list(key_lists).list.drop_nulls(),
        values=pl.concat_list(value_lists).list.drop_nulls(),
    )
    keys_arrow = out["keys"].to_arrow()
    values_arrow = out["values"].to_arrow()
    # Both columns are Polars list[str] columns, so .to_arrow() always yields
    # a (possibly chunked) ListArray of strings; combine_chunks() + cast make
    # that concrete for pyarrow-stubs, which otherwise types .to_arrow() and
    # Array.cast() as a bare Array (see _map_array_from_struct_list).
    keys_combined = cast(
        "pa.ListArray[Any]",
        keys_arrow.combine_chunks() if isinstance(keys_arrow, pa.ChunkedArray) else keys_arrow,
    )
    values_combined = cast(
        "pa.ListArray[Any]",
        values_arrow.combine_chunks()
        if isinstance(values_arrow, pa.ChunkedArray)
        else values_arrow,
    )
    offsets = keys_combined.offsets.cast(pa.int32())
    flat_keys = keys_combined.values.cast(pa.string())
    flat_values = values_combined.values.cast(pa.string())
    # Both from_arrays overloads require Int64Array offsets; pyarrow actually
    # accepts Int32Array offsets (verified at runtime -- see the identical
    # note in _map_array_from_struct_list), so no overload can match here.
    return cast(
        "pa.Array[Any]",
        pa.MapArray.from_arrays(  # type: ignore[call-overload]
            offsets,
            flat_keys,
            flat_values,
        ),
    )


def _tags_per_interval_array(
    tags_by_interval: Mapping[int, tuple[tuple[str, str], ...]],
    *,
    prefix: str = "",
) -> pa.Array[Any]:
    """Build a dense, interval-indexed list<struct> array of customer tags.

    ``tags_by_interval`` keys are contiguous ``0..len(intervals) - 1``
    (:meth:`CUR2Observer.finalize` builds it via ``enumerate``), so a plain
    Python list indexed by position round-trips through
    :func:`pyarrow.compute.take` keyed by each hourly row's ``interval_idx`` --
    gathering per-hourly-row tags without any per-row Python dict lookups. An
    interval with no customer tags becomes ``None`` here (not an empty list)
    so it survives the gather and the map conversion as a null map entry,
    matching the pre-Polars ``list(tags) or None``.

    Args:
        tags_by_interval: Filtered, sorted customer tags keyed by
            ``interval_idx``.
        prefix: Prepended to every key. CUR 2.0's ``resource_tags`` uses
            ``user_`` and its combined ``tags`` column uses ``resourceTags/``.

    Returns:
        A list<struct<key, value>> array of length ``len(tags_by_interval)``
        (0 if empty), indexable by ``interval_idx``.
    """
    size = (max(tags_by_interval) + 1) if tags_by_interval else 0
    dense: list[list[tuple[str, str]] | None] = [None] * size
    for idx, tags in tags_by_interval.items():
        dense[idx] = [(f"{prefix}{key}", value) for key, value in tags] if tags else None
    return pa.array(dense, type=_TAG_LIST_STRUCT_TYPE)


def _resource_tags_column(hourly: pl.DataFrame, tags_per_interval: pa.Array[Any]) -> pa.Array[Any]:
    """Vectorized per-row tag map, gathered by ``interval_idx``.

    Args:
        hourly: The hourly rows chunk, with an ``interval_idx`` column.
        tags_per_interval: The dense per-interval tags array from
            :func:`_tags_per_interval_array` (built once per :func:`_iter_cur2_tables`
            call and reused across chunks).

    Returns:
        The tag column as a ``map<string, string>`` pyarrow array.
    """
    gathered = pc.take(tags_per_interval, hourly["interval_idx"].to_arrow())
    return _map_array_from_struct_list(gathered)


def _formatted_rate_column(value_array: pa.Array[Any]) -> pa.Array[Any]:
    """Format a float column as ``f"{value:.10f}"`` strings, vectorized.

    Used for both the per-unit ``rate`` columns and the total-cost columns,
    which are formatted the same way in CUR 2.0 output. Preserves Python's
    ``:.10f`` formatting exactly -- pyarrow's numeric formatting paths (a
    ``decimal128`` cast + string cast) were checked empirically against it
    and diverge on edge cases such as zero and very small magnitudes (``0.0``
    casts to ``"0E-10"``, not ``"0.0000000000"``), so there is no fully
    vectorized pyarrow equivalent to fall back to. Instead of formatting
    every row, this dictionary-encodes the column (rates are a small,
    per-line-item set of base values, so distinct values number in the
    dozens even when there are hundreds of thousands of hourly rows), formats
    only the unique values in Python, and gathers the formatted strings back
    by dictionary index -- exact by construction, since each index maps back
    to the identical float bit pattern that would have been formatted
    directly.

    Args:
        value_array: A pyarrow float64 array.

    Returns:
        The formatted strings, one per row of ``value_array``.
    """
    # pyarrow-stubs types dictionary_encode() as returning its input's exact
    # type (a TypeVar preserving the argument type); at runtime it always
    # returns a DictionaryArray regardless of the input array's type.
    dictionary = cast("pa.DictionaryArray[Any, Any]", pc.dictionary_encode(value_array))
    formatted = pa.array(
        [f"{value:.10f}" for value in dictionary.dictionary.to_pylist()], type=pa.string()
    )
    return pc.take(formatted, dictionary.indices)


def _hashed_id_column(
    frame: pl.DataFrame,
    columns: tuple[str, ...],
    *,
    salt: str,
    length: int,
) -> pl.Series:
    """Build an opaque, deterministic ID from one or more string columns.

    AWS's ``product_sku``, ``product_instanceSKU``, ``pricing_rate_code`` and
    ``pricing_rate_id`` are opaque identifiers. CURGen derives a stable
    SHA-1-based identifier from the inputs AWS documents (a SKU is
    ``ProductCode + UsageType + Operation``; a rate ID identifies a rate
    dimension). Hashing only the distinct combinations keeps this cheap even
    on a multi-million-row run.

    Args:
        frame: Frame containing the source columns.
        columns: Column names whose values define the identifier.
        salt: Namespace string so different ID families never collide.
        length: Number of hex characters to keep.

    Returns:
        A string Series with one identifier per row.
    """
    key = frame.select(
        pl.concat_str([pl.col(name) for name in columns], separator="|").alias("__key")
    )["__key"]
    encoded = cast("pa.DictionaryArray[Any, Any]", pc.dictionary_encode(key.to_arrow()))
    ids = [
        None
        if value is None
        else hashlib.sha1(f"{salt}|{value}".encode()).hexdigest()[:length].upper()
        for value in encoded.dictionary.to_pylist()
    ]
    mapped = pa.array(ids, type=pa.string())
    return cast("pl.Series", pl.from_arrow(pc.take(mapped, encoded.indices)))


def _with_derived_product_columns(
    hourly: pl.DataFrame, formatted_rates: pa.Array[Any]
) -> pl.DataFrame:
    """Add the CUR 2.0 product/pricing columns that are derived from a row.

    These are the columns AWS populates that CURGen can compute from data it
    already has: location mirrors the region, operation and pricing unit mirror
    the line item, the instance family comes from the instance type, SKUs and
    rate IDs are stable hashes, and the legal entity and availability zone are
    constants for the simulated seller/zone model. The columns are added once
    per rendered chunk and consumed by both the scalar columns and the
    ``product`` map.

    Args:
        hourly: The hourly rows chunk.
        formatted_rates: The chunk's ``line_item_unblended_rate`` strings, used
            so rate IDs hash exactly the rate value that is rendered.

    Returns:
        The frame with the derived columns added.
    """
    family = (
        pl.when(
            (pl.col("product_code") == "AmazonEC2")
            & pl.col("usage_type").str.starts_with("NatGateway")
        )
        .then(pl.lit("NAT Gateway"))
        .otherwise(
            pl.col("product_code").replace_strict(
                _PRODUCT_FAMILY_BY_PRODUCT_CODE, default=None, return_dtype=pl.String
            )
        )
    )
    enriched = hourly.with_columns(
        product_location=pl.col("region"),
        product_location_type=pl.lit(_DEFAULT_LOCATION_TYPE),
        product_operation=pl.col("operation"),
        product_pricing_unit=pl.col("pricing_unit"),
        # db.r5.xlarge -> db.r5, cache.r5.large -> cache.r5, m5.large -> m5.
        product_instance_family=pl.when(pl.col("instance_type") != "")
        .then(pl.col("instance_type").str.extract(r"^((?:db|cache)\.[^.]+|[^.]+)"))
        .otherwise(None),
        product_product_family=family,
        product_storage_class=pl.when(pl.col("product_code") == "AmazonS3")
        .then(
            pl.col("volume_type").replace_strict(
                _S3_STORAGE_CLASS, default=None, return_dtype=pl.String
            )
        )
        .otherwise(None),
        line_item_availability_zone=pl.when(
            pl.col("product_code").is_in(sorted(_ZONAL_PRODUCT_CODES)) & (pl.col("region") != "")
        )
        .then(pl.col("region") + "a")
        .otherwise(None),
        rate_str=cast("pl.Series", pl.from_arrow(formatted_rates)).alias("rate_str"),
    )
    enriched = enriched.with_columns(
        product_sku=_hashed_id_column(
            enriched, ("product_code", "usage_type", "operation"), salt="sku", length=16
        ),
        _instance_sku=_hashed_id_column(
            enriched, ("product_code", "instance_type", "region"), salt="instance-sku", length=16
        ),
    )
    enriched = enriched.with_columns(
        product_instance_sku=pl.when(pl.col("instance_type") != "")
        .then(pl.col("_instance_sku"))
        .otherwise(None),
        pricing_rate_code=_hashed_id_column(
            enriched, ("product_sku", "rate_str", "pricing_unit"), salt="rate-code", length=16
        ),
    )
    enriched = enriched.with_columns(
        pricing_rate_id=_hashed_id_column(
            enriched, ("product_sku", "rate_str", "pricing_unit"), salt="rate-id", length=20
        ),
    )
    return enriched.drop("_instance_sku")


def _build_cur2_table(
    hourly: pl.DataFrame,
    *,
    tags_per_interval: pa.Array[Any],
    all_tags_per_interval: pa.Array[Any],
    account_names: Mapping[str, str],
    payer_account_ids: Mapping[str, str],
    billing_period: tuple[datetime, datetime],
    invoice_id: str,
    row_offset: int = 0,
) -> pa.Table:
    """Assemble a slice of hourly rows into a pyarrow table with the pinned schema.

    Every column is built from Polars/pyarrow expressions over the whole
    chunk rather than per-row Python loops, with two narrow exceptions kept
    as (bounded) Python work: :func:`_formatted_rate_column`'s per-unique-value
    formatting (there is no vectorized equivalent that matches Python's
    ``:.10f`` formatting exactly -- see its docstring), and
    :func:`_tags_per_interval_array`'s per-interval (not per-hourly-row) dense
    array build, done once in :func:`_iter_cur2_tables` and reused here.

    Args:
        hourly: A (possibly sliced) chunk of the hourly rows produced by
            :func:`_iter_hourly_windows`. The frame is expected to already be
            sorted; this function does not re-sort it.
        tags_per_interval: The dense per-interval ``user_``-prefixed tags
            array from :func:`_tags_per_interval_array`, gathered by this
            chunk's ``interval_idx`` values into ``resource_tags``.
        all_tags_per_interval: The same tags with the ``resourceTags/`` prefix
            that CUR 2.0's combined ``tags`` column requires.
        account_names: Account display names keyed by account ID.
        payer_account_ids: Effective payer account ID keyed by member
            account ID (see :func:`curgen.scenario.resolve_payer_account_ids`).
        billing_period: The (start, end) of the billing period (sim window).
        invoice_id: Deterministic invoice ID for this run.
        row_offset: Number of rows already emitted in prior chunks, so
            ``identity_line_item_id`` continues ``1..n`` across the whole
            file rather than restarting at 1 for each chunk.

    Returns:
        A pyarrow table with exactly the pinned CUR 2.0 schema; columns this
        renderer does not populate are null.
    """
    n = hourly.height
    period_start, period_end = (
        _ensure_utc(billing_period[0]),
        _ensure_utc(billing_period[1]),
    )

    rates = _formatted_rate_column(hourly["rate"].to_arrow())
    hourly = _with_derived_product_columns(hourly, rates)
    resource_ids = hourly["resource_id"].to_arrow().cast(pa.string())
    account_ids = hourly["account_id"].to_arrow().cast(pa.string())
    product_codes = hourly["product_code"].to_arrow().cast(pa.string())
    usage_types = hourly["usage_type"].to_arrow().cast(pa.string())
    region_codes = hourly["region"].to_arrow().cast(pa.string())
    starts = hourly["usage_start"].to_arrow()
    ends = hourly["usage_end"].to_arrow()
    cost_array = hourly["hourly_cost"].to_arrow()
    quantity_array = hourly["quantity"].to_arrow()
    pricing_unit_col = hourly["pricing_unit"].to_arrow().cast(pa.string())
    operation_col = hourly["operation"].to_arrow().cast(pa.string())

    derived = hourly.select(
        identity_line_item_id=pl.int_range(row_offset + 1, row_offset + n + 1, dtype=pl.Int64).cast(
            pl.Utf8
        ),
        identity_time_interval=pl.format(
            "{}/{}",
            pl.col("usage_start").dt.strftime(_ISO_FORMAT),
            pl.col("usage_end").dt.strftime(_ISO_FORMAT),
        ),
        product_instance_type=pl.when(pl.col("instance_type") == "")
        .then(None)
        .otherwise(pl.col("instance_type")),
        account_name=pl.col("account_id").replace_strict(
            dict(account_names), default=None, return_dtype=pl.String
        ),
        payer_account_id=pl.col("account_id").replace_strict(
            dict(payer_account_ids), default=None, return_dtype=pl.String
        ),
    )
    identity_line_item_id = derived["identity_line_item_id"].to_arrow().cast(pa.string())
    identity_time_interval = derived["identity_time_interval"].to_arrow().cast(pa.string())
    product_instance_type = derived["product_instance_type"].to_arrow().cast(pa.string())
    account_names_col = derived["account_name"].to_arrow().cast(pa.string())
    payer_account_ids_col = derived["payer_account_id"].to_arrow().cast(pa.string())
    payer_account_names_col = (
        derived.select(
            payer_account_name=pl.col("payer_account_id").replace_strict(
                dict(account_names), default=None, return_dtype=pl.String
            )
        )["payer_account_name"]
        .to_arrow()
        .cast(pa.string())
    )

    availability_zone_col = hourly["line_item_availability_zone"].to_arrow().cast(pa.string())
    product_instance_sku_col = hourly["product_instance_sku"].to_arrow().cast(pa.string())
    product_instance_family_col = hourly["product_instance_family"].to_arrow().cast(pa.string())
    product_location_col = hourly["product_location"].to_arrow().cast(pa.string())
    product_location_type_col = hourly["product_location_type"].to_arrow().cast(pa.string())
    product_operation_col = hourly["product_operation"].to_arrow().cast(pa.string())
    product_pricing_unit_col = hourly["product_pricing_unit"].to_arrow().cast(pa.string())
    product_product_family_col = hourly["product_product_family"].to_arrow().cast(pa.string())
    product_sku_col = hourly["product_sku"].to_arrow().cast(pa.string())
    pricing_rate_code_col = hourly["pricing_rate_code"].to_arrow().cast(pa.string())
    pricing_rate_id_col = hourly["pricing_rate_id"].to_arrow().cast(pa.string())
    tags_col = _resource_tags_column(hourly, all_tags_per_interval)

    data: dict[str, Any] = {
        "bill_bill_type": [_DEFAULT_BILL_TYPE] * n,
        "bill_billing_entity": [_DEFAULT_BILLING_ENTITY] * n,
        "bill_billing_period_end_date": [period_end] * n,
        "bill_billing_period_start_date": [period_start] * n,
        "bill_invoice_id": [invoice_id] * n,
        "bill_invoicing_entity": [_DEFAULT_INVOICING_ENTITY] * n,
        "bill_payer_account_id": payer_account_ids_col,
        "bill_payer_account_name": payer_account_names_col,
        "identity_line_item_id": identity_line_item_id,
        "identity_time_interval": identity_time_interval,
        "line_item_availability_zone": availability_zone_col,
        "line_item_blended_cost": cost_array,
        "line_item_blended_rate": rates,
        "line_item_currency_code": [_DEFAULT_CURRENCY] * n,
        "line_item_legal_entity": [_DEFAULT_LEGAL_ENTITY] * n,
        "line_item_line_item_type": [_DEFAULT_LINE_ITEM_TYPE] * n,
        "line_item_net_unblended_cost": cost_array,
        "line_item_net_unblended_rate": rates,
        "line_item_operation": operation_col,
        "line_item_product_code": product_codes,
        "line_item_resource_id": resource_ids,
        "line_item_unblended_cost": cost_array,
        "line_item_unblended_rate": rates,
        "line_item_usage_account_id": account_ids,
        "line_item_usage_account_name": account_names_col,
        "line_item_usage_amount": quantity_array,
        "line_item_usage_end_date": ends,
        "line_item_usage_start_date": starts,
        "line_item_usage_type": usage_types,
        "pricing_currency": [_DEFAULT_CURRENCY] * n,
        "pricing_public_on_demand_cost": cost_array,
        "pricing_public_on_demand_rate": rates,
        "pricing_rate_code": pricing_rate_code_col,
        "pricing_rate_id": pricing_rate_id_col,
        "pricing_term": [_DEFAULT_PRICING_TERM] * n,
        "pricing_unit": pricing_unit_col,
        "product": _product_map_column(hourly),
        "product_instanceSKU": product_instance_sku_col,
        "product_instance_family": product_instance_family_col,
        "product_instance_type": product_instance_type,
        "product_location": product_location_col,
        "product_location_type": product_location_type_col,
        "product_operation": product_operation_col,
        "product_pricing_unit": product_pricing_unit_col,
        "product_product_family": product_product_family_col,
        "product_region_code": region_codes,
        "product_servicecode": product_codes,
        "product_sku": product_sku_col,
        "product_usagetype": usage_types,
        "resource_tags": _resource_tags_column(hourly, tags_per_interval),
        "tags": tags_col,
    }
    schema = cur2_schema()
    for name in schema.names:
        data.setdefault(name, pa.nulls(n, type=schema.field(name).type))
    return pa.Table.from_pydict(data, schema=schema)


def _rechunk(frames: Iterable[pl.DataFrame], size: int) -> Iterator[pl.DataFrame]:
    """Re-cut a stream of frames into frames of exactly ``size`` rows (the last may be short).

    The Parquet writer flushes a row group once it holds ``row_group_size``
    rows, writing everything it has buffered. Feeding it equal pieces that
    divide the row-group size makes every row group exactly that size, so the
    file's layout depends on the total row count alone -- not on where the
    expansion windows happened to fall.

    Args:
        frames: Frames to re-cut, in order.
        size: Rows per output frame.

    Yields:
        Frames of ``size`` rows, then one shorter frame with whatever is left.
    """
    pending: pl.DataFrame | None = None
    for frame in frames:
        pending = frame if pending is None else pl.concat([pending, frame], rechunk=False)
        whole = (pending.height // size) * size
        for start in range(0, whole, size):
            yield pending.slice(start, size)
        pending = pending.slice(whole)
    if pending is not None and pending.height:
        yield pending


def _iter_cur2_tables(
    windows: Iterable[pl.DataFrame],
    *,
    tags_by_interval: Mapping[int, tuple[tuple[str, str], ...]],
    account_names: Mapping[str, str],
    payer_account_ids: Mapping[str, str],
    billing_period: tuple[datetime, datetime],
    invoice_id: str,
    row_offset: int = 0,
    chunk_size: int = _RENDER_CHUNK_ROWS,
) -> Iterator[pa.Table]:
    """Lazily build one pyarrow table per chunk of hourly rows.

    Re-cuts the windows from :func:`_iter_hourly_windows` into chunks of
    exactly ``chunk_size`` rows (see :func:`_rechunk`) and threads a running
    row offset through so ``identity_line_item_id`` stays ``1..n`` across the
    whole run. Only one window and one rendered chunk are resident at a time.
    ``tags_by_interval`` is converted to two dense per-interval arrays once, up
    front (``user_`` for ``resource_tags``, ``resourceTags/`` for ``tags``), and
    reused by every chunk's gather.

    Args:
        windows: Consecutive, individually sorted blocks of hourly rows from
            :func:`_iter_hourly_windows`.
        tags_by_interval: Filtered, sorted customer tags keyed by
            ``interval_idx``.
        account_names: Account display names keyed by account ID.
        payer_account_ids: Effective payer account ID keyed by member
            account ID (see :func:`curgen.scenario.resolve_payer_account_ids`).
        billing_period: The (start, end) of the billing period (sim window).
        invoice_id: Deterministic invoice ID for this run.
        row_offset: Rows already emitted in earlier billing periods, so
            ``identity_line_item_id`` is unique across the whole run.
        chunk_size: Rows per rendered table; must divide the writer's
            row-group size.

    Yields:
        One pyarrow table per chunk, in row order. Yields nothing when there
        are no windows.
    """
    tags_per_interval = _tags_per_interval_array(tags_by_interval, prefix="user_")
    all_tags_per_interval = _tags_per_interval_array(tags_by_interval, prefix="resourceTags/")
    offset = row_offset
    for chunk in _rechunk(windows, chunk_size):
        yield _build_cur2_table(
            chunk,
            tags_per_interval=tags_per_interval,
            all_tags_per_interval=all_tags_per_interval,
            account_names=account_names,
            payer_account_ids=payer_account_ids,
            billing_period=billing_period,
            invoice_id=invoice_id,
            row_offset=offset,
        )
        offset += chunk.height


class CUR2Observer(Observer):
    """Observer that renders the billing-interval ledger into CUR 2.0 Parquet.

    Unlike the legacy :class:`~curgen.observers.cur.CURObserver`, which writes
    rows at each hour boundary, this observer is ledger-driven: it performs no
    per-event work and, at finalize time, expands every closed billable
    interval into hourly CUR 2.0 rows and writes one Parquet file per
    calendar-month billing period, each with the full pinned schema. The director closes all active intervals at simulation
    end before calling ``finalize()``, so the ledger contains the complete
    billing history at render time.

    Attributes:
        output_dir: Directory where the CUR 2.0 output will be written.
        world_state: Reference to the shared WorldState container.
        pricing_loader: Loader for AWS pricing data.
        interval_ledger: The interval ledger holding closed billing intervals.
    """

    def __init__(
        self,
        output_dir: Path,
        world_state: WorldState,
        pricing_loader: PricingLoader,
        interval_ledger: IntervalLedger,
        scenario: ScenarioConfig,
    ) -> None:
        """Initialize the CUR 2.0 observer.

        Args:
            output_dir: Directory where CUR 2.0 Parquet will be written.
            world_state: Reference to the shared WorldState container.
            pricing_loader: Loader for AWS pricing data.
            interval_ledger: The director's interval ledger to render from.
            scenario: The scenario being simulated; supplies the seed, the
                simulation window (and so the billing periods) and the
                account names.
        """
        super().__init__(output_dir, world_state)
        self.pricing_loader = pricing_loader
        self.interval_ledger = interval_ledger
        self._seed = scenario.seed
        sim_start = _ensure_utc(scenario.simulation.start_date)
        sim_end = sim_start + timedelta(hours=scenario.simulation.duration_hours)
        self._billing_periods = calendar_billing_periods(sim_start, sim_end)
        cur_config = scenario.output.cur
        #: Rows starting before this are rolled up to daily; ``None`` keeps
        #: everything hourly (``--fidelity full``, the default).
        self._hourly_cutoff: datetime | None = (
            hourly_cutoff(sim_end, cur_config.hourly_window_days)
            if cur_config.aggregation_enabled
            else None
        )
        self._account_names: dict[str, str] = {
            account.id: account.name for account in scenario.simulation.accounts
        }
        self._payer_account_ids: dict[str, str] = resolve_payer_account_ids(
            scenario.simulation.accounts
        )

    def invoice_id(self, period_start: datetime) -> str:
        """Deterministic invoice ID for one billing period (see :func:`invoice_id_for`).

        Args:
            period_start: Start of the billing period (first of the month).

        Returns:
            ``curgen-<seed>-<YYYYMM>``.
        """
        return invoice_id_for(self._seed, period_start)

    def on_state_change(
        self,
        resource: Resource,
        old_state: ResourceState,  # noqa: ARG002 - observer protocol argument
        new_state: ResourceState,  # noqa: ARG002 - observer protocol argument
        timestamp: datetime,  # noqa: ARG002 - observer protocol argument
    ) -> None:
        """Handle a resource state change event.

        Rendering is ledger-driven and happens at finalize; state changes are
        already reflected in the interval ledger by the director, so this is a
        no-op.

        Args:
            resource: The resource that changed state.
            old_state: The previous state of the resource.
            new_state: The new state of the resource.
            timestamp: The simulation time when the change occurred.
        """

    def on_hour_boundary(
        self,
        hour: int,  # noqa: ARG002 - observer protocol argument
        timestamp: datetime,  # noqa: ARG002 - observer protocol argument
    ) -> None:
        """Handle an hour boundary event.

        No per-hour work is needed: intervals are expanded to hourly rows at
        finalize time from the ledger.

        Args:
            hour: The simulation hour that is beginning.
            timestamp: The simulation time at the hour boundary.
        """

    def on_tag_change(
        self,
        resource: Resource,  # noqa: ARG002 - observer protocol argument
        old_tags: dict[str, str],  # noqa: ARG002 - observer protocol argument
        new_tags: dict[str, str],  # noqa: ARG002 - observer protocol argument
        timestamp: datetime,  # noqa: ARG002 - observer protocol argument
    ) -> None:
        """Handle a resource tag change event.

        No-op here: the director records tag changes against the interval
        ledger itself (``FluxDirector._notify_tag_change``), closing and
        reopening the active interval with the new tags. Rendering at
        finalize reads tags off each closed interval, so this observer needs
        no per-event bookkeeping of its own.

        Args:
            resource: The resource whose tags changed.
            old_tags: The previous tags of the resource.
            new_tags: The new tags of the resource.
            timestamp: The simulation time when the change occurred.
        """

    def finalize(self) -> None:
        """Render all closed billable intervals, one Parquet file per billing period.

        With ``output.cur.aggregation_enabled``, usage before the last
        ``hourly_window_days`` days is rolled up to one row per day (see
        :func:`_daily_rows`). Otherwise every row is hourly.

        Expands the ledger's closed intervals into hourly rows, decorates them
        with bill, identity, product and resource-tag columns, and writes each
        calendar month's rows, with the full pinned schema, to
        ``cur2/data/BILLING_PERIOD=YYYY-MM/`` plus a manifest under
        ``cur2/metadata/BILLING_PERIOD=YYYY-MM/``. A row belongs to the month
        its usage starts in. Every month the run touches gets a file, empty
        or not.
        """
        intervals = [
            interval for interval in self.interval_ledger.closed_intervals if interval.is_billable
        ]
        usage = [
            item
            for idx, interval in enumerate(intervals)
            for item in _interval_usage_items(interval, self.pricing_loader, idx)
        ]
        # Tags come from the interval itself (the tags in force during that
        # interval), never from current world state -- a resource's tags can
        # differ across its own intervals after a modify_tags mutation.
        tags_by_interval: dict[int, tuple[tuple[str, str], ...]] = {
            idx: interval.tags for idx, interval in enumerate(intervals)
        }
        # Intervals with equal tags share an ID, so a daily rollup can merge
        # them (a stop/start leaves the tags alone) yet split on a tag change.
        tag_set_ids: dict[tuple[tuple[str, str], ...], int] = {}
        tag_set_of = {
            idx: tag_set_ids.setdefault(tags, len(tag_set_ids))
            for idx, tags in tags_by_interval.items()
        }
        anchored = _anchored_intervals(usage).with_columns(
            tag_set=pl.col("interval_idx").replace_strict(tag_set_of, return_dtype=pl.Int64)
        )
        width = _window_width(anchored)

        rows_written = 0
        for period in self._billing_periods:
            tables = _iter_cur2_tables(
                self._period_rows(anchored, period, width),
                tags_by_interval=tags_by_interval,
                account_names=self._account_names,
                payer_account_ids=self._payer_account_ids,
                billing_period=period,
                invoice_id=self.invoice_id(period[0]),
                row_offset=rows_written,
            )
            rows_written += self._write_period(period, tables)

    def _period_rows(
        self, anchored: pl.DataFrame, period: tuple[datetime, datetime], width: timedelta
    ) -> Iterator[pl.DataFrame]:
        """One billing period's rows in order: daily rollups, then hourly detail.

        Daily rows all start before the hourly cutoff and every hourly row at
        or after it, so emitting the two blocks in sequence keeps the file
        sorted by ``usage_start``.

        Args:
            anchored: Anchored intervals with a ``tag_set`` column.
            period: The billing period's ``(start, exclusive end)``.
            width: Hourly window width.

        Yields:
            Blocks of rows for :func:`_iter_cur2_tables`.
        """
        start, end = period
        if self._hourly_cutoff is not None and self._hourly_cutoff > start:
            split = min(self._hourly_cutoff, end)
            daily = _daily_rows(anchored, start, split)
            if daily.height:
                yield daily
            start = split
        yield from _iter_hourly_windows(anchored, start, end, width)

    def _write_period(self, period: tuple[datetime, datetime], tables: Iterable[pa.Table]) -> int:
        """Write one billing period's data file and manifest.

        Routes through :func:`curgen.parquet_writer.write_batches` so MAP
        columns keep their logical type (Polars sink_parquet would demote
        them to list<struct>) and the benchmarked settings apply.
        ``tables`` is consumed lazily, so at most one chunk's worth of
        rendered rows is resident at a time.

        Args:
            period: The billing period's ``(start, exclusive end)``.
            tables: Tables with the full pinned CUR 2.0 schema, in row order.
                May be empty, in which case a schema-only file is written.

        Returns:
            The number of rows written.
        """
        cur2_dir = self.output_dir / _CUR2_OUTPUT_DIRNAME
        partition = billing_period_partition(period[0])
        data_path = cur2_dir / "data" / partition / _DATA_FILENAME
        schema = cur2_schema()
        write_batches(tables, data_path, schema=schema, mkdir=True)
        row_count = pq.ParquetFile(data_path).metadata.num_rows

        manifest = {
            "exportName": _EXPORT_NAME,
            "billingPeriod": {
                "start": period[0].strftime(_ISO_FORMAT),
                "end": period[1].strftime(_ISO_FORMAT),
            },
            "dataFiles": [data_path.relative_to(cur2_dir).as_posix()],
            "rowCount": row_count,
            "columns": [{"name": field.name, "type": str(field.type)} for field in schema],
        }
        manifest_path = cur2_dir / "metadata" / partition / _MANIFEST_FILENAME
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")
        return row_count
