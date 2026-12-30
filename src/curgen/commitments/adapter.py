"""Vendor-neutral bridge from billing intervals to commitment-allocation rows.

Decision D0 (``git history``) draws a hard line: :mod:`curgen.observers.focus`
must never read AWS/CUR vocabulary (``usage_type``, ``operation``), because
FOCUS is a vendor-neutral specification and not a reshuffling of CUR. The
commitment allocators, however, are keyed on exactly that vocabulary -- an RI
covers ``BoxUsage:*`` usage types, a Compute Savings Plan covers Fargate
``Fargate-vCPU-Hours:perCPU`` rows, and Spot usage is discriminated by
``product_attributes["spot"]``.

This module sits between the two. It is the *only* place outside the CUR 2.0
implementation that builds :class:`~curgen.commitments.records.HourlyUsageRow`
values from a :class:`~curgen.billing_interval.BillingInterval` and its priced
:class:`~curgen.pricing.LineItem` list, so the FOCUS renderer can hand
:func:`curgen.commitments.engine.allocate_window` the same rows
:class:`~curgen.observers.cur2.CUR2Observer` hands it, without ever touching
``usage_type``/``operation`` itself.

The conversion deliberately mirrors CUR 2.0's ``_hourly_usage_rows``: the same
``product_code`` -> zonal mapping, the same Spot discriminator, the same
``Decimal(str(float(...)))`` rounding boundary for quantity and rate. Currency
and quantity therefore agree digit-for-digit between the two renderers, which
is what lets the three-basis reconciliation hold to ``< 1e-6``.

Hourly expansion here is plain Python rather than the shared Polars pipeline
because the commitment path needs one :class:`HourlyUsageRow` per hour per line
item, and the anchor rule is the same one
:func:`curgen.expansion.hourly_expansion_anchor_expr` implements: the first
billed hour is the first hour *boundary at or after* ``start_time``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING

from curgen.commitments.models import DYNAMODB_CAPACITY_UNITS, ReservedInstanceCommitment
from curgen.commitments.records import HourlyUsageRow
from curgen.expansion import get_interval_cur_metadata, get_interval_line_items
from curgen.service_names import pricing_service_for_resource_type
from curgen.usage_types import (
    RDS_INSTANCE_USAGE_PREFIXES,
    RESERVATION_USAGE,
    UNUSED_RESERVATION_USAGE,
    reservation_fee_usage_type,
    savings_plan_usage_type,
)
from curgen.zones import resolve_availability_zone

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from curgen.billing_interval import BillingInterval
    from curgen.commitments.models import CommitmentLedger
    from curgen.commitments.records import AllocatedUsageRow, CommitmentFeeRow
    from curgen.expansion import _IntervalCURMetadata
    from curgen.marketplace import MarketplaceSubscription
    from curgen.pricing import LineItem, PricingLoader

__all__ = [
    "ZONAL_PRODUCT_CODES",
    "IntervalLineItem",
    "aws_operation",
    "aws_usage_type",
    "build_hourly_usage_row",
    "build_interval_line_items",
    "build_window_usage_rows",
    "commitment_fee_usage_type",
    "instance_type_from_usage_type",
    "resolve_ri_on_demand_rates",
    "ri_scope_attributes",
    "usage_join_key",
]

#: CUR product codes whose usage is sold per Availability Zone: this set decides
#: only *whether* usage is zonal. Kept in step with CUR 2.0's
#: ``_ZONAL_PRODUCT_CODES`` so both renderers treat the same usage as zonal,
#: which RI scope matching depends on. *Which* zone a row bills in comes from
#: :func:`curgen.zones.resolve_availability_zone`, never from this set.
ZONAL_PRODUCT_CODES: frozenset[str] = frozenset(
    {"AmazonEC2", "AmazonRDS", "AmazonElastiCache", "AmazonES", "AmazonRedshift"}
)

#: CUR usage-type prefixes each RI service encodes its instance type in.
#: Most services have one spelling; RDS has a single-AZ and a Multi-AZ prefix.
_RI_USAGE_TYPE_PREFIXES: dict[str, tuple[str, ...]] = {
    "ec2": ("BoxUsage:", UNUSED_RESERVATION_USAGE, RESERVATION_USAGE),
    "rds": RDS_INSTANCE_USAGE_PREFIXES,
    "elasticache": ("NodeUsage:",),
    "opensearch": ("ESInstance:",),
    "redshift": ("Node:",),
}

_HOUR = timedelta(hours=1)


def ri_scope_attributes(interval: BillingInterval) -> tuple[str, bool]:
    """Return the ``(engine, multi_az)`` an interval's billing key encodes.

    RDS keys carry the engine at slot 4 and the Multi-AZ flag at slot 9. Aurora keys
    carry their engine at slot 4 and are never Multi-AZ deployments;
    ElastiCache keys carry the cache engine at slot 4 and are never Multi-AZ.
    DynamoDB reports a Standard-IA table's class as its engine, because
    reserved capacity covers only Standard tables. Every other service has
    neither, so it gets neutral defaults. Short or synthetic keys fall back to
    the defaults too.

    Args:
        interval: The billing interval to inspect.

    Returns:
        ``(engine, multi_az)``, with ``engine`` empty for other services
        and ``multi_az`` false unless the key says otherwise.
    """
    key = interval.key
    if interval.resource_type == "rds":
        engine = str(key[4]) if len(key) > 4 else ""
        multi_az = bool(key[9]) if len(key) > 9 else False
        return engine, multi_az
    if interval.resource_type in ("elasticache", "aurora_cluster", "aurora_instance"):
        return (str(key[4]) if len(key) > 4 else ""), False
    if interval.resource_type == "dynamodb":
        # Slot 7 is present only for a table outside the Standard table class.
        return (str(key[7]) if len(key) > 7 else ""), False
    return "", False


def instance_type_from_usage_type(service: str, usage_type: str, default: str = "") -> str:
    """Return the instance type encoded in a CUR usage type.

    Region-prefixed usage types such as ``USW2-BoxUsage:m5.large`` are handled
    by searching for the prefix instead of comparing from the start. A service
    may have more than one prefix: RDS bills single-AZ hours under
    ``InstanceUsage:`` and Multi-AZ hours under ``Multi-AZUsage:``. ElastiCache
    only looks for ``NodeUsage:`` and Redshift only for ``Node:``, so neither
    prefix can satisfy the other.

    RDS usage types spell ``xlarge`` as ``xl`` and OpenSearch usage types omit
    the instance type's ``.search`` suffix; both spellings are converted back to
    the instance type an RI is configured with.

    Args:
        service: The CURGen service code of the usage.
        usage_type: The CUR line-item usage type.
        default: Value to return when the service has no RI instance-type
            prefix or the usage type does not carry one.

    Returns:
        The instance, node or database class encoded in ``usage_type``.
    """
    prefixes = _RI_USAGE_TYPE_PREFIXES.get(service)
    if prefixes is None:
        return default
    for prefix in prefixes:
        index = usage_type.find(prefix)
        if index >= 0:
            spelled = usage_type[index + len(prefix) :] or default
            if service == "rds":
                # RDS usage types shorten ``xlarge`` to ``xl`` except for a few
                # families; the RI's instance type keeps the full spelling.
                if spelled.endswith("xl") and not spelled.endswith("xlarge"):
                    return f"{spelled[:-2]}xlarge"
                return spelled
            if service == "opensearch":
                # OpenSearch usage types omit the ``.search`` suffix the RI's
                # instance type carries.
                return spelled if spelled.endswith(".search") else f"{spelled}.search"
            return spelled
    return default


@dataclass(frozen=True)
class IntervalLineItem:
    """A closed billing interval paired with one of its priced line items.

    An interval decomposes into several line items when a resource bills more
    than one way in an hour (an RDS instance plus its storage, IOPS and
    backup). The allocators work per line item, so the pair -- plus the
    interval's position in the renderer's finalize-time interval list, which
    carries the tags -- is the unit of work.

    Attributes:
        interval: The closed billing interval the line item belongs to.
        item: The priced line item.
        interval_idx: Position of ``interval`` in the renderer's interval list.
    """

    interval: BillingInterval
    item: LineItem
    interval_idx: int


def _as_float_decimal(value: Decimal) -> Decimal:
    """Round a ``Decimal`` through ``float`` the way CUR 2.0 does.

    CUR 2.0 stores quantity and rate as ``float`` in its Polars frame and
    re-reads them as ``Decimal(str(value))`` when it builds allocation input
    rows. Using the same round-trip here keeps the two renderers' money
    arithmetic bit-identical instead of merely close.

    Args:
        value: The line item's exact ``Decimal`` quantity or rate.

    Returns:
        ``Decimal(str(float(value)))``.
    """
    return Decimal(str(float(value)))


def _to_utc(value: datetime) -> datetime:
    """Return ``value`` as an aware UTC datetime.

    Billing intervals carry the scenario clock's timestamps, which may be
    naive (a scenario YAML without an offset). The director's simulation clock
    treats those as UTC, so allocation windows -- always aware -- must compare
    against the same interpretation.

    Args:
        value: The timestamp to normalize.

    Returns:
        The equivalent timezone-aware UTC datetime.
    """
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def usage_join_key(item: LineItem | AllocatedUsageRow) -> str:
    """Return the private join key shared by a line item and its allocated row.

    The allocator copies a line item's AWS usage type onto its allocated rows,
    so FOCUS can match an ``AllocatedUsageRow`` back to the ``LineItem`` it
    came from without naming AWS/CUR vocabulary itself. The value is used only
    as an internal lookup key and is never emitted in FOCUS output.

    Args:
        item: A priced ``LineItem`` or an ``AllocatedUsageRow`` derived from
            one.

    Returns:
        The usage-type string joining the two sides.
    """
    return str(item.usage_type)


def aws_operation(item: LineItem | AllocatedUsageRow | MarketplaceSubscription) -> str:
    """Return the AWS operation a charge bills, e.g. ``RunInstances``.

    The FOCUS renderer must not read AWS/CUR vocabulary, except for AWS's own
    FOCUS 1.2 table. This is where it gets that table's ``x_Operation`` value,
    which is the one CUR 2.0 writes as ``line_item_operation``.

    Args:
        item: A priced line item, an allocated row, or a Marketplace subscription.

    Returns:
        The operation, possibly empty.
    """
    return str(item.operation)


def aws_usage_type(item: LineItem | AllocatedUsageRow | MarketplaceSubscription) -> str:
    """Return the AWS usage type a charge bills, e.g. ``BoxUsage:m5.large``.

    AWS's FOCUS 1.2 table writes it as ``SkuMeter``. It is the value CUR 2.0
    writes as ``line_item_usage_type``.

    Args:
        item: A priced line item, an allocated row, or a Marketplace subscription.

    Returns:
        The usage type, possibly empty.
    """
    return str(item.usage_type)


def commitment_fee_usage_type(fee: CommitmentFeeRow) -> str:
    """Return the AWS usage type of a reservation's or Savings Plan's own fee.

    Args:
        fee: An upfront or recurring fee row.

    Returns:
        ``HeavyUsage:<type>`` for a reservation, else the plan's usage type, e.g.
        ``ComputeSP:1yrNoUpfront``.
    """
    if fee.line_item_type in ("Fee", "RIFee"):
        return reservation_fee_usage_type(fee.instance_type)
    return savings_plan_usage_type(
        fee.offering_type or "",
        fee.lease_contract_length,
        fee.purchase_option,
        region=fee.commitment_region,
        instance_type_family=fee.commitment_instance_family,
    )


def _first_billed_hour(start: datetime) -> datetime:
    """Return the first hour boundary at or after ``start``.

    Mirrors :func:`curgen.expansion.hourly_expansion_anchor_expr`: a mid-hour
    start never bills the hour it lands in.

    Args:
        start: Interval start (UTC, aware).

    Returns:
        ``start`` truncated to the hour when it already sits on a boundary,
        else the next hour boundary.
    """
    truncated = start.replace(minute=0, second=0, microsecond=0)
    return truncated if truncated == start else truncated + _HOUR


def _row_from_meta(
    interval: BillingInterval,
    item: LineItem,
    meta: _IntervalCURMetadata,
    *,
    usage_start: datetime,
    usage_end: datetime,
    interval_idx: int,
) -> HourlyUsageRow:
    """Build one allocation input row using pre-resolved interval metadata.

    Args:
        interval: The closed billing interval the line item belongs to.
        item: The priced line item.
        meta: The interval's resolved descriptive CUR metadata.
        usage_start: Start of the billed hour (UTC, on the hour).
        usage_end: End of the billed hour (UTC, exclusive).
        interval_idx: Position of ``interval`` in the renderer's interval list.

    Returns:
        The vendor-attributed allocation input row.
    """
    region = interval.region
    # EC2 billing keys carry the platform at slots 4 and 5 (WP-16); shorter keys
    # belong to other services and keep the neutral defaults.
    service = pricing_service_for_resource_type(interval.resource_type)
    is_ec2 = service == "ec2"
    operating_system = str(interval.key[4]) if is_ec2 and len(interval.key) > 4 else "Linux"
    tenancy = str(interval.key[5]) if is_ec2 and len(interval.key) > 5 else "Shared"
    engine, multi_az = ri_scope_attributes(interval)
    instance_type = instance_type_from_usage_type(service, item.usage_type, meta.instance_type)
    return HourlyUsageRow(
        usage_start=usage_start,
        usage_end=usage_end,
        resource_id=interval.billed_resource_id,
        account_id=interval.account_id,
        region=region,
        availability_zone=(
            resolve_availability_zone(interval.resource_id, region, interval.availability_zone)
            if meta.product_code in ZONAL_PRODUCT_CODES and region
            else None
        ),
        service=service,
        product_code=meta.product_code,
        usage_type=item.usage_type,
        operation=item.operation,
        quantity=_as_float_decimal(item.quantity),
        od_rate=_as_float_decimal(item.rate),
        pricing_unit=item.unit,
        instance_type=instance_type,
        operating_system=operating_system,
        tenancy=tenancy,
        engine=engine,
        multi_az=multi_az,
        is_spot=(item.product_attributes.get("spot") == "True") or ("Spot" in item.usage_type),
        interval_idx=interval_idx,
        public_on_demand_rate=_as_float_decimal(item.on_demand_rate),
    )


def build_hourly_usage_row(
    interval: BillingInterval,
    item: LineItem,
    pricing_loader: PricingLoader,
    *,
    usage_start: datetime,
    usage_end: datetime,
    interval_idx: int,
) -> HourlyUsageRow:
    """Build one allocation input row for a line item's hour.

    Args:
        interval: The closed billing interval the line item belongs to.
        item: The priced line item.
        pricing_loader: Loader for AWS pricing data, used for the interval's
            descriptive CUR metadata (product code, instance type).
        usage_start: Start of the billed hour (UTC, on the hour).
        usage_end: End of the billed hour (UTC, exclusive).
        interval_idx: Position of ``interval`` in the renderer's interval list.

    Returns:
        The vendor-attributed allocation input row.
    """
    meta = get_interval_cur_metadata(interval, pricing_loader)
    return _row_from_meta(
        interval,
        item,
        meta,
        usage_start=usage_start,
        usage_end=usage_end,
        interval_idx=interval_idx,
    )


def build_interval_line_items(
    intervals: Iterable[BillingInterval],
    pricing_loader: PricingLoader,
) -> list[IntervalLineItem]:
    """Resolve every billable interval into its priced line items.

    Args:
        intervals: The closed, billable intervals to resolve, in the order
            whose index the renderer wants to preserve.
        pricing_loader: Loader for AWS pricing data.

    Returns:
        One :class:`IntervalLineItem` per (interval, line item) pair, in
        interval order and, within an interval, in the pricing loader's
        decomposition order.
    """
    resolved: list[IntervalLineItem] = []
    for interval_idx, interval in enumerate(intervals):
        for item in get_interval_line_items(interval, pricing_loader):
            resolved.append(
                IntervalLineItem(interval=interval, item=item, interval_idx=interval_idx)
            )
    return resolved


def build_window_usage_rows(
    items: Sequence[IntervalLineItem],
    pricing_loader: PricingLoader,
    *,
    window_start: datetime,
    window_end: datetime,
) -> list[HourlyUsageRow]:
    """Expand line items into allocation input rows for ``[window_start, window_end)``.

    An item bills the hours ``[first_billed_hour, end_time)``; the rows kept
    here are those hours that also fall inside the allocation window, so
    :func:`curgen.commitments.engine.allocate_window` never sees a row outside
    its own window. Intervals that bill no hour at all (one that starts and
    ends inside the same partial hour) contribute nothing, exactly as
    :func:`curgen.hourly.anchored_intervals` drops them.

    Per-interval descriptive metadata is resolved once and reused for every
    hour the interval bills; ``items`` usually groups many line items per
    interval, so this is the difference between one pricing lookup per
    interval and one per hour.

    Args:
        items: Resolved interval/line-item pairs covering the whole run.
        pricing_loader: Loader for AWS pricing data.
        window_start: First hour of the allocation window (UTC, on the hour).
        window_end: Exclusive end of the allocation window (UTC, on the hour).

    Returns:
        One row per (line item, hour) in ``[window_start, window_end)``, ordered
        by interval then line item then hour.
    """
    rows: list[HourlyUsageRow] = []
    meta_by_interval: dict[int, _IntervalCURMetadata] = {}
    for resolved in items:
        interval = resolved.interval
        interval_start = _to_utc(interval.start_time)
        interval_end = _to_utc(interval.end_time)
        if interval_start >= window_end or interval_end <= window_start:
            continue
        meta = meta_by_interval.get(resolved.interval_idx)
        if meta is None:
            meta = get_interval_cur_metadata(interval, pricing_loader)
            meta_by_interval[resolved.interval_idx] = meta
        first_hour = max(_first_billed_hour(interval_start), window_start)
        last_hour = min(interval_end, window_end)
        hour = first_hour
        while hour < last_hour:
            rows.append(
                _row_from_meta(
                    interval,
                    resolved.item,
                    meta,
                    usage_start=hour,
                    usage_end=hour + _HOUR,
                    interval_idx=resolved.interval_idx,
                )
            )
            hour += _HOUR
    return rows


def resolve_ri_on_demand_rates(
    ledger: CommitmentLedger,
    pricing_loader: PricingLoader,
) -> dict[str, Decimal]:
    """Resolve the public on-demand rate of every RI whose service publishes one.

    An RI hour with no usage still prices the reservation's ``discount_rate``
    override against the published on-demand rate rather than against zero, and
    the rate also rescales a size-flexible RI's own units when the rows it
    covers are a different size. The rates are therefore resolved once up front
    for every service the commitment engine matches, not just EC2. Mirrors the
    CUR 2.0 commitment context so both renderers allocate identically.

    Args:
        ledger: The scenario's commitment ledger.
        pricing_loader: Loader for AWS pricing data.

    Returns:
        ``{commitment_id: on-demand rate}`` for every reservation that resolves
        to at least one priced line item. RDS reservations without an engine are
        skipped because the price list cannot be queried without one.
    """
    rates: dict[str, Decimal] = {}
    for commitment in ledger.commitments:
        if not isinstance(commitment, ReservedInstanceCommitment):
            continue
        rate = ri_on_demand_rate(commitment, pricing_loader)
        if rate is not None:
            rates[commitment.commitment_id] = rate
    return rates


def ri_on_demand_rate(
    commitment: ReservedInstanceCommitment,
    pricing_loader: PricingLoader,
) -> Decimal | None:
    """Resolve one reservation's per-unit on-demand hourly rate.

    Args:
        commitment: The Reserved Instance to price.
        pricing_loader: Loader for AWS pricing data.

    Returns:
        The per-unit hourly on-demand rate, or ``None`` when the service
        publishes no matching line item (or cannot be queried).
    """
    if commitment.service == "ec2":
        items = pricing_loader.price_ec2(
            service=commitment.service,
            region=commitment.region,
            instance_type=commitment.instance_type,
            operating_system=commitment.operating_system or "Linux",
            tenancy=commitment.tenancy or "Shared",
        )
        return items[0].rate if items else None
    if commitment.service == "rds":
        if not (commitment.engine or "").strip():
            return None
        items = pricing_loader.price_rds(
            engine=commitment.engine or "",
            db_instance_class=commitment.instance_type,
            allocated_storage=20,
            storage_type="gp2",
            multi_az=(commitment.deployment_option == "Multi-AZ"),
            region=commitment.region,
        )
        instance_items = [
            item
            for item in items
            if any(prefix in item.usage_type for prefix in RDS_INSTANCE_USAGE_PREFIXES)
        ]
        return instance_items[0].rate if instance_items else None
    if commitment.service == "elasticache":
        items = pricing_loader.price_elasticache(
            node_type=commitment.instance_type,
            engine=commitment.engine or "redis",
            num_nodes=1,
            region=commitment.region,
        )
        return items[0].rate if items else None
    if commitment.service == "opensearch":
        items = pricing_loader.price_opensearch(
            instance_type=commitment.instance_type,
            instance_count=1,
            ebs_volume_size=0,
            region=commitment.region,
        )
        return items[0].rate if items else None
    if commitment.service == "redshift":
        items = pricing_loader.price_redshift(
            node_type=commitment.instance_type,
            number_of_nodes=1,
            region=commitment.region,
        )
        return items[0].rate if items else None
    if commitment.service == "dynamodb":
        unit = DYNAMODB_CAPACITY_UNITS[commitment.instance_type]
        items = pricing_loader.price_dynamodb(
            billing_mode="PROVISIONED",
            read_capacity_units=1,
            write_capacity_units=1,
            region=commitment.region,
        )
        return next((item.rate for item in items if item.unit == unit), None)
    return None
