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
are populated, and every out-of-scope column (``discount_bundled_discount``,
``capacity_reservation_*``, ...) is left null.
``line_item_line_item_type``, ``pricing_term`` and the public on-demand
cost/rate columns are carried per row (instead of being constant for the whole
export), so commitment line items (``DiscountedUsage``,
``SavingsPlanCoveredUsage``, fee rows, ...) can be rendered.

Credits, refunds and tax are rendered as adjustment line items at the end of
each billing period, after its usage, commitment and Marketplace rows. While the
period streams, every row is folded into the shared adjustment accumulator in
:mod:`curgen.adjustments`; once the period is complete, one shared calculation
turns those base costs into the period's ``Credit``, ``Refund`` and ``Tax``
rows. A run with no declared adjustments never builds an accumulator, so its
output is byte-identical to before. A declared discount is folded in before the
accumulation: the base a credit or tax applies to is the charge after discount,
the discount line items included, exactly as FOCUS bills it.

Split cost allocation is an optional fourth pass, on only when the scenario sets
``output.split_cost_allocation`` (``--split-cost-allocation``): every EKS
node-group hour and every ECS-on-EC2 host hour gains one zero-cost
``AmazonEKS`` / ``AmazonECS`` row per synthesized pod or task per vCPU and GB
hour, carrying the ``split_line_item_*`` columns, and the host hour's amortized
cost -- what its own rows bill once commitments are applied -- is apportioned
across them (see :mod:`curgen.split_cost`). The rows carry zero costs, so
invoice totals never move, and a run with the flag off writes exactly the rows,
values and Parquet bytes it wrote before the feature existed: the eleven
``split_line_item_*`` columns were already present in the pinned schema as typed
nulls, and only their scope metadata changed.

Commitment allocation is a second pass over the expanded ledger, run only when
the commitment ledger is non-empty: every hour is allocated through Reserved
Instances, then Savings Plans, then public On-Demand, and the resulting
commitment columns (``reservation_*``, ``savings_plan_*``, pricing, and
normalization) are populated per line item. A run with no commitments takes a
fast path that never instantiates the commitment pricing provider and leaves
all those columns null, so on-demand-only output is unchanged.

A scenario ``discount`` block (``curgen.discounts``) is applied as a third
concern, and only when one is declared: every ``*_net_*`` column becomes the
gross twin times ``1 - rate``, the charged row records its saving in
``discount_total_discount`` and the ``discount`` map, and one
``EdpDiscount`` / ``PrivateRateDiscount`` line item is interleaved after each
discounted charge so the discount is also a row. A run without a discount never
takes that path, so its output is byte-for-byte what it was before.

A scenario ``support`` block (``curgen.support``) adds one AWS Support plan-fee
``Usage`` row per billing period, after that period's usage and adjustment rows.
The fee is computed from the period's *gross* AWS charges -- the negative
discount rows are filtered out of its base -- while the rendered row is netted
by the scenario discount like any other charge. A run without a support plan
never builds the accumulator or emits the row, so its output is unchanged.

Trap guarded here: the legacy observer smuggles ``_cpu`` and ``_memory``
through ``resource.tags`` for ECS sizing. Underscore-prefixed keys are
simulator plumbing, not customer allocation data, and are filtered out before
``resource_tags`` is populated.

Output follows the AWS CUR 2.0 export layout: one data file per calendar
month under ``cur2/data/BILLING_PERIOD=YYYY-MM/`` and a manifest per month
under ``cur2/metadata/BILLING_PERIOD=YYYY-MM/``, written by
:meth:`CUR2Observer._write_period`.

With ``output.cur.restated_bill.enabled`` (``--restated-bill``), each billing
period is instead written as dated restatement executions in AWS's "create new"
layout: the final, invoiced snapshot is streamed through the same write path
into its own execution folder under ``cur2/data/BILLING_PERIOD=YYYY-MM/``, and
:mod:`curgen.restated_bill` writes filtered non-final snapshots and per-period
manifests, with the top-level manifest pointing at the final execution. The
feature is off by default, so a run that does not enable it writes exactly the
files and bytes it did before.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple, cast

import polars as pl
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from curgen.adjustments import (
    ADJUSTMENT_LINE_ITEM_TYPES,
    AdjustmentCategory,
    AdjustmentRecord,
    BaseCostAccumulator,
    compute_adjustments,
    initial_state,
    resolve_adjustments,
    validate_refund_resources,
)
from curgen.billing_interval import BillingInterval, IntervalLedger, filter_customer_tags
from curgen.billing_periods import (
    ISO_FORMAT,
    billing_period_partition,
    calendar_billing_periods,
    invoice_id_for,
)
from curgen.commitments.adapter import (
    instance_type_from_usage_type,
    resolve_ri_on_demand_rates,
    ri_scope_attributes,
)
from curgen.commitments.engine import allocate_window
from curgen.commitments.models import CommitmentLedger, SavingsPlanCommitment
from curgen.commitments.pricing import CommitmentPricingProvider
from curgen.commitments.records import AllocatedUsageRow, CommitmentFeeRow, HourlyUsageRow
from curgen.commitments.ri_allocator import PeriodRIAccumulator
from curgen.commitments.sp_allocator import SAVINGS_PLAN_FEE_SERVICE
from curgen.cur2_files import CUR2_DIRNAME
from curgen.discounts import (
    DISCOUNT_EXEMPT_LINE_ITEM_TYPES,
    DiscountPolicy,
    resolve_discount,
)
from curgen.exact_sum import exact_sum
from curgen.expansion import get_interval_cur_metadata, get_interval_line_items
from curgen.hourly import (
    anchored_intervals,
    iter_day_aligned_windows,
    iter_hourly_windows,
    rechunk,
    window_width,
)
from curgen.instance_specs import instance_spec
from curgen.line_item_descriptions import describe_usage, price_list_location
from curgen.marketplace import (
    MARKETPLACE_BILLING_ENTITY,
    MARKETPLACE_SERVICE,
    MarketplaceSubscription,
    resolve_marketplace_subscriptions,
)
from curgen.observers.base import Observer
from curgen.parallel import ordered_map, resolve_jobs
from curgen.parquet_writer import DEFAULT_ROW_GROUP_SIZE, settings_for_compression, write_batches
from curgen.pricing import LineItem, nodes_per_instance_type
from curgen.restated_bill import (
    snapshot_data_path,
    snapshot_schedule,
    write_restated_versions,
)
from curgen.scenario import resolve_payer_account_ids
from curgen.schemas import cur2_schema
from curgen.split_cost import (
    Host,
    SplitRow,
    Workload,
    allocate,
    ecs_task_workloads,
    place_ecs_tasks,
    synthesize_eks_pods,
)
from curgen.support import (
    SUPPORT_PRODUCT_CODE_PREFIX,
    SupportCharge,
    SupportPolicy,
    compute_period_support,
    credit_total_for_period,
    resolve_support,
)
from curgen.usage_types import S3_STORAGE_USAGE, inter_region_transfer_type, regional
from curgen.zones import resolve_availability_zone

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence

    from curgen.commitments.models import Commitment
    from curgen.models import Resource, ResourceState
    from curgen.parquet_writer import ParquetCompression
    from curgen.pricing import PricingLoader
    from curgen.scenario import RestatedBillConfig, ScenarioConfig
    from curgen.world import WorldState

_CUR2_OUTPUT_DIRNAME = CUR2_DIRNAME
#: AWS calls this the export name: it prefixes data files and manifests.
_EXPORT_NAME = "curgen-cur2"
_MANIFEST_FILENAME = f"{_EXPORT_NAME}-Manifest.json"
_DEFAULT_BILL_TYPE = "Anniversary"
_DEFAULT_BILLING_ENTITY = "AWS"
_DEFAULT_INVOICING_ENTITY = "AWS"
_DEFAULT_CURRENCY = "USD"
_DEFAULT_LINE_ITEM_TYPE = "Usage"
_DEFAULT_PRICING_TERM = "On-Demand"
_DEFAULT_LEGAL_ENTITY = "Amazon Web Services, Inc."
_DEFAULT_LOCATION_TYPE = "AWS Region"

#: ``line_item_line_item_type`` an adjustment row carries, by category.
_ADJUSTMENT_LINE_ITEM_TYPE: dict[AdjustmentCategory, str] = {
    AdjustmentCategory.CREDIT: "Credit",
    AdjustmentCategory.REFUND: "Refund",
    AdjustmentCategory.TAX: "Tax",
}

#: Commitment row types that are upfront cash purchases. They are billed but
#: are never credit-eligible, unlike usage and recurring-fee rows.
_UPFRONT_FEE_LINE_ITEM_TYPES = frozenset({"Fee", "SavingsPlanUpfrontFee"})


# AWS names a Parquet chunk ``<export-name>-<NNNNN>.snappy.parquet``. CURGen
# puts the codec it actually wrote in that slot, so the name stays honest
# whatever ``output.cur.compression`` is; one chunk per period.
def _data_filename(compression: ParquetCompression) -> str:
    """Data-file name for one billing period, carrying the codec that was written.

    Args:
        compression: The Parquet codec the data file is written with.

    Returns:
        ``<export-name>-00001.<codec>.parquet``.
    """
    return f"{_EXPORT_NAME}-00001.{compression}.parquet"


#: Product codes whose line items are tied to an Availability Zone. AWS leaves
#: ``line_item_availability_zone`` null for regional and global products, so
#: this set decides where the zone is emitted. *Which* zone a row bills in comes
#: per row from :func:`curgen.zones.resolve_availability_zone`, not from a
#: fixed ``a`` suffix.
_ZONAL_PRODUCT_CODES = frozenset(
    {"AmazonEC2", "AmazonRDS", "AmazonElastiCache", "AmazonES", "AmazonRedshift"}
)

#: ``product_from_location_type``/``product_to_location_type`` for a modelled
#: inter-AZ data transfer row. AWS reports the endpoint kind, not a zone letter.
_DATA_TRANSFER_LOCATION_TYPE = "AWS Availability Zone"

#: The same columns' value on an inter-region data transfer row.
_INTER_REGION_LOCATION_TYPE = "AWS Region"

#: CUR 2.0 ``product_product_family`` labels for the simulated products. These
#: are display categories that group spend the way AWS's family field does; no
#: consumer is expected to parse their exact wording. ``AmazonEC2`` covers EC2
#: instances, EBS storage and NAT Gateways under one product code, so its
#: family is disambiguated by usage type in
#: :func:`_with_derived_product_columns` (``EBS:`` -> Storage, ``NatGateway``
#: -> NAT Gateway) on top of the ``Compute Instance`` default below.
_PRODUCT_FAMILY_BY_PRODUCT_CODE: dict[str, str] = {
    "AmazonEC2": "Compute Instance",
    "AWSELB": "Load Balancer",
    "AWSLambda": "Lambda",
    "AWSSupportBusiness": "Support",
    "AWSSupportDeveloper": "Support",
    "AWSSupportEnterprise": "Support",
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

#: Product families that only commitment fee rows emit. ``ComputeSavingsPlans``
#: is kept out of :data:`_PRODUCT_FAMILY_BY_PRODUCT_CODE` on purpose:
#: ``tests/test_cur2_observer.py`` asserts that every product code a
#: commitment-free director run emits has an entry in the public map, and a
#: Savings Plan fee code is never emitted without a commitment. It is merged in
#: locally where the product-family column is built.
_COMMITMENT_PRODUCT_FAMILIES: dict[str, str] = {
    "ComputeSavingsPlans": "Savings Plan",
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
    "availability_zone_pin": pl.String,
    "from_location": pl.String,
    "from_location_type": pl.String,
    "from_region_code": pl.String,
    "to_location": pl.String,
    "to_location_type": pl.String,
    "to_region_code": pl.String,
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
    "line_item_type": pl.String,
    "pricing_term": pl.String,
    "public_on_demand_cost": pl.Float64,
    "public_on_demand_rate": pl.Float64,
    # Fraction off the public rate this line item's ``*_net_*`` columns lose (see
    # :mod:`curgen.discounts`); ``0.0`` for every row of a run with no discount.
    # It never renders into a CUR 2.0 column of its own.
    "discount_rate": pl.Float64,
}


class _IntervalUsage(NamedTuple):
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
        operating_system: EC2 operating system (``Linux``, ``Windows``, ``RHEL``,
            ``SUSE``), or ``"Linux"`` for non-EC2 usage. Carried only for
            commitment allocation, never rendered into a CUR 2.0 column.
        tenancy: EC2 tenancy (``Shared``, ``Dedicated``, ``Host``), or
            ``"Shared"`` for non-EC2 usage. Carried only for commitment
            allocation, never rendered into a CUR 2.0 column.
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
            The sentinel ``-1`` marks a row that belongs to no billing
            interval (future non-resource commitment fee rows); such rows
            render empty tag maps.
        line_item_type: CUR 2.0 ``line_item_line_item_type`` (e.g. ``Usage``,
            ``DiscountedUsage``). ``hourly_cost`` is the *unblended* cost for
            this type; it is distinct from ``public_on_demand_cost``.
        pricing_term: CUR 2.0 ``pricing_term`` (e.g. ``On-Demand``,
            ``Reserved``).
        public_on_demand_cost: What this hour would have cost at public
            on-demand rates. Equals ``hourly_cost`` for on-demand usage and
            diverges for committed (discounted) usage.
        public_on_demand_rate: Public on-demand per-unit rate, as distinct
            from ``rate`` (the rate actually charged).
        discount_rate: Fraction of the public rate this line item pays less
            than list, from the scenario's ``discount`` block (``0.0`` when it
            declares none). Applied to every ``*_net_*`` column and to the
            ``EdpDiscount`` / ``PrivateRateDiscount`` line item the renderer
            emits alongside the charge; never rendered as a column itself.
        service: Normalized service code (``interval.resource_type``, e.g.
            ``ec2``, ``ecs_service``), used only by commitment allocation.
        is_spot: Whether this line item is Spot usage. Spot is never eligible
            for Reserved Instances or Savings Plans; ECS Fargate Spot bills the
            same usage type as on-demand Fargate, so the flag is the only
            reliable discriminator.
        availability_zone_pin: The scenario-pinned Availability Zone, or
            ``None`` when the zone is derived from the resource ID via
            :func:`curgen.zones.resolve_availability_zone`.
        from_location: Source Availability Zone of a modelled data transfer
            (``product_from_location``), or ``None`` for every other row. An
            inter-region row names regions, the billed one first.
        from_location_type: Source location type, ``AWS Availability Zone``
            for a data transfer.
        from_region_code: Source region code for a data transfer.
        to_location: Destination Availability Zone of a modelled data transfer
            (``product_to_location``).
        to_location_type: Destination location type for a data transfer.
        to_region_code: Destination region code for a data transfer.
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
    line_item_type: str = _DEFAULT_LINE_ITEM_TYPE
    pricing_term: str = _DEFAULT_PRICING_TERM
    public_on_demand_cost: float = 0.0
    public_on_demand_rate: float = 0.0
    discount_rate: float = 0.0
    service: str = ""
    is_spot: bool = False
    operating_system: str = "Linux"
    tenancy: str = "Shared"
    availability_zone_pin: str | None = None
    from_location: str | None = None
    from_location_type: str | None = None
    from_region_code: str | None = None
    to_location: str | None = None
    to_location_type: str | None = None
    to_region_code: str | None = None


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


#: One priced line item's scalar fields, converted once for caching across intervals that
#: share a billing key: ``(usage_type, operation, quantity, rate, pricing_unit, hourly_cost,
#: public_on_demand_cost, public_on_demand_rate, is_spot)``.
_LineItemScalars = tuple[str, str, float, float, str, float, float, float, bool]

#: Per-billing-key values an interval's usage rows share: descriptive metadata, EC2/transfer
#: context, discount rate and the converted line-item scalars.
_IntervalUsageTemplate = tuple[
    str,
    str,
    str,
    str,
    str,
    str,
    str,
    str,
    str | None,
    str | None,
    str | None,
    str | None,
    str | None,
    float,
    tuple[_LineItemScalars, ...],
]


def _line_item_scalars(item: LineItem) -> _LineItemScalars:
    """Convert one :class:`~curgen.pricing.LineItem` to the floats CUR 2.0 renders."""
    return (
        item.usage_type,
        item.operation,
        float(item.quantity),
        float(item.rate),
        item.unit,
        float(item.cost),
        float(item.public_on_demand_cost),
        float(item.on_demand_rate),
        (item.product_attributes.get("spot") == "True") or ("Spot" in item.usage_type),
    )


def _interval_template(
    interval: BillingInterval,
    pricing_loader: PricingLoader,
    discount: DiscountPolicy | None,
) -> _IntervalUsageTemplate:
    """Resolve the values shared by every usage row of an interval's billing key."""
    meta = get_interval_cur_metadata(interval, pricing_loader, include_pricing=False)
    scalars = tuple(
        _line_item_scalars(item) for item in get_interval_line_items(interval, pricing_loader)
    )
    # EC2 billing keys carry the platform at slots 4 and 5 (WP-16). Every other
    # service's key is shorter, so its rows keep the neutral defaults; the
    # allocator only consults these for AmazonEC2 box usage.
    is_ec2 = interval.resource_type == "ec2"
    operating_system = str(interval.key[4]) if is_ec2 and len(interval.key) > 4 else "Linux"
    tenancy = str(interval.key[5]) if is_ec2 and len(interval.key) > 5 else "Shared"
    is_data_transfer = interval.resource_type == "data_transfer"
    from_zone = str(interval.key[4]) if is_data_transfer and len(interval.key) > 4 else None
    to_zone = str(interval.key[5]) if is_data_transfer and len(interval.key) > 5 else None
    from_region = str(interval.key[6]) if is_data_transfer and len(interval.key) > 6 else None
    to_region = str(interval.key[7]) if is_data_transfer and len(interval.key) > 7 else None
    location_type = _DATA_TRANSFER_LOCATION_TYPE if is_data_transfer else None
    if from_region is not None and to_region is not None and from_region != to_region:
        # AWS's inter-region products name regions, and always from the side being
        # billed: an inbound row's fromLocation is the region the data arrives in.
        if interval.region == to_region:
            from_region, to_region = to_region, from_region
        from_zone = price_list_location(from_region)
        to_zone = price_list_location(to_region)
        location_type = _INTER_REGION_LOCATION_TYPE
    discount_rate = (
        0.0 if discount is None else discount.rate_for(interval.resource_type, marketplace=False)
    )
    return (
        meta.product_code,
        meta.instance_type,
        meta.volume_type,
        meta.memory_size,
        meta.billing_mode,
        meta.lb_type,
        operating_system,
        tenancy,
        from_zone,
        to_zone,
        from_region,
        to_region,
        location_type,
        discount_rate,
        scalars,
    )


def _interval_usage_items(
    interval: BillingInterval,
    pricing_loader: PricingLoader,
    interval_idx: int,
    discount: DiscountPolicy | None = None,
    *,
    template_cache: dict[tuple[Any, ...], _IntervalUsageTemplate] | None = None,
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

    Only the descriptive metadata is read here, so the metadata resolver is
    asked to skip pricing: the priced side already comes from the line-item
    resolver. Under hourly demand changes a resource has many intervals that
    differ only in a metered quantity, and intervals of different resources can
    share a billing key outright; the optional per-render template cache reuses
    the parsed metadata, EC2/transfer context and converted line-item scalars
    for an equal key. It is created inside :meth:`CUR2Observer.finalize` and
    dropped with it.

    Args:
        interval: The closed billing interval to resolve.
        pricing_loader: Loader for AWS pricing data.
        interval_idx: This interval's position in the finalize-time
            ``intervals`` list, threaded through so hourly rows can be traced
            back to the interval's tags after expansion.
        discount: The scenario's resolved discount, if it declares one. Every
            line item of the interval is an AWS (non-Marketplace) charge of the
            interval's own service, so its rate comes from that service.
        template_cache: Optional per-render cache of :func:`_interval_template`
            keyed by ``(resource_type, region, key, availability_zone)`` plus
            the resource id for EC2 Spot intervals (whose zone lookup is
            resource-specific).

    Returns:
        One resolved per-interval usage record per line item, in UTC.
    """
    template_key: tuple[Any, ...] = (
        interval.resource_type,
        interval.region,
        interval.key,
        interval.availability_zone,
    )
    if interval.resource_type == "ec2":
        # Spot intervals resolve their zone from the resource id; keep those
        # lookups per resource rather than sharing them by key alone.
        template_key += (interval.resource_id,)
    template = None if template_cache is None else template_cache.get(template_key)
    if template is None:
        template = _interval_template(interval, pricing_loader, discount)
        if template_cache is not None:
            template_cache[template_key] = template
    (
        product_code,
        instance_type,
        volume_type,
        memory_size,
        billing_mode,
        lb_type,
        operating_system,
        tenancy,
        from_zone,
        to_zone,
        from_region,
        to_region,
        from_location_type,
        discount_rate,
        scalars,
    ) = template
    start_time = _ensure_utc(interval.start_time)
    end_time = _ensure_utc(interval.end_time)
    resource_id = interval.resource_id
    account_id = interval.account_id
    region = interval.region
    service = interval.resource_type
    availability_zone_pin = interval.availability_zone
    return [
        _IntervalUsage._make(
            (
                resource_id,
                account_id,
                region,
                start_time,
                end_time,
                product_code,
                usage_type,
                operation,
                quantity,
                rate,
                pricing_unit,
                hourly_cost,
                instance_type,
                volume_type,
                memory_size,
                billing_mode,
                lb_type,
                interval_idx,
                # Nothing is committed yet, so every line item is plain on-demand
                # usage and the public on-demand cost/rate are the charged ones.
                # Commitment allocation (later WPs) will override these per row.
                _DEFAULT_LINE_ITEM_TYPE,
                _DEFAULT_PRICING_TERM,
                public_on_demand_cost,
                public_on_demand_rate,
                discount_rate,
                service,
                is_spot,
                operating_system,
                tenancy,
                availability_zone_pin,
                from_zone,
                from_location_type,
                from_region,
                to_zone,
                from_location_type,
                to_region,
            )
        )
        for (
            usage_type,
            operation,
            quantity,
            rate,
            pricing_unit,
            hourly_cost,
            public_on_demand_cost,
            public_on_demand_rate,
            is_spot,
        ) in scalars
    ]


#: Rows rendered into one pyarrow table at a time. Rendering builds every
#: column of the 131-column schema, so it costs far more per row than the
#: hourly frame it reads; a quarter of a row group keeps that transient small
#: (measured on ``scale/10k_resources``: peak RSS 1.21 GB rendering whole
#: 262,144-row groups vs 0.72 GB at 65,536). It divides the row-group size, so
#: the writer still emits full row groups (see :func:`_rechunk`).
_RENDER_CHUNK_ROWS = DEFAULT_ROW_GROUP_SIZE // 4

#: Longest window the split cost pass renders at once, when the flag is on.
#: Split rows are generated per window in Python (a pod carries a dozen hash
#: lookups), and a wide run would otherwise pick a window of hundreds of hours
#: and materialize a million rows at once. A day bounds that, and the file's
#: chunk layout is unchanged because :func:`_rechunk` re-cuts every window.
_SPLIT_WINDOW_WIDTH = timedelta(hours=24)
_HOURLY_SORT_KEY = ["usage_start", "resource_id", "usage_type", "product_code"]
#: Columns of every block of rows handed to rendering, hourly or daily, in
#: one order so blocks can be concatenated.
_ROW_COLUMNS = [
    *(name for name in _INTERVAL_USAGE_DTYPE if name not in ("start_time", "end_time")),
    "usage_start",
    "usage_end",
]


def _anchored_intervals(usage: Sequence[_IntervalUsage]) -> pl.DataFrame:
    """CUR 2.0's column set over :func:`curgen.hourly.anchored_intervals`."""
    return anchored_intervals(usage, _INTERVAL_USAGE_DTYPE)


#: CUR 2.0's window sizing is the shared one (see :func:`curgen.hourly.window_width`).
_window_width = window_width


def _iter_hourly_windows(
    intervals: pl.DataFrame, start: datetime, end: datetime, width: timedelta
) -> Iterator[pl.DataFrame]:
    """CUR 2.0's row columns and sort key over :func:`curgen.hourly.iter_hourly_windows`."""
    return iter_hourly_windows(
        intervals,
        start,
        end,
        width,
        row_columns=_ROW_COLUMNS,
        sort_key=_HOURLY_SORT_KEY,
    )


#: Where a data transfer row's traffic starts and ends; null on every other row.
_TRANSFER_COLUMNS: tuple[str, ...] = (
    "from_location",
    "from_location_type",
    "from_region_code",
    "to_location",
    "to_location_type",
    "to_region_code",
)

#: Columns a daily row is grouped by: every attribute that reaches a CUR
#: column, plus ``tag_set``. Grouping by ``rate`` keeps a mid-day price change
#: as two rows, each with ``cost == amount * rate``; grouping by ``tag_set``
#: keeps a mid-day tag change as two rows, each with its own tags. Grouping by
#: ``line_item_type`` / ``pricing_term`` / ``public_on_demand_rate`` keeps a
#: day's usage rows separate from its committed (discounted) and fee rows,
#: which carry different line-item types and public on-demand values even
#: when they share every other attribute. ``discount_rate`` is in the key for
#: the same reason: only rows losing the same fraction of the public rate may
#: be summed into one net figure (it is ``0.0`` for every row of a run with no
#: ``discount`` block, so it never splits an undiscounted day).
_DAILY_GROUP_KEY = [
    "resource_id",
    "account_id",
    "region",
    "availability_zone_pin",
    *_TRANSFER_COLUMNS,
    "product_code",
    "usage_type",
    "operation",
    "line_item_type",
    "pricing_term",
    "rate",
    "public_on_demand_rate",
    "pricing_unit",
    "instance_type",
    "volume_type",
    "memory_size",
    "billing_mode",
    "lb_type",
    "tag_set",
    "day",
    "discount_rate",
]
#: Daily rows can share ``_HOURLY_SORT_KEY`` (a tag or rate change mid-day), so
#: their sort carries tie-breakers that make the order total, and with it
#: ``identity_line_item_id`` deterministic. The line-item type and pricing
#: term sort right after ``product_code`` so a day's usage and committed rows
#: have a stable relative order; they are constant for on-demand-only data, so
#: that data's order is unchanged. ``discount_rate`` is the last tie-breaker
#: for the same reason: two groups can differ in nothing else.
_DAILY_SORT_KEY = [
    *_HOURLY_SORT_KEY,
    "line_item_type",
    "pricing_term",
    "operation",
    "rate",
    "public_on_demand_rate",
    "tag_set",
    "interval_idx",
    "discount_rate",
]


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
        Daily rows, sorted by :data:`_DAILY_SORT_KEY`. ``quantity``,
        ``hourly_cost`` and ``public_on_demand_cost`` hold the day's totals,
        the last summed independently of ``hourly_cost`` so a day that mixes
        usage and committed rows keeps both figures accurate.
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
            # Fixed-point, so the total cannot depend on Polars' reduction order
            # (see :mod:`curgen.exact_sum`; demand curves make hourly quantities
            # differ, which is when f64 summation stops being reproducible).
            quantity=exact_sum(pl.col("quantity") * pl.col("hours")),
            hourly_cost=exact_sum(pl.col("hourly_cost") * pl.col("hours")),
            # Public on-demand cost is its own column, never derived from the
            # charged cost: committed rows bill less than they would have cost.
            public_on_demand_cost=exact_sum(pl.col("public_on_demand_cost") * pl.col("hours")),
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


# ``calendar_billing_periods``, ``invoice_id_for`` and
# ``billing_period_partition`` are imported from :mod:`curgen.billing_periods`
# and re-exported here, so existing ``from curgen.observers.cur2 import ...``
# callers keep working.
_ISO_FORMAT = ISO_FORMAT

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
    ("transferType", "product_transfer_type"),
    ("loadbalancerType", "lb_type"),
    ("volumeType", "volume_type"),
    ("storageClass", "product_storage_class"),
    ("memory", "memory_size"),
    ("billingMode", "billing_mode"),
    # Only Marketplace runs carry this column; see :func:`_product_map_column`.
    ("product_name", "product_name"),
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
    that applies to the specific line item"). A row with no applicable
    attribute gets an empty, valid map (not a null one), matching the
    pre-Polars ``[(name, value) for ... if value]``.

    The map's flat key and value arrays are gathered by index rather than
    built as per-row lists. The source columns are stacked field-major into
    one string series (position ``field * n_rows + row``). Walking positions
    in row-major order (row, then :data:`_PRODUCT_MAP_FIELDS` order) and
    keeping those whose value is non-empty gives the gather indices for the
    flat values; ``position // n_rows`` is each entry's field, which indexes
    the key names; and because the kept positions are sorted by row, each
    row's map offset is a ``search_sorted`` over their row numbers.

    This is a measured choice. The earlier form, ``pl.concat_list`` over one
    ``when/then`` expression per attribute followed by ``list.drop_nulls``,
    produced the same array about 5x slower and was the largest single cost
    of rendering CUR 2.0 output.

    Args:
        hourly: The hourly rows chunk, with the product-attribute columns
            from :data:`_PRODUCT_MAP_FIELDS` (including the derived ones).

    Returns:
        The ``product`` column as a ``map<string, string>`` pyarrow array.
    """
    # A field whose source column the chunk lacks is skipped: ``product_name`` is only added
    # when the run has Marketplace subscriptions.
    fields = [(key, source) for key, source in _PRODUCT_MAP_FIELDS if source in hourly.columns]
    n_rows = hourly.height
    n_fields = len(fields)
    stacked = pl.concat([hourly.get_column(source) for _, source in fields], rechunk=True)
    flat_index = pl.int_range(n_rows * n_fields, dtype=pl.Int64, eager=True)
    positions = (flat_index % n_fields) * n_rows + flat_index // n_fields
    positions = positions.filter((stacked != "").fill_null(False).gather(positions))
    offsets = (positions % n_rows).search_sorted(
        pl.int_range(n_rows + 1, dtype=pl.Int64, eager=True), side="left"
    )
    keys = pl.Series([key for key, _ in fields], dtype=pl.String)
    flat_keys = keys.gather(positions // n_rows).to_arrow().cast(pa.string())
    flat_values = stacked.gather(positions).to_arrow().cast(pa.string())
    # Both from_arrays overloads require Int64Array offsets; pyarrow actually
    # accepts Int32Array offsets (verified at runtime -- see the identical
    # note in _map_array_from_struct_list), so no overload can match here.
    return cast(
        "pa.Array[Any]",
        pa.MapArray.from_arrays(  # type: ignore[call-overload]
            offsets.cast(pl.Int32).to_arrow(),
            flat_keys,
            flat_values,
        ),
    )


#: Slot 0 of a :func:`_tags_per_interval_array` result backs the
#: ``interval_idx == -1`` sentinel, so real interval ``i`` lives at ``i + 1``.
_TAG_SENTINEL_OFFSET = 1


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

    Slot 0 is reserved for the ``interval_idx == -1`` sentinel: it holds an
    *empty* list (not ``None``), so a row that belongs to no interval -- a
    future non-resource commitment fee row -- renders an empty tag map rather
    than a null one or an out-of-bounds gather. Interval ``i`` therefore lives
    at position ``i + 1``; :func:`_resource_tags_column` applies that offset.
    Reserving the slot also keeps the array non-empty when the ledger has no
    intervals at all, so gathering an all-sentinel chunk still works.

    Args:
        tags_by_interval: Filtered, sorted customer tags keyed by
            ``interval_idx``.
        prefix: Prepended to every key. CUR 2.0's ``resource_tags`` uses
            ``user_`` and its combined ``tags`` column uses ``resourceTags/``.

    Returns:
        A list<struct<key, value>> array of length ``len(tags_by_interval) + 1``
        (never empty), indexable by ``interval_idx + 1``.
    """
    size = (max(tags_by_interval) + 1) if tags_by_interval else 0
    dense: list[list[tuple[str, str]] | None] = [[]] * _TAG_SENTINEL_OFFSET + [None] * size
    converted: dict[tuple[tuple[str, str], ...], list[tuple[str, str]]] = {}
    for idx, tags in tags_by_interval.items():
        if not tags:
            continue
        formatted = converted.get(tags)
        if formatted is None:
            formatted = [(f"{prefix}{key}", value) for key, value in tags]
            converted[tags] = formatted
        dense[idx + _TAG_SENTINEL_OFFSET] = formatted
    return pa.array(dense, type=_TAG_LIST_STRUCT_TYPE)


def _resource_tags_column(hourly: pl.DataFrame, tags_per_interval: pa.Array[Any]) -> pa.Array[Any]:
    """Vectorized per-row tag map, gathered by ``interval_idx``.

    ``interval_idx == -1`` (a row belonging to no billing interval, such as a
    future non-resource commitment fee) is shifted onto
    :data:`_TAG_SENTINEL_OFFSET`'s reserved empty slot, so it gathers an empty
    list and renders an empty map instead of raising ``ArrowIndexError`` from
    ``pc.take``. Valid indices are shifted by the same offset.

    Args:
        hourly: The hourly rows chunk, with an ``interval_idx`` column.
        tags_per_interval: The dense per-interval tags array from
            :func:`_tags_per_interval_array` (built once per :func:`_iter_cur2_tables`
            call and reused across chunks).

    Returns:
        The tag column as a ``map<string, string>`` pyarrow array.
    """
    indices = pc.add(hourly["interval_idx"].to_arrow(), _TAG_SENTINEL_OFFSET)
    gathered = pc.take(tags_per_interval, indices)
    return _map_array_from_struct_list(gathered)


@cache
def _split_tag_key(prefix: str, key: str) -> str:
    """Render one split cost row tag key for a tag column.

    Customer tags take ``prefix`` as usual. AWS-generated split cost allocation
    labels (``aws:eks:namespace``, ``aws:ecs:serviceName``, ...) are not user
    tags: CUR 2.0 ``resource_tags`` keys them as snake case under ``aws_``
    (``aws_eks_namespace``, ``aws_ecs_service_name``), while the legacy-style
    ``tags`` column keeps the raw ``resourceTags/aws:...`` form.

    Args:
        prefix: ``user_`` for ``resource_tags``, ``resourceTags/`` for ``tags``.
        key: The tag key as recorded on the workload or host.

    Cached: a tag key is rendered once per block rather than once per row, and
    the AWS-generated branch runs a regular expression.

    Returns:
        The rendered key.
    """
    if key.startswith("aws:") and prefix == "user_":
        body = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", key[len("aws:") :])
        return "aws_" + re.sub(r"[^A-Za-z0-9]+", "_", body).lower()
    return f"{prefix}{key}"


@cache
def _split_tag_blob(
    host_tags: tuple[tuple[str, str], ...], workload_tags: tuple[tuple[str, str], ...]
) -> str:
    """Encode one split cost row's merged tag list.

    Cached: a pod or task keeps the same tags for every hour it bills, so the
    merge happens once per workload rather than once per row.

    Args:
        host_tags: The parent host's filtered customer tags.
        workload_tags: The pod's or task's own labels, as sorted items.

    Returns:
        ``key<sep>value<entry>...``, or ``""`` for an untagged workload.
    """
    tags = dict(host_tags)
    tags.update(workload_tags)
    return _SPLIT_TAG_ENTRY_SEPARATOR.join(
        f"{key}{_SPLIT_TAG_PAIR_SEPARATOR}{value}" for key, value in sorted(tags.items())
    )


def _decode_split_tags(blob: str) -> list[tuple[str, str]]:
    """Decode a :func:`_split_tag_blob` string back into ``(key, value)`` pairs."""
    pairs: list[tuple[str, str]] = []
    if not blob:
        return pairs
    for entry in blob.split(_SPLIT_TAG_ENTRY_SEPARATOR):
        key, _, value = entry.partition(_SPLIT_TAG_PAIR_SEPARATOR)
        pairs.append((key, value))
    return pairs


def _split_tags_column(hourly: pl.DataFrame, *, prefix: str) -> pa.Array[Any]:
    """Build a per-row tag map from split cost rows' own tag lists.

    A split cost row's tags are its parent host's customer tags merged with the
    pod's or task's own labels, so they cannot come from the dense per-interval
    tag array (which is keyed on ``interval_idx``). Only split cost rows carry
    ``_split_tags``; every other row is null there and keeps the interval's
    tags through :func:`pyarrow.compute.coalesce` at the call site.

    Args:
        hourly: The hourly rows chunk, with the encoded ``_split_tags`` column.
        prefix: Prepended to every key, matching the column being built
            (``user_`` for ``resource_tags``, ``resourceTags/`` for ``tags``).

    Returns:
        The tag column as a ``map<string, string>`` pyarrow array.
    """
    blobs = [blob or "" for blob in cast("list[str | None]", hourly["_split_tags"].to_list())]
    # One map entry list per distinct tag set: a block holds many rows per pod or
    # task but only a handful of distinct tag sets, so the struct arrays are
    # built once and gathered by index instead of per row.
    unique = list(dict.fromkeys(blobs))
    positions = {blob: index for index, blob in enumerate(unique)}
    mapped = pa.array(
        [
            [(_split_tag_key(prefix, key), value) for key, value in _decode_split_tags(blob)]
            or None
            for blob in unique
        ],
        type=_TAG_LIST_STRUCT_TYPE,
    )
    indices = pa.array([positions[blob] for blob in blobs], type=pa.int64())
    return _map_array_from_struct_list(pc.take(mapped, indices))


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


#: Separator for the description key; it never occurs in a CUR attribute.
_DESCRIPTION_KEY_SEPARATOR = "\x1f"


def _line_item_description_column(hourly: pl.DataFrame) -> pa.Array[Any]:
    """Build ``line_item_line_item_description`` for a chunk of usage rows.

    :func:`curgen.line_item_descriptions.describe_usage` is pure but
    Python-level, so this computes a description once per distinct combination
    of the attributes it reads -- the key columns are concatenated,
    dictionary-encoded, and only the unique values are passed to Python -- then
    gathers the results back by dictionary index. A multi-million-row run
    therefore costs one call per distinct combination (dozens to hundreds)
    rather than one per row, and no per-row Python loop is involved.

    Commitment rows keep the text ``_allocated_row_dict`` / ``_fee_row_dict``
    already set: the generated array is coalesced underneath the existing
    column, so RI and Savings Plan wording is never overwritten. ``rate`` is
    rendered with Polars' shortest round-trip float repr and parsed back with
    :func:`float`, which recovers the identical float rather than an
    approximation.

    Args:
        hourly: A rendered chunk, after :func:`_with_derived_product_columns`
            (which adds ``product_storage_class``) and after the optional
            Marketplace ``product_name`` column is added.

    Returns:
        A ``string`` array with one description per row, ready for
        :func:`pyarrow.Table.from_pydict`.
    """
    product_name = pl.col("product_name") if "product_name" in hourly.columns else pl.lit("")
    key = hourly.select(
        pl.concat_str(
            [
                pl.col("product_code").fill_null(""),
                pl.col("usage_type").fill_null(""),
                pl.col("operation").fill_null(""),
                pl.col("pricing_unit").fill_null(""),
                pl.col("rate").cast(pl.String).fill_null(""),
                pl.col("region").fill_null(""),
                pl.col("instance_type").fill_null(""),
                pl.col("lb_type").fill_null(""),
                pl.col("product_storage_class").fill_null(""),
                product_name.fill_null(""),
            ],
            separator=_DESCRIPTION_KEY_SEPARATOR,
        ).alias("__description_key")
    )["__description_key"]
    encoded = cast("pa.DictionaryArray[Any, Any]", pc.dictionary_encode(key.to_arrow()))
    descriptions: list[str] = []
    # Every key column is null-filled first, so no dictionary value is null.
    for value in cast("list[str]", encoded.dictionary.to_pylist()):
        parts = value.split(_DESCRIPTION_KEY_SEPARATOR)
        descriptions.append(
            describe_usage(
                product_code=parts[0],
                usage_type=parts[1],
                operation=parts[2],
                pricing_unit=parts[3],
                rate=float(parts[4]),
                region=parts[5],
                instance_type=parts[6],
                lb_type=parts[7],
                storage_class=parts[8],
                product_name=parts[9],
            )
        )
    mapped = pa.array(descriptions, type=pa.string())
    generated = pc.take(mapped, encoded.indices)
    if "line_item_line_item_description" not in hourly.columns:
        return cast("pa.Array[Any]", generated)
    existing = hourly["line_item_line_item_description"].to_arrow().cast(pa.string())
    return cast("pa.Array[Any]", pc.coalesce(existing, generated))


#: Separator for the composite key of the zone lookup (resource IDs, regions and
#: zone names never contain it).
_ZONE_LOOKUP_SEPARATOR = "\x1f"


def _resolved_availability_zone(hourly: pl.DataFrame) -> pl.Expr:
    """Resolve every row's Availability Zone from the shared zone resolver.

    One ``resolve_availability_zone`` call per distinct
    ``(resource_id, region, availability_zone_pin)`` triple in the chunk -- not
    per row -- then a ``replace_strict`` lookup keyed on the triple, so the
    vectorized render keeps a Python-resolution cost proportional to the number
    of distinct resources rather than the number of hourly rows.

    Args:
        hourly: A rendered chunk carrying at least ``region`` and (normally)
            ``resource_id`` and ``availability_zone_pin``.

    Returns:
        An expression yielding the resolved zone per row, or null where the
        resolver returns none (no region, no pin).
    """
    resource_id = (
        pl.col("resource_id").fill_null("")
        if "resource_id" in hourly.columns
        else pl.lit("", dtype=pl.String)
    )
    region = pl.col("region").fill_null("")
    zone_pin = (
        pl.col("availability_zone_pin").fill_null("")
        if "availability_zone_pin" in hourly.columns
        else pl.lit("", dtype=pl.String)
    )
    unique_triples = hourly.select(
        resource_id=resource_id, region=region, zone_pin=zone_pin
    ).unique()
    zone_by_triple = {
        _ZONE_LOOKUP_SEPARATOR.join((rid, region_code, pin)): resolve_availability_zone(
            rid, region_code, pin or None
        )
        for rid, region_code, pin in unique_triples.iter_rows()
    }
    return pl.concat_str(
        [resource_id, region, zone_pin], separator=_ZONE_LOOKUP_SEPARATOR
    ).replace_strict(zone_by_triple, default=None, return_dtype=pl.String)


def _with_derived_product_columns(
    hourly: pl.DataFrame, formatted_rates: pa.Array[Any]
) -> pl.DataFrame:
    """Add the CUR 2.0 product/pricing columns that are derived from a row.

    These are the columns AWS populates that CURGen can compute from data it
    already has: location mirrors the region, operation and pricing unit mirror
    the line item, the instance family comes from the instance type, SKUs and
    rate IDs are stable hashes, and the legal entity is a constant for the
    simulated seller. The Availability Zone is not a constant: it is resolved
    per row through :func:`curgen.zones.resolve_availability_zone` (see
    :func:`_resolved_availability_zone`). The columns are added once per
    rendered chunk and consumed by both the scalar columns and the ``product``
    map.

    Args:
        hourly: The hourly rows chunk.
        formatted_rates: The chunk's ``line_item_unblended_rate`` strings, used
            so rate IDs hash exactly the rate value that is rendered.

    Returns:
        The frame with the derived columns added.
    """
    outbound = pl.col("usage_type").str.ends_with("-AWS-Out-Bytes")
    inbound = pl.col("usage_type").str.ends_with("-AWS-In-Bytes")
    family = (
        pl.when(pl.col("usage_type").str.contains("EBS:", literal=True))
        .then(pl.lit("Storage"))
        .when(
            (pl.col("product_code") == "AmazonEC2")
            & pl.col("usage_type").str.starts_with("NatGateway")
        )
        .then(pl.lit("NAT Gateway"))
        .when(
            (pl.col("product_code") == "AmazonEC2")
            & (
                pl.col("usage_type").str.contains("DataTransfer-Regional-Bytes", literal=True)
                | outbound
                | inbound
            )
        )
        .then(pl.lit("Data Transfer"))
        .otherwise(
            pl.col("product_code").replace_strict(
                {**_PRODUCT_FAMILY_BY_PRODUCT_CODE, **_COMMITMENT_PRODUCT_FAMILIES},
                default=None,
                return_dtype=pl.String,
            )
        )
    )
    if "availability_zone" in hourly.columns:
        # Commitment rows carry an explicit zone: a zonal RI's rows and fees
        # keep its Availability Zone, while regional RIs and Savings Plans have
        # none. Resolving a zone here would invent one for a regional
        # commitment, so only the zero-commitment fast path (where usage rows
        # have no zone column yet) resolves one from the resource.
        availability_zone = pl.col("availability_zone")
    else:
        availability_zone = (
            pl.when(
                pl.col("product_code").is_in(sorted(_ZONAL_PRODUCT_CODES))
                & (pl.col("region") != "")
            )
            .then(_resolved_availability_zone(hourly))
            .otherwise(None)
        )
    if "_split_availability_zone" in hourly.columns:
        # Split cost rows inherit the parent host's zone: AmazonEKS and
        # AmazonECS are regional products, and the pod or task ARN's own bytes
        # would derive a different (wrong) zone.
        availability_zone = pl.coalesce([availability_zone, pl.col("_split_availability_zone")])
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
        product_transfer_type=pl.when(outbound)
        .then(pl.lit(inter_region_transfer_type(outbound=True)))
        .when(inbound)
        .then(pl.lit(inter_region_transfer_type(outbound=False)))
        .otherwise(None),
        product_from_location=(
            pl.col("from_location")
            if "from_location" in hourly.columns
            else pl.lit(None, dtype=pl.String)
        ),
        product_from_location_type=(
            pl.col("from_location_type")
            if "from_location_type" in hourly.columns
            else pl.lit(None, dtype=pl.String)
        ),
        product_from_region_code=(
            pl.col("from_region_code")
            if "from_region_code" in hourly.columns
            else pl.lit(None, dtype=pl.String)
        ),
        product_to_location=(
            pl.col("to_location")
            if "to_location" in hourly.columns
            else pl.lit(None, dtype=pl.String)
        ),
        product_to_location_type=(
            pl.col("to_location_type")
            if "to_location_type" in hourly.columns
            else pl.lit(None, dtype=pl.String)
        ),
        product_to_region_code=(
            pl.col("to_region_code")
            if "to_region_code" in hourly.columns
            else pl.lit(None, dtype=pl.String)
        ),
        product_storage_class=pl.when(pl.col("product_code") == "AmazonS3")
        .then(
            pl.col("volume_type").replace_strict(
                _S3_STORAGE_CLASS, default=None, return_dtype=pl.String
            )
        )
        .otherwise(None),
        line_item_availability_zone=availability_zone,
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


#: Line-item types that never get a discount line item even when the scenario
#: discounts their service. ``SavingsPlanCoveredUsage`` and its
#: ``SavingsPlanNegation`` offset carry the same charge with opposite
#: ``line_item_unblended_cost``, so one discount row for each would add two rows
#: that cancel to nothing -- the pair already reconciles gross to net on its own.
#: Their ``savings_plan_net_savings_plan_effective_cost`` columns *are* scaled:
#: that column is the amortized share of the commitment fee the discount lowers,
#: not the covered charge.
_DISCOUNT_EXEMPT_LINE_ITEM_TYPES = DISCOUNT_EXEMPT_LINE_ITEM_TYPES

#: CUR 2.0's ``discount`` column: a key-value struct of discount types.
_DISCOUNT_MAP_TYPE = pa.map_(pa.string(), pa.float64())

#: Frame-only column carrying the credit-eligible part of a charge, so the
#: adjustment accumulator can tell a discount earned on eligible usage from one
#: earned on an upfront fee: the former lowers the credit-eligible amount with
#: the tax base, the latter only the tax base (an upfront fee is never
#: credit-eligible). It is copied onto the discount row its charge interleaves,
#: and is never rendered into a CUR 2.0 column.
_CREDIT_BASE_COLUMN = "_credit_base"


def _with_discounted_nets(frame: pl.DataFrame) -> pl.DataFrame:
    """Scale every ``*_net_*`` frame column from its gross twin by ``1 - rate``.

    Commitment rows are tabulated with their ``*_net_*`` column already equal to
    the gross value (see :func:`_with_nets`); a scenario discount rewrites it
    from that gross twin. CUR 2.0 names a net column by inserting ``net_`` after
    the group prefix (``reservation_net_effective_cost`` beside
    ``reservation_effective_cost``), so the twin is the name with its one
    ``_net_`` segment removed. A null net stays null; the two base
    ``line_item_net_*`` columns are built in :func:`_build_cur2_table`. The split
    cost columns are the one exception, and are left alone: see below.

    Args:
        frame: A chunk of hourly or daily rows, carrying ``discount_rate``.

    Returns:
        The frame with its net columns scaled.
    """
    # ``split_line_item_net_*`` is not a gross twin scaled by the rate: a split
    # row's net pair is apportioned from the host hour's own net effective cost,
    # which is already net of the discount, and the row itself carries no
    # ``discount_rate``. Recomputing it from ``split_line_item_*cost`` would
    # replace the net basis with the gross one.
    net_columns = [
        name
        for name in frame.columns
        if "_net_" in name and not name.startswith("split_line_item_")
    ]
    if not net_columns:
        return frame
    factor = 1.0 - pl.col("discount_rate")
    return frame.with_columns(
        (pl.col(name.replace("_net_", "_", 1)).cast(pl.Float64) * factor).alias(name)
        for name in net_columns
    )


def _discount_columns(
    frame: pl.DataFrame, discount: DiscountPolicy, is_discount_row: pa.Array[Any]
) -> dict[str, pa.Array[Any]]:
    """Build CUR 2.0's ``discount`` map and ``discount_total_discount`` columns.

    A discounted charge carries the amount it saves in both places: the scalar
    total and one entry under the discount's map key. The amount is
    ``rate * line_item_unblended_cost`` (negative, because it lowers the bill),
    which is exactly what the matching :class:`EdpDiscount` line item bills, so
    gross minus the discount equals net. A row that saves nothing -- an
    undiscounted one, or one whose amount is zero -- leaves both columns null,
    as does the discount line item itself (its saving *is* its amount).

    Args:
        frame: A rendered chunk of hourly or daily rows.
        discount: The scenario's resolved discount.
        is_discount_row: Which rows are the discount line items themselves.

    Returns:
        The two column arrays, keyed by pinned column name.
    """
    rate = frame["discount_rate"].to_arrow()
    gross = frame["hourly_cost"].to_arrow()
    discounted = (
        frame.select(
            (pl.col("discount_rate") > 0)
            & (pl.col("hourly_cost") != 0)
            & ~pl.col("line_item_type").is_in(list(_DISCOUNT_EXEMPT_LINE_ITEM_TYPES))
        )
        .to_series()
        .to_arrow()
    )
    discounted = pc.and_(discounted, pc.invert(is_discount_row))
    total = pc.negate(pc.multiply(rate, gross))
    return {
        "discount_total_discount": pc.if_else(
            discounted, total, pa.scalar(None, type=pa.float64())
        ),
        "discount": _discount_map_column(discounted, total, discount.map_key),
    }


def _discount_map_column(
    discounted: pa.Array[Any], values: pa.Array[Any], key: str
) -> pa.Array[Any]:
    """Build the ``discount`` map: ``{key: value}`` on ``discounted`` rows, null elsewhere.

    Args:
        discounted: Boolean mask of the rows that carry a discount entry.
        values: The discount amount per row (used only where ``discounted``).
        key: The discount's map key, e.g. ``edp_discount``.

    Returns:
        A ``map<string, double>`` array with one entry per discounted row.
    """
    counts = pc.cast(discounted, pa.int64())
    offsets = cast(
        "pa.Int64Array",
        pa.concat_arrays([pa.array([0], type=pa.int64()), pc.cumulative_sum(counts)]),
    )
    size = int(pc.sum(counts).as_py() or 0)
    entries = pa.MapArray.from_arrays(
        offsets,
        pa.array([key] * size, type=pa.string()),
        pc.filter(values, discounted),
    )
    return cast(
        "pa.Array[Any]",
        pc.if_else(discounted, entries, pa.scalar(None, type=_DISCOUNT_MAP_TYPE)),
    )


def _with_discount_rows(frame: pl.DataFrame, discount: DiscountPolicy) -> pl.DataFrame:
    """Append one discount line item after every charge the scenario discounts.

    The extra row mirrors its charge's identity -- account, billing entity,
    product/service/region columns, usage type, resource, tags, billing period,
    timestamps -- so a consumer can attribute the discount to what earned it,
    and bills ``-rate * line_item_unblended_cost`` as an ``EdpDiscount`` /
    ``PrivateRateDiscount`` charge with no usage, rates or public cost. Its
    commitment attribution columns are null, exactly as on any other
    non-commitment row.

    The row is placed immediately after its charge (by interleaving on the
    frame's own order) rather than appended to the block, so ``usage_start``
    stays non-decreasing across the file and the period's
    ``identity_line_item_id`` ordinals are assigned in row order. Each discount
    row also inherits its charge's
    :data:`_CREDIT_BASE_COLUMN`, which the adjustment accumulator reads to lower
    the credit-eligible amount by the discount on eligible usage only.

    Args:
        frame: A sorted block of hourly or daily rows.
        discount: The scenario's resolved discount.

    Returns:
        The block with discount rows interleaved; unchanged when nothing in it
        is discounted.
    """
    if frame.height == 0:
        return frame
    # Null means "not discounted"; normalize before the mask and the negative
    # charge so a null rate can never turn the discount row into a null cost.
    frame = frame.with_columns(discount_rate=pl.col("discount_rate").fill_null(0.0))
    if _CREDIT_BASE_COLUMN not in frame.columns:
        # The eligible part of each charge, carried onto its discount row so an
        # adjustment computed from these rows can lower the credit-eligible
        # amount by a usage discount and leave a fee's discount out of it.
        frame = frame.with_columns(
            pl.when(pl.col("line_item_type").is_in(list(_UPFRONT_FEE_LINE_ITEM_TYPES)))
            .then(pl.lit(0.0, dtype=pl.Float64))
            .otherwise(pl.col("hourly_cost"))
            .alias(_CREDIT_BASE_COLUMN)
        )
    if "line_item_line_item_description" not in frame.columns:
        # A discount row needs its own wording; the renderer coalesces the
        # generated usage description underneath this column.
        frame = frame.with_columns(line_item_line_item_description=pl.lit(None, dtype=pl.String))
    discounted = (
        (pl.col("discount_rate") > 0)
        & (pl.col("hourly_cost") != 0)
        & ~pl.col("line_item_type").is_in(list(_DISCOUNT_EXEMPT_LINE_ITEM_TYPES))
    )
    indexed = frame.with_row_index("__row")
    charges = indexed.filter(discounted)
    if charges.height == 0:
        return frame
    rows = charges.with_columns(
        line_item_type=pl.lit(discount.line_item_type),
        hourly_cost=-(pl.col("discount_rate") * pl.col("hourly_cost")),
        quantity=pl.lit(0.0),
        public_on_demand_cost=pl.lit(0.0),
        public_on_demand_rate=pl.lit(0.0),
        line_item_line_item_description=pl.lit(discount.description),
    )
    commitment_columns = [
        name
        for name in frame.columns
        if name in set(_commitment_column_names()) - {"line_item_line_item_description"}
    ]
    if commitment_columns:
        rows = rows.with_columns(
            pl.lit(None, dtype=frame.schema[name]).alias(name) for name in commitment_columns
        )
    combined = pl.concat(
        [
            indexed.with_columns(__order=pl.col("__row") * 2),
            rows.with_columns(__order=pl.col("__row") * 2 + 1),
        ]
    )
    return combined.sort("__order").drop("__row", "__order")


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
    marketplace_products: Mapping[str, tuple[str, str]] | None = None,
    discount: DiscountPolicy | None = None,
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
        row_offset: Number of rows already emitted in this period's earlier
            chunks, so ``identity_line_item_id`` -- the period's
            ``YYYY-MM-`` month prefix plus a nine-digit ordinal starting at
            ``000000001`` in each billing period -- continues after them.
        marketplace_products: Marketplace product code -> ``(seller, product
            name)``. Rows with one of these codes bill under the AWS
            Marketplace entity with the seller as legal entity. Empty or
            ``None`` for a run without Marketplace subscriptions.
        discount: The scenario's resolved discount, or ``None`` when it declares
            none. When set, every ``*_net_*`` column is the gross twin times
            ``1 - discount_rate``, ``discount_total_discount`` and the
            ``discount`` map are filled on discounted rows, and the
            ``EdpDiscount`` / ``PrivateRateDiscount`` rows (already appended to
            the frame by :func:`_with_discount_rows`) render as negative
            charges with no net amount, usage or rates.

    Returns:
        A pyarrow table with exactly the pinned CUR 2.0 schema; columns this
        renderer does not populate are null.
    """
    n = hourly.height
    period_start, period_end = (
        _ensure_utc(billing_period[0]),
        _ensure_utc(billing_period[1]),
    )

    is_discount_row: pa.Array[Any] | None = None
    discount_factor: pa.Array[Any] | None = None
    if discount is not None:
        # Net columns are written as gross when the row is built; a discount
        # rewrites them here, from the gross twin, once the row is final
        # (a daily row has already summed its hours into that twin). A path that
        # did not resolve a rate leaves the column null, and null means "not
        # discounted", so normalize it once before any arithmetic.
        hourly = hourly.with_columns(discount_rate=pl.col("discount_rate").fill_null(0.0))
        hourly = _with_discounted_nets(hourly)
        discount_factor = pc.subtract(
            pa.scalar(1.0, type=pa.float64()), hourly["discount_rate"].to_arrow()
        )
        is_discount_row = cast(
            "pa.Array[Any]",
            pc.equal(
                hourly["line_item_type"].to_arrow().cast(pa.string()),
                pa.scalar(discount.line_item_type, type=pa.string()),
            ),
        )

    rates = _formatted_rate_column(hourly["rate"].to_arrow())
    # Public on-demand rates equal the charged rates unless commitment
    # allocation marked a row as discounted, so only format a second time when
    # they actually diverge for some row.
    public_on_demand_rates = (
        rates
        if hourly["public_on_demand_rate"].equals(hourly["rate"])
        else _formatted_rate_column(hourly["public_on_demand_rate"].to_arrow())
    )
    net_cost_array = hourly["hourly_cost"].to_arrow()
    # ``line_item_unblended_rate``/``line_item_blended_rate``, before the
    # discount nulls them on its own line items.
    rendered_rates = rates
    net_rates = rates
    if discount is not None and discount_factor is not None:
        # A discount line item bills a single negative charge: it carries no
        # usage and no rate of its own, so its rate columns are null and it
        # contributes nothing to the net total. Every other row's net amount
        # and net rate are what the account actually pays.
        null_string = pa.scalar(None, type=pa.string())
        net_cost_array = pc.if_else(
            is_discount_row,
            pa.scalar(0.0, type=pa.float64()),
            pc.multiply(hourly["hourly_cost"].to_arrow(), discount_factor),
        )
        net_rates = pc.if_else(
            is_discount_row,
            null_string,
            _formatted_rate_column(pc.multiply(hourly["rate"].to_arrow(), discount_factor)),
        )
        rendered_rates = pc.if_else(is_discount_row, null_string, rates)
        public_on_demand_rates = pc.if_else(is_discount_row, null_string, public_on_demand_rates)
    hourly = _with_derived_product_columns(hourly, rates)
    schema = cur2_schema()

    def _constant(name: str, value: object) -> pa.Array[Any]:
        # One value repeated down the chunk. pa.repeat builds the array in C;
        # a ``[value] * n`` list made from_pydict convert n Python objects.
        return cast("pa.Array[Any]", pa.repeat(pa.scalar(value, type=schema.field(name).type), n))

    billing_entities = _constant("bill_billing_entity", _DEFAULT_BILLING_ENTITY)
    legal_entities = _constant("line_item_legal_entity", _DEFAULT_LEGAL_ENTITY)
    if marketplace_products:
        sellers = {code: seller for code, (seller, _) in marketplace_products.items()}
        names = {code: name for code, (_, name) in marketplace_products.items()}
        hourly = hourly.with_columns(
            product_name=pl.col("product_code").replace_strict(
                names, default="", return_dtype=pl.String
            )
        )
        entities = hourly.select(
            billing_entity=pl.when(pl.col("product_code").is_in(sorted(sellers)))
            .then(pl.lit(MARKETPLACE_BILLING_ENTITY))
            .otherwise(pl.lit(_DEFAULT_BILLING_ENTITY)),
            legal_entity=pl.col("product_code").replace_strict(
                sellers, default=_DEFAULT_LEGAL_ENTITY, return_dtype=pl.String
            ),
        )
        billing_entities = entities["billing_entity"].to_arrow().cast(pa.string())
        legal_entities = entities["legal_entity"].to_arrow().cast(pa.string())
    # Commitment fee rows belong to no resource; POLARS needs a non-null value
    # to sort deterministically, so they carry ``""`` and CUR renders that as a
    # null resource ID, as AWS does for fee line items.
    resource_ids = (
        hourly.select(
            pl.when(pl.col("resource_id") == "")
            .then(None)
            .otherwise(pl.col("resource_id"))
            .alias("resource_id")
        )["resource_id"]
        .to_arrow()
        .cast(pa.string())
    )
    account_ids = hourly["account_id"].to_arrow().cast(pa.string())
    product_codes = hourly["product_code"].to_arrow().cast(pa.string())
    usage_types = hourly["usage_type"].to_arrow().cast(pa.string())
    region_codes = hourly["region"].to_arrow().cast(pa.string())
    starts = hourly["usage_start"].to_arrow()
    ends = hourly["usage_end"].to_arrow()
    cost_array = hourly["hourly_cost"].to_arrow()
    public_on_demand_cost_array = hourly["public_on_demand_cost"].to_arrow()
    quantity_array = hourly["quantity"].to_arrow()
    pricing_unit_col = hourly["pricing_unit"].to_arrow().cast(pa.string())
    operation_col = hourly["operation"].to_arrow().cast(pa.string())
    line_item_types = hourly["line_item_type"].to_arrow().cast(pa.string())
    pricing_terms = hourly["pricing_term"].to_arrow().cast(pa.string())
    if is_discount_row is not None:
        # AWS leaves a discount line item's rate identifiers and pricing term
        # empty: it is not a priced SKU, it is an adjustment to one. The SKU and
        # the ``product`` map stay mirrored so the adjustment can be attributed.
        pricing_terms = pc.if_else(
            is_discount_row, pa.scalar(None, type=pa.string()), pricing_terms
        )

    derived = hourly.select(
        identity_line_item_id=pl.concat_str(
            [
                pl.lit(f"{period_start:%Y-%m}-"),
                pl.int_range(row_offset + 1, row_offset + n + 1, dtype=pl.Int64)
                .cast(pl.Utf8)
                .str.zfill(9),
            ]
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
    if is_discount_row is not None:
        null_string = pa.scalar(None, type=pa.string())
        pricing_rate_code_col = pc.if_else(is_discount_row, null_string, pricing_rate_code_col)
        pricing_rate_id_col = pc.if_else(is_discount_row, null_string, pricing_rate_id_col)
    if "_split_tags" in hourly.columns:
        # Split cost rows carry their own tag list (the parent host's customer
        # tags merged with the pod's or task's), which no per-interval tag array
        # can express. Their ``interval_idx`` points at a tag-less sentinel
        # interval, so the gathered array is null for exactly those rows and
        # ``coalesce`` picks the row's own tags.
        split_tag_columns = {
            prefix: _split_tags_column(hourly, prefix=prefix)
            for prefix in ("user_", "resourceTags/")
        }
        resource_tags_col = pc.coalesce(
            _resource_tags_column(hourly, tags_per_interval), split_tag_columns["user_"]
        )
        tags_col = pc.coalesce(
            _resource_tags_column(hourly, all_tags_per_interval),
            split_tag_columns["resourceTags/"],
        )
    else:
        resource_tags_col = _resource_tags_column(hourly, tags_per_interval)
        tags_col = _resource_tags_column(hourly, all_tags_per_interval)

    data: dict[str, Any] = {
        "bill_bill_type": _constant("bill_bill_type", _DEFAULT_BILL_TYPE),
        "bill_billing_entity": billing_entities,
        "bill_billing_period_end_date": _constant("bill_billing_period_end_date", period_end),
        "bill_billing_period_start_date": _constant("bill_billing_period_start_date", period_start),
        "bill_invoice_id": _constant("bill_invoice_id", invoice_id),
        "bill_invoicing_entity": _constant("bill_invoicing_entity", _DEFAULT_INVOICING_ENTITY),
        "bill_payer_account_id": payer_account_ids_col,
        "bill_payer_account_name": payer_account_names_col,
        "identity_line_item_id": identity_line_item_id,
        "identity_time_interval": identity_time_interval,
        "line_item_availability_zone": availability_zone_col,
        "line_item_blended_cost": cost_array,
        "line_item_blended_rate": rendered_rates,
        "line_item_currency_code": _constant("line_item_currency_code", _DEFAULT_CURRENCY),
        "line_item_legal_entity": legal_entities,
        "line_item_line_item_description": _line_item_description_column(hourly),
        "line_item_line_item_type": line_item_types,
        "line_item_net_unblended_cost": net_cost_array,
        "line_item_net_unblended_rate": net_rates,
        "line_item_operation": operation_col,
        "line_item_product_code": product_codes,
        "line_item_resource_id": resource_ids,
        "line_item_unblended_cost": cost_array,
        "line_item_unblended_rate": rendered_rates,
        "line_item_usage_account_id": account_ids,
        "line_item_usage_account_name": account_names_col,
        "line_item_usage_amount": quantity_array,
        "line_item_usage_end_date": ends,
        "line_item_usage_start_date": starts,
        "line_item_usage_type": usage_types,
        "pricing_currency": _constant("pricing_currency", _DEFAULT_CURRENCY),
        "pricing_public_on_demand_cost": public_on_demand_cost_array,
        "pricing_public_on_demand_rate": public_on_demand_rates,
        "pricing_rate_code": pricing_rate_code_col,
        "pricing_rate_id": pricing_rate_id_col,
        "pricing_term": pricing_terms,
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
        "resource_tags": resource_tags_col,
        "tags": tags_col,
    }
    if discount is not None and is_discount_row is not None:
        data.update(_discount_columns(hourly, discount, is_discount_row))
    for name in schema.names:
        if name in data:
            continue
        field = schema.field(name)
        if name in hourly.columns:
            column = hourly[name].to_arrow()
            if field.type == pa.string():
                # Polars renders String as Arrow ``large_string``; the pinned
                # schema is ``string``, so narrow it back.
                column = column.cast(pa.string())
            data[name] = column
        else:
            data[name] = pa.nulls(n, type=field.type)
    return pa.Table.from_pydict(data, schema=schema)


#: CUR 2.0's chunking is the shared one (see :func:`curgen.hourly.rechunk`).
_rechunk = rechunk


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
    marketplace_products: Mapping[str, tuple[str, str]] | None = None,
    discount: DiscountPolicy | None = None,
    tag_arrays: tuple[pa.Array[Any], pa.Array[Any]] | None = None,
    jobs: int = 1,
) -> Iterator[pa.Table]:
    """Lazily build one pyarrow table per chunk of hourly rows.

    Re-cuts the windows from :func:`_iter_hourly_windows` into chunks of
    exactly ``chunk_size`` rows (see :func:`_rechunk`) and threads a running
    row offset through so ``identity_line_item_id`` -- the period's
    ``YYYY-MM-`` month prefix plus a nine-digit ordinal starting at
    ``000000001`` in each billing period -- continues across the period's
    chunks. ``tags_by_interval`` is converted to two dense per-interval arrays
    (``user_`` for ``resource_tags``, ``resourceTags/`` for ``tags``) reused by
    every chunk's gather; a caller rendering several periods passes them in as
    ``tag_arrays`` so they are built once per run, not per period.

    With ``jobs > 1`` up to ``jobs`` chunks render at once on worker threads
    (see :func:`curgen.parallel.ordered_map`). Each chunk's row offset is fixed
    before it is handed off and results come back in order, so the tables are
    identical to a serial render. At most ``2 * jobs`` chunks are in flight.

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
        row_offset: Rows already emitted in this period's earlier chunks. The
            per-period month prefix and ordinal keep
            ``identity_line_item_id`` unique across the whole run even though
            each period restarts its ordinal at 1.
        chunk_size: Rows per rendered table; must divide the writer's
            row-group size.
        marketplace_products: Marketplace product code -> ``(seller, product
            name)``; see :func:`_build_cur2_table`.
        discount: The scenario's resolved discount; see
            :func:`_build_cur2_table`.
        tag_arrays: ``(user_ tags, resourceTags/ tags)`` already built from
            ``tags_by_interval`` by :func:`_cur2_tag_arrays`, or ``None`` to
            build them here.
        jobs: Worker threads rendering chunks; ``1`` renders on the calling
            thread.

    Yields:
        One pyarrow table per chunk, in row order. Yields nothing when there
        are no windows.
    """
    tags_per_interval, all_tags_per_interval = (
        tag_arrays if tag_arrays is not None else _cur2_tag_arrays(tags_by_interval)
    )

    def offset_chunks() -> Iterator[tuple[pl.DataFrame, int]]:
        offset = row_offset
        for chunk in _rechunk(windows, chunk_size):
            yield chunk, offset
            offset += chunk.height

    def render(job: tuple[pl.DataFrame, int]) -> pa.Table:
        chunk, offset = job
        return _build_cur2_table(
            chunk,
            tags_per_interval=tags_per_interval,
            all_tags_per_interval=all_tags_per_interval,
            account_names=account_names,
            payer_account_ids=payer_account_ids,
            billing_period=billing_period,
            invoice_id=invoice_id,
            row_offset=offset,
            marketplace_products=marketplace_products,
            discount=discount,
        )

    yield from ordered_map(render, offset_chunks(), jobs)


def _cur2_tag_arrays(
    tags_by_interval: Mapping[int, tuple[tuple[str, str], ...]],
) -> tuple[pa.Array[Any], pa.Array[Any]]:
    """Both dense per-interval tag arrays CUR 2.0 gathers from.

    Args:
        tags_by_interval: Filtered, sorted customer tags keyed by
            ``interval_idx``.

    Returns:
        ``(user_-prefixed, resourceTags/-prefixed)`` arrays from
        :func:`_tags_per_interval_array`.
    """
    return (
        _tags_per_interval_array(tags_by_interval, prefix="user_"),
        _tags_per_interval_array(tags_by_interval, prefix="resourceTags/"),
    )


def _record_base_costs(
    frame: pl.DataFrame,
    accumulator: BaseCostAccumulator | None,
    period: tuple[datetime, datetime],
    marketplace_codes: Mapping[str, tuple[str, str]],
    discount: DiscountPolicy | None = None,
    *,
    support_costs: BaseCostAccumulator | None = None,
) -> None:
    """Fold one rendered window's charges into the run's adjustment buckets.

    Only ``line_item_line_item_type``, the billing entity and whether a row is
    a usage/recurring charge or an upfront fee matter here: the credit base
    excludes upfront fees and every Marketplace row, while the tax base keeps
    everything. Rows are grouped before they reach Python, so a million-row
    window costs one accumulator call per (account, product code, entity, day).

    When the scenario declares a discount the block already carries one negative
    ``EdpDiscount``/``PrivateRateDiscount`` row per discounted charge, so summing
    its ``hourly_cost`` is the after-discount charge every renderer bills. The
    credit base follows the same rule for usage: a discount row is eligible
    exactly when the charge it discounts was, so the eligible base is the
    after-discount amount too. An upfront fee's discount is the one exception --
    fees are never credit-eligible, so their discount must not lower the
    eligible base, only the tax base.

    ``support_costs``, when given, receives the *gross* charge per bucket: the
    negative discount rows and any support line are filtered out, so the AWS
    Support fee base stays what the account spent before discounts. Marketplace
    rows stay in the bucket; :func:`curgen.support.compute_period_support`
    excludes them unless the policy opts in.

    Args:
        frame: A block of rendered row columns (hourly or rolled up to a day),
            with the discount rows already interleaved when one is declared.
        accumulator: The run's adjustment accumulator, or ``None`` when the
            scenario declares no adjustments.
        period: The block's billing period ``(start, exclusive end)``.
        marketplace_codes: Marketplace product code -> listing details; those
            rows bill under the AWS Marketplace entity.
        discount: The scenario's resolved discount, or ``None``. Its presence is
            what makes a discount row's own amount credit-eligible.
        support_costs: The gross-charge accumulator the support fee base reads,
            or ``None`` when the scenario declares no support plan.
    """
    if frame.height == 0 or (accumulator is None and support_costs is None):
        return
    is_marketplace = (
        pl.col("product_code").is_in(sorted(marketplace_codes))
        if marketplace_codes
        else pl.lit(False)
    )
    columns: dict[str, pl.Expr] = {
        "day": pl.col("usage_start").dt.date(),
        "billing_entity": pl.when(is_marketplace)
        .then(pl.lit(MARKETPLACE_BILLING_ENTITY))
        .otherwise(pl.lit(_DEFAULT_BILLING_ENTITY)),
    }
    if accumulator is not None:
        if discount is not None and _CREDIT_BASE_COLUMN in frame.columns:
            eligible_cost = (
                pl.when(is_marketplace)
                .then(pl.lit(0.0))
                .otherwise(
                    pl.when(pl.col("line_item_type") == discount.line_item_type)
                    .then(-(pl.col(_CREDIT_BASE_COLUMN) * pl.col("discount_rate")))
                    .otherwise(pl.col(_CREDIT_BASE_COLUMN))
                )
            )
        else:
            credit_eligible = ~is_marketplace & ~pl.col("line_item_type").is_in(
                sorted(_UPFRONT_FEE_LINE_ITEM_TYPES)
            )
            eligible_cost = pl.when(credit_eligible).then(pl.col("hourly_cost")).otherwise(0.0)
        columns["eligible_cost"] = eligible_cost
    if support_costs is not None:
        # The gross base: exclude the scenario's own negative discount rows and
        # any support line already present, so neither can shrink the fee.
        excluded = pl.col("product_code").str.starts_with(SUPPORT_PRODUCT_CODE_PREFIX)
        if discount is not None:
            excluded = excluded | (pl.col("line_item_type") == discount.line_item_type)
        columns["support_cost"] = pl.when(excluded).then(0.0).otherwise(pl.col("hourly_cost"))
    grouped_by = frame.with_columns(**columns).group_by(
        ["account_id", "product_code", "billing_entity", "day"]
    )
    # Money is summed in fixed-point: f64 group sums depend on reduction order
    # once hourly amounts differ (see :mod:`curgen.exact_sum`).
    if accumulator is not None and support_costs is not None:
        grouped = grouped_by.agg(
            exact_sum(pl.col("hourly_cost")).alias("charge"),
            exact_sum(pl.col("eligible_cost")).alias("eligible"),
            exact_sum(pl.col("support_cost")).alias("support_charge"),
        )
    elif accumulator is not None:
        grouped = grouped_by.agg(
            exact_sum(pl.col("hourly_cost")).alias("charge"),
            exact_sum(pl.col("eligible_cost")).alias("eligible"),
        )
    else:
        grouped = grouped_by.agg(exact_sum(pl.col("support_cost")).alias("support_charge"))
    for record in grouped.iter_rows(named=True):
        if accumulator is not None:
            accumulator.add(
                period_start=period[0],
                account_id=str(record["account_id"]),
                product_code=str(record["product_code"]),
                billing_entity=str(record["billing_entity"]),
                usage_date=record["day"],
                amount=float(record["charge"]),
                eligible=float(record["eligible"]),
            )
        if support_costs is not None:
            support_costs.add(
                period_start=period[0],
                account_id=str(record["account_id"]),
                product_code=str(record["product_code"]),
                billing_entity=str(record["billing_entity"]),
                usage_date=record["day"],
                amount=float(record["support_charge"]),
                eligible=0,
            )


def _billed_resources(frame: pl.DataFrame) -> set[tuple[str, str, str]]:
    """The ``(account, product code, resource)`` triples a frame's rows bill.

    Used to validate a refund that names a resource, before anything is
    written.

    Args:
        frame: Anchored interval rows, which carry every interval's resource,
            account and product code.

    Returns:
        The triples whose ``resource_id`` is not empty.
    """
    rows = (
        frame.filter(pl.col("resource_id") != "")
        .select("account_id", "product_code", "resource_id")
        .unique()
    )
    return {
        (str(account), str(product), str(resource))
        for account, product, resource in rows.iter_rows()
    }


def _build_adjustment_table(
    records: Sequence[AdjustmentRecord],
    *,
    account_names: Mapping[str, str],
    payer_account_ids: Mapping[str, str],
    billing_period: tuple[datetime, datetime],
    invoice_id: str,
    row_offset: int,
    marketplace_products: Mapping[str, tuple[str, str]] | None = None,
) -> pa.Table:
    """Assemble credit, refund and tax records into a CUR 2.0 table.

    These rows bypass the interval ledger entirely: each is one synthetic line
    item whose charge period is the billing period (credits and tax) or one hour
    on the refund's date. Every cost column holds the signed amount, the public
    on-demand cost is zero (nothing was consumed at list price), and the row
    type, tax type and bill type carry the adjustment identity.

    Args:
        records: The period's adjustment records, in order.
        account_names: Account display names keyed by account ID.
        payer_account_ids: Effective payer account ID keyed by member account ID.
        billing_period: The period's ``(start, exclusive end)``.
        invoice_id: The period's deterministic invoice ID.
        row_offset: Rows already written in this period, so the adjustment
            rows' ``identity_line_item_id`` ordinals continue after them under
            the period's ``YYYY-MM-`` prefix.
        marketplace_products: Marketplace product code -> ``(seller, product
            name)``, so a tax row on a listing keeps that listing's identity.

    Returns:
        A pyarrow table with exactly the pinned CUR 2.0 schema.
    """
    schema = cur2_schema()
    n = len(records)
    period_start = _ensure_utc(billing_period[0])
    period_end = _ensure_utc(billing_period[1])
    amounts = [float(record.amount) for record in records]
    rate_strings = _formatted_rate_column(pa.array(amounts, type=pa.float64()))
    products = marketplace_products or {}
    sellers = {code: seller for code, (seller, _) in products.items()}
    names = {code: name for code, (_, name) in products.items()}

    def _values(column: str) -> list[Any]:
        return [getattr(record, column) for record in records]

    data: dict[str, Any] = {
        "bill_bill_type": [
            "Refund" if record.category is AdjustmentCategory.REFUND else _DEFAULT_BILL_TYPE
            for record in records
        ],
        "bill_billing_entity": _values("billing_entity"),
        "bill_billing_period_end_date": [period_end] * n,
        "bill_billing_period_start_date": [period_start] * n,
        "bill_invoice_id": [invoice_id] * n,
        "bill_invoicing_entity": [_DEFAULT_INVOICING_ENTITY] * n,
        "bill_payer_account_id": [payer_account_ids.get(record.account_id) for record in records],
        "bill_payer_account_name": [
            account_names.get(payer_account_ids.get(record.account_id) or "") for record in records
        ],
        "identity_line_item_id": [
            f"{period_start:%Y-%m}-{ordinal:09d}"
            for ordinal in range(row_offset + 1, row_offset + n + 1)
        ],
        "identity_time_interval": [
            f"{record.usage_start.strftime(_ISO_FORMAT)}/{record.usage_end.strftime(_ISO_FORMAT)}"
            for record in records
        ],
        "line_item_blended_cost": amounts,
        "line_item_blended_rate": rate_strings,
        "line_item_currency_code": [_DEFAULT_CURRENCY] * n,
        "line_item_legal_entity": [
            sellers.get(record.product_code, _DEFAULT_LEGAL_ENTITY) for record in records
        ],
        "line_item_line_item_description": [record.description for record in records],
        "line_item_line_item_type": [
            _ADJUSTMENT_LINE_ITEM_TYPE[record.category] for record in records
        ],
        "line_item_net_unblended_cost": amounts,
        "line_item_net_unblended_rate": rate_strings,
        "line_item_product_code": _values("product_code"),
        "line_item_resource_id": _values("resource_id"),
        "line_item_tax_type": _values("tax_type"),
        "line_item_unblended_cost": amounts,
        "line_item_unblended_rate": rate_strings,
        "line_item_usage_account_id": _values("account_id"),
        "line_item_usage_account_name": [
            account_names.get(record.account_id) for record in records
        ],
        "line_item_usage_amount": [1.0] * n,
        "line_item_usage_end_date": _values("usage_end"),
        "line_item_usage_start_date": _values("usage_start"),
        "pricing_currency": [_DEFAULT_CURRENCY] * n,
        "pricing_public_on_demand_cost": [0.0] * n,
        "pricing_public_on_demand_rate": _formatted_rate_column(
            pa.array([0.0] * n, type=pa.float64())
        ),
        "product_servicecode": _values("product_code"),
        "product": _product_map_column(
            pl.DataFrame(
                {
                    "product_code": [record.product_code for record in records],
                    **(
                        {"product_name": [names.get(record.product_code, "") for record in records]}
                        if names
                        else {}
                    ),
                }
            )
        ),
    }
    for field in schema:
        column = data.get(field.name)
        if column is None:
            data[field.name] = pa.nulls(n, type=field.type)
        elif isinstance(column, list):
            data[field.name] = pa.array(column, type=field.type)
    return pa.Table.from_pydict(data, schema=schema)


def _build_support_table(
    charge: SupportCharge,
    policy: SupportPolicy,
    discount: DiscountPolicy | None,
    *,
    account_names: Mapping[str, str],
    payer_account_ids: Mapping[str, str],
    billing_period: tuple[datetime, datetime],
    invoice_id: str,
    row_offset: int,
    usage_start: datetime,
    usage_end: datetime,
) -> pa.Table:
    """Assemble one billing period's AWS Support charge into a CUR 2.0 table.

    Support is a monthly plan fee rather than usage, so the row is synthesized
    outside the interval ledger: one ``Usage`` line item billed to the policy's
    billing account, with a quantity of one and the gross fee as its rate and
    cost. The charge period is the part of the calendar month the simulation
    covers, while ``bill_billing_period_*`` stays the full month, exactly as
    every other row of the period does.

    A scenario discount nets the row like any other charge: the gross
    ``line_item_unblended_cost`` stays the plan fee, every ``*_net_*`` column is
    scaled by ``1 - rate``, and one negative ``EdpDiscount`` /
    ``PrivateRateDiscount`` row is interleaved after it. That is why the frame
    is routed through :func:`_with_discount_rows` and then through the ordinary
    :func:`_build_cur2_table`, which keeps identity IDs, the ``product`` map and
    schema conformance identical to a usage row.

    Args:
        charge: The period's computed support charge.
        policy: The resolved support policy, supplying the product code, name,
            description and billing account.
        discount: The scenario's resolved discount, or ``None``.
        account_names: Account display names keyed by account ID.
        payer_account_ids: Effective payer account ID keyed by member account ID.
        billing_period: The period's ``(start, exclusive end)``.
        invoice_id: The period's deterministic invoice ID.
        row_offset: Rows already written in this period, so the support row's
            ``identity_line_item_id`` continues after them under the period's
            ``YYYY-MM-`` prefix.
        usage_start: First hour of the charge period.
        usage_end: Exclusive end of the charge period.

    Returns:
        A pyarrow table with exactly the pinned CUR 2.0 schema.
    """
    fee = float(charge.fee)
    discount_rate = (
        0.0
        if discount is None
        else discount.rate_for(policy.discount_service_key, marketplace=False)
    )
    frame = pl.DataFrame(
        [
            {
                "resource_id": None,
                "account_id": policy.billing_account,
                "region": "",
                "availability_zone_pin": None,
                "start_time": usage_start,
                "end_time": usage_end,
                "product_code": policy.product_code,
                "usage_type": "Dollar",
                "operation": "Support",
                "quantity": 1.0,
                "rate": fee,
                "pricing_unit": "Dollar",
                "hourly_cost": fee,
                "instance_type": "",
                "volume_type": "",
                "memory_size": "",
                "billing_mode": "",
                "lb_type": "",
                "interval_idx": -1,
                "line_item_type": _DEFAULT_LINE_ITEM_TYPE,
                "pricing_term": _DEFAULT_PRICING_TERM,
                "public_on_demand_cost": fee,
                "public_on_demand_rate": fee,
                "discount_rate": discount_rate,
                "usage_start": usage_start,
                "usage_end": usage_end,
                "product_name": policy.product_name,
                "line_item_line_item_description": policy.line_item_description,
            }
        ],
        schema={
            **_INTERVAL_USAGE_DTYPE,
            "usage_start": pl.Datetime("us", "UTC"),
            "usage_end": pl.Datetime("us", "UTC"),
            "product_name": pl.String,
            "line_item_line_item_description": pl.String,
        },
    )
    if discount is not None and discount_rate > 0:
        frame = _with_discount_rows(frame, discount)
    return _build_cur2_table(
        frame,
        tags_per_interval=_tags_per_interval_array({}, prefix="user_"),
        all_tags_per_interval=_tags_per_interval_array({}, prefix="resourceTags/"),
        account_names=account_names,
        payer_account_ids=payer_account_ids,
        billing_period=billing_period,
        invoice_id=invoice_id,
        row_offset=row_offset,
        discount=discount,
    )


#: CUR 2.0 spells a commitment's timestamps as UTC ISO-8601 strings.
_CUR2_TIMESTAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


#: Columns a commitment (as opposed to a plain usage) line item can populate.
#: They are exactly the ``reservation_*`` / ``savings_plan_*`` groups plus the
#: pricing and normalization columns AWS fills only on committed line items.
@cache
def _commitment_column_names() -> tuple[str, ...]:
    """Return the CUR 2.0 columns that only commitment line items populate."""
    schema = cur2_schema()
    names = [
        field.name for field in schema if field.name.startswith(("reservation_", "savings_plan_"))
    ]
    names.extend(
        (
            "line_item_normalization_factor",
            "line_item_normalized_usage_amount",
            "line_item_line_item_description",
            "pricing_lease_contract_length",
            "pricing_offering_class",
            "pricing_purchase_option",
        )
    )
    return tuple(names)


@cache
def _commitment_row_schema() -> dict[str, Any]:
    """Polars schema for a block of rows that may carry commitment columns."""
    schema = cur2_schema()
    dtypes: dict[str, Any] = {
        name: dtype
        for name, dtype in _INTERVAL_USAGE_DTYPE.items()
        if name not in ("start_time", "end_time")
    }
    dtypes["usage_start"] = pl.Datetime("us", "UTC")
    dtypes["usage_end"] = pl.Datetime("us", "UTC")
    dtypes["availability_zone"] = pl.String
    # Extra allocation-only columns, never rendered into a CUR 2.0 column.
    dtypes["service"] = pl.String
    dtypes["is_spot"] = pl.Boolean
    for name in _commitment_column_names():
        dtypes[name] = pl.String if schema.field(name).type == pa.string() else pl.Float64
    return dtypes


#: Total, hash-seed-independent ordering for commitment blocks. The ARN columns
#: are null on usage rows, so they are sorted with nulls first consistently.
_COMMITMENT_SORT_KEY = [
    "usage_start",
    "resource_id",
    "usage_type",
    "product_code",
    "line_item_type",
    "reservation_reservation_a_r_n",
    "savings_plan_savings_plan_a_r_n",
    "interval_idx",
]

#: Product metadata that lives on the interval, not on an allocated row, keyed
#: by ``interval_idx``: ``(volume_type, memory_size, billing_mode, lb_type)``.
_ProductMeta = tuple[str, str, str, str]
_NO_PRODUCT_META: _ProductMeta = ("", "", "", "")


def _format_commitment_timestamp(value: datetime | None) -> str | None:
    """Render a commitment timestamp as CUR 2.0's UTC ISO-8601 string."""
    if value is None:
        return None
    return _ensure_utc(value).strftime(_CUR2_TIMESTAMP_FORMAT)


def _optional_float(value: Decimal | int | None) -> float | None:
    """Convert an optional Decimal/int to float, preserving ``None``."""
    return None if value is None else float(value)


def _optional_str(value: Decimal | int | None) -> str | None:
    """Render an optional Decimal/int as its exact decimal string."""
    return None if value is None else str(value)


def _with_nets(values: dict[str, Any], column: str, value: float | None, net_column: str) -> None:
    """Set a column and its ``_net_`` twin to the same value before discounts."""
    values[column] = value
    values[net_column] = value


def _allocated_row_dict(row: AllocatedUsageRow, meta: _ProductMeta) -> dict[str, Any]:
    """Turn one post-allocation row into a CUR 2.0 row dict."""
    volume_type, memory_size, billing_mode, lb_type = meta
    values: dict[str, Any] = {
        "resource_id": row.resource_id,
        "account_id": row.account_id,
        "region": row.region,
        "product_code": row.product_code,
        "usage_type": row.usage_type,
        "operation": row.operation,
        "quantity": float(row.quantity),
        "rate": float(row.unblended_rate),
        "pricing_unit": row.pricing_unit,
        "hourly_cost": float(row.unblended_cost),
        "instance_type": row.instance_type,
        "volume_type": volume_type,
        "memory_size": memory_size,
        "billing_mode": billing_mode,
        "lb_type": lb_type,
        "interval_idx": row.interval_idx,
        "line_item_type": row.line_item_type,
        "pricing_term": row.pricing_term,
        "public_on_demand_cost": float(row.public_on_demand_cost),
        "public_on_demand_rate": float(row.public_on_demand_rate),
        "service": row.service,
        "is_spot": row.is_spot,
        "usage_start": row.usage_start,
        "usage_end": row.usage_end,
        "availability_zone": row.availability_zone,
    }
    pricing = {
        "pricing_lease_contract_length": row.lease_contract_length,
        "pricing_offering_class": row.offering_class,
        "pricing_purchase_option": row.purchase_option,
    }
    if row.line_item_type == "DiscountedUsage":
        values["line_item_line_item_description"] = (
            f"Reserved Instance usage for {row.instance_type or row.usage_type}"
        )
        values["line_item_normalization_factor"] = _optional_float(row.normalization_factor)
        values["line_item_normalized_usage_amount"] = _optional_float(row.normalized_usage_amount)
        values.update(pricing)
        values.update(
            reservation_reservation_a_r_n=row.commitment_arn,
            reservation_subscription_id=row.subscription_id,
            reservation_start_time=_format_commitment_timestamp(row.commitment_start_time),
            reservation_end_time=_format_commitment_timestamp(row.commitment_end_time),
            # A reservation's own Availability Zone (null for regional RIs),
            # not the covered usage's zone.
            reservation_availability_zone=row.commitment_availability_zone,
        )
        _with_nets(
            values,
            "reservation_effective_cost",
            float(row.effective_cost),
            "reservation_net_effective_cost",
        )
        _with_nets(
            values,
            "reservation_amortized_upfront_cost_for_usage",
            _optional_float(row.ri_amortized_upfront_cost_for_usage),
            "reservation_net_amortized_upfront_cost_for_usage",
        )
        _with_nets(
            values,
            "reservation_recurring_fee_for_usage",
            _optional_float(row.ri_recurring_fee_for_usage),
            "reservation_net_recurring_fee_for_usage",
        )
    elif row.line_item_type in ("SavingsPlanCoveredUsage", "SavingsPlanNegation"):
        values["line_item_line_item_description"] = (
            f"Savings Plan {row.offering_type or row.usage_type} usage"
        )
        values.update(pricing)
        values.update(
            savings_plan_savings_plan_a_r_n=row.commitment_arn,
            savings_plan_offering_type=row.offering_type,
            savings_plan_payment_option=row.purchase_option,
            savings_plan_purchase_term=row.lease_contract_length,
            savings_plan_start_time=_format_commitment_timestamp(row.commitment_start_time),
            savings_plan_end_time=_format_commitment_timestamp(row.commitment_end_time),
            savings_plan_region=row.commitment_region or None,
            savings_plan_instance_type_family=row.commitment_instance_family or None,
            savings_plan_savings_plan_rate=_optional_float(row.sp_rate),
        )
        _with_nets(
            values,
            "savings_plan_savings_plan_effective_cost",
            _optional_float(row.sp_effective_cost),
            "savings_plan_net_savings_plan_effective_cost",
        )
    return values


def _fee_row_dict(fee: CommitmentFeeRow, interval_idx: int) -> dict[str, Any]:
    """Turn one non-resource commitment fee row into a CUR 2.0 row dict."""
    is_ri_fee = fee.line_item_type in ("Fee", "RIFee")
    if is_ri_fee:
        usage_type = f"HeavyUsage:{fee.instance_type}"
        pricing_unit = "Hrs" if fee.line_item_type == "RIFee" else "Quantity"
    else:
        usage_type = f"{fee.offering_type}:{fee.lease_contract_length}"
        pricing_unit = "Hrs" if fee.line_item_type == "SavingsPlanRecurringFee" else "Quantity"
    values: dict[str, Any] = {
        # Fee rows belong to no resource. ``""`` keeps the Polars sort total;
        # the renderer turns it back into a null resource ID.
        "resource_id": "",
        "account_id": fee.account_id,
        "region": fee.region,
        "product_code": fee.product_code,
        "usage_type": usage_type,
        "operation": "",
        "quantity": _fee_quantity(fee),
        "rate": 0.0,
        "pricing_unit": pricing_unit,
        "hourly_cost": float(fee.unblended_cost),
        "instance_type": fee.instance_type,
        "volume_type": "",
        "memory_size": "",
        "billing_mode": "",
        "lb_type": "",
        "interval_idx": interval_idx,
        "line_item_type": fee.line_item_type,
        "pricing_term": fee.pricing_term,
        "public_on_demand_cost": 0.0,
        "public_on_demand_rate": 0.0,
        "service": fee.service,
        "is_spot": False,
        "usage_start": fee.usage_start,
        "usage_end": fee.usage_end,
        "availability_zone": fee.availability_zone,
        "pricing_lease_contract_length": fee.lease_contract_length,
        "pricing_offering_class": fee.offering_class,
        "pricing_purchase_option": fee.purchase_option,
    }
    if is_ri_fee:
        values["line_item_line_item_description"] = (
            f"{'Recurring' if fee.line_item_type == 'RIFee' else 'Upfront'} fee "
            f"for Reserved Instance {fee.instance_type}"
        )
        values["reservation_reservation_a_r_n"] = fee.commitment_arn
        values["reservation_subscription_id"] = fee.subscription_id
        values["reservation_start_time"] = _format_commitment_timestamp(fee.commitment_start_time)
        values["reservation_end_time"] = _format_commitment_timestamp(fee.commitment_end_time)
        values["reservation_availability_zone"] = fee.availability_zone
        values["reservation_number_of_reservations"] = _optional_str(fee.ri_number_of_reservations)
        _with_nets(
            values,
            "reservation_upfront_value",
            _optional_float(fee.ri_upfront_value),
            "reservation_net_upfront_value",
        )
        if fee.line_item_type == "RIFee":
            _with_nets(
                values,
                "reservation_amortized_upfront_fee_for_billing_period",
                _optional_float(fee.ri_amortized_upfront_fee_for_billing_period),
                "reservation_net_amortized_upfront_fee_for_billing_period",
            )
            values["reservation_units_per_reservation"] = _optional_str(
                fee.ri_units_per_reservation
            )
            values["reservation_normalized_units_per_reservation"] = _optional_str(
                fee.ri_normalized_units_per_reservation
            )
            values["reservation_total_reserved_units"] = _optional_str(fee.ri_total_reserved_units)
            values["reservation_total_reserved_normalized_units"] = _optional_str(
                fee.ri_total_reserved_normalized_units
            )
            values["reservation_unused_quantity"] = _optional_float(fee.ri_unused_quantity)
            values["reservation_unused_normalized_unit_quantity"] = _optional_float(
                fee.ri_unused_normalized_unit_quantity
            )
            _with_nets(
                values,
                "reservation_unused_recurring_fee",
                _optional_float(fee.ri_unused_recurring_fee),
                "reservation_net_unused_recurring_fee",
            )
            _with_nets(
                values,
                "reservation_unused_amortized_upfront_fee_for_billing_period",
                _optional_float(fee.ri_unused_amortized_upfront_fee_for_billing_period),
                "reservation_net_unused_amortized_upfront_fee_for_billing_period",
            )
    else:
        values["line_item_line_item_description"] = (
            f"Savings Plan {fee.offering_type or ''} "
            f"{'recurring' if fee.line_item_type == 'SavingsPlanRecurringFee' else 'upfront'} fee"
        )
        values["savings_plan_savings_plan_a_r_n"] = fee.commitment_arn
        values["savings_plan_offering_type"] = fee.offering_type
        values["savings_plan_payment_option"] = fee.purchase_option
        values["savings_plan_purchase_term"] = fee.lease_contract_length
        values["savings_plan_start_time"] = _format_commitment_timestamp(fee.commitment_start_time)
        values["savings_plan_end_time"] = _format_commitment_timestamp(fee.commitment_end_time)
        values["savings_plan_region"] = fee.commitment_region or None
        values["savings_plan_instance_type_family"] = fee.commitment_instance_family or None
        values["savings_plan_total_commitment_to_date"] = _optional_float(
            fee.sp_total_commitment_to_date
        )
        values["savings_plan_used_commitment"] = _optional_float(fee.sp_used_commitment)
        _with_nets(
            values,
            "savings_plan_amortized_upfront_commitment_for_billing_period",
            _optional_float(fee.sp_amortized_upfront_commitment_for_billing_period),
            "savings_plan_net_amortized_upfront_commitment_for_billing_period",
        )
        _with_nets(
            values,
            "savings_plan_recurring_commitment_for_billing_period",
            _optional_float(fee.sp_recurring_commitment_for_billing_period),
            "savings_plan_net_recurring_commitment_for_billing_period",
        )
    return values


def _fee_quantity(fee: CommitmentFeeRow) -> float:
    """Return the CUR ``line_item_usage_amount`` for one fee row."""
    if fee.line_item_type == "Fee":
        return float(fee.ri_number_of_reservations or 1)
    if fee.line_item_type == "RIFee":
        return float(fee.ri_total_reserved_units or 0)
    if fee.line_item_type == "SavingsPlanRecurringFee":
        return float(fee.sp_total_commitment_to_date or 0)
    return 1.0


def _commitment_row_frame(
    allocated_rows: Sequence[AllocatedUsageRow],
    fee_rows: Sequence[CommitmentFeeRow],
    *,
    product_meta_by_interval: Mapping[int, _ProductMeta],
    fee_tag_index: Mapping[str, int],
) -> pl.DataFrame:
    """Tabulate one window of commitment allocation as CUR 2.0 row columns.

    Args:
        allocated_rows: The window's post-allocation usage, covered and negation
            rows, in allocation order.
        fee_rows: The window's ``Fee`` / ``RIFee`` / Savings Plan fee rows.
        product_meta_by_interval: Per-interval product attributes that the
            allocator's row type does not carry.
        fee_tag_index: Synthetic ``interval_idx`` per tagged commitment, so fee
            rows render their commitment's tags.

    Returns:
        A frame with every base row column plus every commitment column, sorted
        by :data:`_COMMITMENT_SORT_KEY`.
    """
    rows = [
        _allocated_row_dict(row, product_meta_by_interval.get(row.interval_idx, _NO_PRODUCT_META))
        for row in allocated_rows
    ]
    rows.extend(_fee_row_dict(fee, fee_tag_index.get(fee.commitment_id, -1)) for fee in fee_rows)
    if not rows:
        return pl.DataFrame(schema=_commitment_row_schema())
    frame = pl.DataFrame(rows, schema=_commitment_row_schema(), strict=False)
    return frame.sort(_COMMITMENT_SORT_KEY, nulls_last=False, maintain_order=True)


#: Commitment line-item types the aggregated path rolls up to one row per UTC
#: day. They are exactly the row shapes the allocator emits per hour, whose
#: additive columns are the hour's totals: summing them over a day preserves
#: every cost and quantity total, and their identity columns (resource, rate,
#: commitment ARN, ...) are constant within an hour of one group.
_DAILY_COMMITMENT_ROLLUP_TYPES = frozenset(
    {
        "Usage",
        "DiscountedUsage",
        "SavingsPlanCoveredUsage",
        "SavingsPlanNegation",
        "SavingsPlanRecurringFee",
    }
)

#: Commitment row types that pass through a day-aligned window untouched.
#: ``Fee`` / ``SavingsPlanUpfrontFee`` are one-off purchase events stamped at
#: the hour they happened, so merging them into a day would move or drop the
#: event. ``RIFee`` is emitted only at period finalize and so never reaches a
#: window frame, but it belongs here defensively: it is a monthly total, not a
#: per-hour row, and must not be summed again.
_DAILY_COMMITMENT_PASSTHROUGH_TYPES = frozenset({"Fee", "SavingsPlanUpfrontFee", "RIFee"})

#: Additive frame columns a day rollup sums. Everything else -- identity,
#: pricing metadata and commitment attribution -- is a group key, so a rate,
#: tag or commitment change mid-day stays its own row. Nullable columns are
#: null on a daily row when every hourly value in its group is null, at both
#: granularities; Polars ``sum`` returns ``0.0`` for an all-null group, so the
#: rollup passes ``preserve_nulls=True`` (see :func:`curgen.exact_sum.exact_sum`).
_DAILY_COMMITMENT_SUMMED_COLUMNS = [
    "quantity",
    "hourly_cost",
    "public_on_demand_cost",
    "line_item_normalized_usage_amount",
    "reservation_effective_cost",
    "reservation_net_effective_cost",
    "reservation_amortized_upfront_cost_for_usage",
    "reservation_net_amortized_upfront_cost_for_usage",
    "reservation_recurring_fee_for_usage",
    "reservation_net_recurring_fee_for_usage",
    "savings_plan_savings_plan_effective_cost",
    "savings_plan_net_savings_plan_effective_cost",
    "savings_plan_total_commitment_to_date",
    "savings_plan_used_commitment",
    "savings_plan_amortized_upfront_commitment_for_billing_period",
    "savings_plan_net_amortized_upfront_commitment_for_billing_period",
    "savings_plan_recurring_commitment_for_billing_period",
    "savings_plan_net_recurring_commitment_for_billing_period",
]


def _daily_commitment_sort_key(columns: Sequence[str]) -> list[str]:
    """Total, hash-seed-independent ordering for a rolled-up commitment block.

    :data:`_COMMITMENT_SORT_KEY` is not total for rolled-up rows: two groups can
    share every column in it and differ only in, say, ``rate`` or ``tag_set``.
    Sorting on every non-additive column makes the order total, so
    ``identity_line_item_id`` assignment does not depend on Polars' grouping
    order or on ``PYTHONHASHSEED``. ``operation``/``rate``/
    ``public_on_demand_rate`` are named explicitly because they change within a
    day and are the usual tie.

    Args:
        columns: The frame's columns, in schema order.

    Returns:
        The sort key: the commitment key, then every remaining non-additive
        column (excluding the additive ones and the timestamps, whose order is
        already carried by ``usage_start``).
    """
    key = list(_COMMITMENT_SORT_KEY)
    for name in ("operation", "rate", "public_on_demand_rate", "interval_idx"):
        if name not in key:
            key.append(name)
    for name in columns:
        if name in _DAILY_COMMITMENT_SUMMED_COLUMNS or name in ("usage_start", "usage_end"):
            continue
        if name not in key:
            key.append(name)
    return key


def _daily_commitment_rows(
    frame: pl.DataFrame,
    tag_set_of: Mapping[int, int],
) -> pl.DataFrame:
    """Roll one day-aligned window of commitment rows up to one row per UTC day.

    Usage and Savings Plan rows are grouped by every non-additive column plus
    ``day`` and ``tag_set``, their additive columns summed, and their timestamps
    spanned (``usage_start = min``, ``usage_end = max``) -- the same regrouping
    :func:`_daily_rows` applies, but over already-allocated rows so RI/SP
    coverage and tallies are exactly what the hourly path produced. Fee rows
    pass through, since a purchase is a point event rather than a daily total.
    A summed column is null when every hourly value in its group is null.

    ``tag_set`` and ``day`` exist only to group; the returned frame carries
    exactly ``frame.columns`` so it concatenates with hourly blocks.

    Args:
        frame: One window of post-allocation rows, from
            :func:`_commitment_row_frame`.
        tag_set_of: ``interval_idx`` -> tag-set id (see
            :class:`_CommitmentRenderContext`); unknown indices map to -1.

    Returns:
        The window's rows, fee rows first-class and usage rows rolled up, in
        the frame's schema, sorted by :func:`_daily_commitment_sort_key`.
    """
    sort_key = _daily_commitment_sort_key(frame.columns)
    if frame.height == 0:
        return frame
    is_rollable = pl.col("line_item_type").is_in(_DAILY_COMMITMENT_ROLLUP_TYPES)
    rollable = frame.filter(is_rollable)
    passthrough = frame.filter(
        ~is_rollable | pl.col("line_item_type").is_in(_DAILY_COMMITMENT_PASSTHROUGH_TYPES)
    )
    if rollable.height == 0:
        return frame.sort(sort_key, nulls_last=False, maintain_order=True)
    tag_map = dict(tag_set_of)
    tagged = rollable.with_columns(
        day=pl.col("usage_start").dt.truncate("1d"),
        tag_set=(
            pl.col("interval_idx").replace_strict(tag_map, default=-1, return_dtype=pl.Int64)
            if tag_map
            else pl.lit(-1, dtype=pl.Int64)
        ),
    )
    group_key = [
        name
        for name in tagged.columns
        if name not in _DAILY_COMMITMENT_SUMMED_COLUMNS
        and name not in ("usage_start", "usage_end", "interval_idx")
    ]
    rolled = tagged.group_by(group_key).agg(
        # Fixed-point sums: identical rows add to the same total in any
        # reduction order, and an all-null group stays null rather than 0.0
        # (see :mod:`curgen.exact_sum`).
        *(
            exact_sum(pl.col(name), preserve_nulls=True)
            for name in _DAILY_COMMITMENT_SUMMED_COLUMNS
        ),
        interval_idx=pl.col("interval_idx").min(),
        usage_start=pl.col("usage_start").min(),
        usage_end=pl.col("usage_end").max(),
    )
    combined = pl.concat([passthrough, rolled.select(frame.columns)])
    return combined.sort(sort_key, nulls_last=False, maintain_order=True)


def _marketplace_usage_items(
    subscription: MarketplaceSubscription,
    interval_idx: int,
    discount: DiscountPolicy | None = None,
) -> list[_IntervalUsage]:
    """Express one Marketplace subscription as interval usage records.

    An hourly subscription is one interval billing ``fee`` every hour it is
    active, so it expands, rolls up and sorts exactly like resource usage. A
    monthly subscription is one single-hour ``Fee`` interval per charge. The
    synthetic ``interval_idx`` carries the subscription's tags.

    Args:
        subscription: The resolved subscription.
        interval_idx: Its synthetic interval index, past every real interval.
        discount: The scenario's resolved discount, if any. A Marketplace charge
            is not an AWS service, so only ``include_marketplace`` can discount
            it (``rate_for`` returns ``0.0`` otherwise).

    Returns:
        The subscription's usage records.
    """
    fee = float(subscription.fee)
    discount_rate = (
        0.0 if discount is None else discount.rate_for(MARKETPLACE_SERVICE, marketplace=True)
    )
    windows = (
        [(subscription.start_time, subscription.end_time)]
        if subscription.line_item_type == "Usage"
        else [(charge.start, charge.end) for charge in subscription.charges()]
    )
    return [
        _IntervalUsage(
            resource_id="",
            account_id=subscription.account_id,
            region=subscription.region,
            start_time=start,
            end_time=end,
            product_code=subscription.product_code,
            usage_type=subscription.usage_type,
            operation=subscription.operation,
            quantity=1.0,
            rate=fee,
            pricing_unit=subscription.pricing_unit,
            hourly_cost=fee,
            instance_type="",
            volume_type="",
            memory_size="",
            billing_mode="",
            lb_type="",
            interval_idx=interval_idx,
            line_item_type=subscription.line_item_type,
            public_on_demand_cost=fee,
            public_on_demand_rate=fee,
            discount_rate=discount_rate,
            service=MARKETPLACE_SERVICE,
        )
        for start, end in windows
        if start < end
    ]


def _with_transfer_endpoints(
    frame: pl.DataFrame, endpoints: Mapping[int, tuple[str | None, ...]]
) -> pl.DataFrame:
    """Give allocated data transfer rows back their ``product_from/to_*`` values.

    Args:
        frame: Commitment rows with an ``interval_idx`` column.
        endpoints: ``interval_idx`` -> values of :data:`_TRANSFER_COLUMNS`.

    Returns:
        The frame with the six columns added, null on every other row, or the
        frame itself when the run has no data transfer.
    """
    if not endpoints:
        return frame
    return frame.with_columns(
        pl.col("interval_idx")
        .replace_strict(
            {index: values[position] for index, values in endpoints.items()},
            default=None,
            return_dtype=pl.String,
        )
        .alias(name)
        for position, name in enumerate(_TRANSFER_COLUMNS)
    )


def _as_commitment_rows(frame: pl.DataFrame) -> pl.DataFrame:
    """Give rows that bypass commitment allocation the commitment block's schema.

    Marketplace rows are never offered to the allocator; this pads them with
    the allocation-only and commitment columns (all null or neutral) so they
    concatenate with the allocated rows of the same window.
    """
    schema = _commitment_row_schema()
    frame = frame.with_columns(
        service=pl.lit(MARKETPLACE_SERVICE),
        is_spot=pl.lit(False),
        availability_zone=pl.lit(None, dtype=pl.String),
    )
    return frame.select(
        (pl.col(name) if name in frame.columns else pl.lit(None)).cast(dtype).alias(name)
        for name, dtype in schema.items()
    )


def _hourly_usage_rows(
    frame: pl.DataFrame,
    *,
    service_by_interval: Mapping[int, str],
    is_spot_by_interval: Mapping[int, bool],
    operating_system_by_interval: Mapping[int, str],
    tenancy_by_interval: Mapping[int, str],
    engine_by_interval: Mapping[int, str],
    multi_az_by_interval: Mapping[int, bool],
) -> list[HourlyUsageRow]:
    """Convert an expanded hourly window into commitment-allocation input rows."""
    rows: list[HourlyUsageRow] = []
    for record in frame.iter_rows(named=True):
        product_code = record["product_code"]
        region = record["region"]
        availability_zone = (
            resolve_availability_zone(
                record["resource_id"], region, record.get("availability_zone_pin")
            )
            if product_code in _ZONAL_PRODUCT_CODES and region
            else None
        )
        interval_idx = record["interval_idx"]
        service = service_by_interval.get(interval_idx, "")
        rows.append(
            HourlyUsageRow(
                usage_start=record["usage_start"],
                usage_end=record["usage_end"],
                resource_id=record["resource_id"],
                account_id=record["account_id"],
                region=region,
                availability_zone=availability_zone,
                service=service,
                product_code=product_code,
                usage_type=record["usage_type"],
                operation=record["operation"],
                quantity=Decimal(str(record["quantity"])),
                od_rate=Decimal(str(record["rate"])),
                pricing_unit=record["pricing_unit"],
                instance_type=instance_type_from_usage_type(
                    service, record["usage_type"], record["instance_type"]
                ),
                operating_system=operating_system_by_interval.get(interval_idx, "Linux"),
                tenancy=tenancy_by_interval.get(interval_idx, "Shared"),
                engine=engine_by_interval.get(interval_idx, ""),
                multi_az=multi_az_by_interval.get(interval_idx, False),
                is_spot=is_spot_by_interval.get(interval_idx, False),
                interval_idx=interval_idx,
                public_on_demand_rate=Decimal(str(record["public_on_demand_rate"])),
            )
        )
    return rows


def _commitment_fee_service(commitment: Commitment) -> str:
    """Return the ``service`` a commitment's fee line items carry.

    A Savings Plan's fee bills under :data:`SAVINGS_PLAN_FEE_SERVICE` (the plan
    is not an AWS service charge), a Reserved Instance's fee under the service
    it reserves. A covered hour's amortized ``*_net_*`` columns are the
    commitment's fee amortized into the usage it paid for, so they must be
    discounted at this service's rate, never at the covered usage's own service
    rate.

    Args:
        commitment: A Reserved Instance or Savings Plan from the ledger.

    Returns:
        The service code its ``Fee`` / ``RIFee`` / ``SavingsPlanRecurringFee`` /
        ``SavingsPlanUpfrontFee`` rows bill under.
    """
    if isinstance(commitment, SavingsPlanCommitment):
        return SAVINGS_PLAN_FEE_SERVICE
    return commitment.service


@dataclass(frozen=True)
class _CommitmentRenderContext:
    """Per-run state the commitment rendering path needs for every window."""

    pricing_provider: CommitmentPricingProvider
    ri_od_rates: dict[str, Decimal]
    product_meta_by_interval: dict[int, _ProductMeta]
    service_by_interval: dict[int, str]
    is_spot_by_interval: dict[int, bool]
    #: ``interval_idx`` -> EC2 operating system / tenancy, so the allocator can
    #: enforce platform matching. Non-EC2 intervals map to the neutral defaults.
    operating_system_by_interval: dict[int, str]
    tenancy_by_interval: dict[int, str]
    #: ``interval_idx`` -> RDS/ElastiCache engine and RDS Multi-AZ flag, so the
    #: allocator can match those reservations. Other services get ``("", False)``.
    engine_by_interval: dict[int, str]
    multi_az_by_interval: dict[int, bool]
    fee_tag_index: dict[str, int]
    #: ``interval_idx`` -> tag-set id, the same mapping the fast path uses to
    #: key ``tag_set``. The day rollup groups on it so a mid-day tag change
    #: stays two rows; ``interval_idx`` values with no entry (fee rows) get -1.
    tag_set_of: dict[int, int]
    #: Commitment ARN -> the fraction its fee line items are discounted at. A
    #: covered hour's amortized ``reservation_net_*`` / ``savings_plan_net_*``
    #: columns are that fee amortized into the usage it paid for, so they take
    #: the fee's rate, not the covered usage's own service rate. Empty when the
    #: scenario declares no discount.
    discount_rate_by_arn: dict[str, float]
    #: ``interval_idx`` -> the row's :data:`_TRANSFER_COLUMNS`, for the data
    #: transfer intervals only. The allocator's records do not carry them.
    transfer_endpoints: dict[int, tuple[str | None, ...]]
    #: Marketplace product codes. Their rows skip allocation: AWS never applies
    #: Reserved Instances or Savings Plans to Marketplace charges.
    marketplace_codes: tuple[str, ...] = ()


#: The eleven ``split_line_item_*`` CUR 2.0 columns, in pinned-file order. All
#: but the parent resource ID are doubles.
_SPLIT_COST_COLUMNS: tuple[str, ...] = (
    "split_line_item_parent_resource_id",
    "split_line_item_reserved_usage",
    "split_line_item_actual_usage",
    "split_line_item_split_usage",
    "split_line_item_split_usage_ratio",
    "split_line_item_split_cost",
    "split_line_item_unused_cost",
    "split_line_item_net_split_cost",
    "split_line_item_net_unused_cost",
    "split_line_item_public_on_demand_split_cost",
    "split_line_item_public_on_demand_unused_cost",
)

#: The one ``split_line_item_*`` column that is a string.
_SPLIT_STRING_COLUMNS: tuple[str, ...] = ("split_line_item_parent_resource_id",)

#: Renderer-only columns a split cost row carries: the parent host's
#: Availability Zone (AmazonEKS/AmazonECS are regional, and the pod ARN's own
#: bytes would derive a different zone) and the row's merged tag list.
_SPLIT_EXTRA_COLUMNS: tuple[str, ...] = ("_split_availability_zone", "_split_tags")

#: A split cost row's merged tag list travels as one encoded string: a host's
#: tags are constant across the hundreds of hours a pod runs, so encoding once
#: per workload and decoding once per distinct list at render time keeps the
#: per-row cost to a lookup instead of building a tag map per row.
_SPLIT_TAG_DTYPE = pl.String

#: Separators for the encoded tag list. They never occur in a tag key or value.
_SPLIT_TAG_ENTRY_SEPARATOR = "\x1e"
_SPLIT_TAG_PAIR_SEPARATOR = "\x1f"

#: ``pricing_unit`` for a split cost row: ``line_item_usage_amount`` is vCPU or
#: GB hours.
_SPLIT_PRICING_UNIT = "Hrs"

#: CURGen platform label per container host kind, used in the product code and
#: the line item description.
_SPLIT_PLATFORM: dict[str, str] = {"eks": "EKS", "ecs": "ECS"}

#: Schema of one synthetic split cost row. It is a superset of the usage-row
#: columns the renderer reads, so a block of split rows can be merged with a
#: block of usage rows before rendering.
_SPLIT_ROW_DTYPE: dict[str, Any] = {
    "resource_id": pl.String,
    "account_id": pl.String,
    "region": pl.String,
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
    "line_item_type": pl.String,
    "pricing_term": pl.String,
    "public_on_demand_cost": pl.Float64,
    "public_on_demand_rate": pl.Float64,
    "usage_start": pl.Datetime("us", "UTC"),
    "usage_end": pl.Datetime("us", "UTC"),
    "line_item_line_item_description": pl.String,
    "_split_availability_zone": pl.String,
    "_split_tags": _SPLIT_TAG_DTYPE,
    **{name: pl.Float64 for name in _SPLIT_COST_COLUMNS if name not in _SPLIT_STRING_COLUMNS},
    **dict.fromkeys(_SPLIT_STRING_COLUMNS, pl.String),
}

#: The columns :meth:`CUR2Observer._merge_split_rows` guarantees on every block
#: of a split-cost run, so blocks stay concatenable (and the file's schema
#: uniform) even in a window that produced no split rows.
_SPLIT_MERGE_DTYPE: dict[str, Any] = {
    name: dtype
    for name, dtype in _SPLIT_ROW_DTYPE.items()
    if name in (*_SPLIT_COST_COLUMNS, *_SPLIT_EXTRA_COLUMNS, "line_item_line_item_description")
}


#: Columns a host hour's effective (amortized) cost comes from, per line item
#: type. AWS's split cost allocation data divides amortized cost, so a Reserved
#: Instance's or Savings Plan's coverage has to be carried through rather than
#: the public on-demand figure the interval was priced at.
_EFFECTIVE_COST_COLUMN_BY_TYPE: dict[str, str] = {
    "DiscountedUsage": "reservation_effective_cost",
    "SavingsPlanCoveredUsage": "savings_plan_savings_plan_effective_cost",
    # A negation row exists to cancel its covered row's on-demand charge; its
    # Savings Plan effective cost is zero, so it contributes nothing.
    "SavingsPlanNegation": "savings_plan_savings_plan_effective_cost",
}

#: The ``net_`` twin of each column above. A scenario ``discount`` scales both
#: this and the split figure by ``1 - rate`` (see :func:`_host_hour_costs`), so
#: the split's ``net_`` pair stays what the host's own net columns bill.
_NET_COST_COLUMN_BY_TYPE: dict[str, str] = {
    "DiscountedUsage": "reservation_net_effective_cost",
    "SavingsPlanCoveredUsage": "savings_plan_net_savings_plan_effective_cost",
    "SavingsPlanNegation": "savings_plan_net_savings_plan_effective_cost",
}

#: Line item types that never enter a host hour's cost basis, whatever resource
#: ID they carry. The adjustment types (``Credit``, ``Refund``, ``Tax``) bill an
#: account-and-product amount rather than a resource's usage -- a refund may name
#: the resource it reverses, which makes it look like a host row -- and a
#: discount line item mirrors the identity of the charge it discounts, resource
#: included, while billing the rate it removes. Counting either would move a
#: host's split off the amortized cost its own rows bill.
_NON_BASIS_LINE_ITEM_TYPES: tuple[str, ...] = ADJUSTMENT_LINE_ITEM_TYPES


@dataclass(frozen=True)
class _HostCost:
    """One host hour's rendered cost, after commitment allocation.

    Attributes:
        effective: Amortized (effective) cost of the hour: the unblended cost of
            plain ``Usage`` rows and the effective cost of committed ones.
        net: The same on the net basis -- net of any declared discount, as the
            host's own ``*_net_*`` columns are -- falling back to ``effective``
            where the row carries no net figure.
        public_on_demand: What the hour would have cost at public on-demand
            rates.
        operation: The parent row's operation, copied onto every split row.
    """

    effective: float
    net: float
    public_on_demand: float
    operation: str


@dataclass(frozen=True)
class _EksNodeGroupSpan:
    """An EKS node group's capacity over one closed billing interval.

    The tag list and Availability Zone are resolved once here, per interval,
    rather than once per billed hour: they can only change when the interval
    does, and a node group can span hundreds of hours.
    """

    start: datetime
    end: datetime
    account_id: str
    region: str
    cluster_name: str
    vcpu: float
    memory_gib: float
    node_count: int
    tags: tuple[tuple[str, str], ...]
    availability_zone: str | None


@dataclass(frozen=True)
class _EcsHostSpan:
    """One EC2 instance's capacity, as an ECS cluster host, over one interval."""

    start: datetime
    end: datetime
    account_id: str
    region: str
    cluster_name: str
    vcpu: float
    memory_gib: float
    tags: tuple[tuple[str, str], ...]
    availability_zone: str | None


@dataclass(frozen=True)
class _EcsServiceSpan:
    """An EC2-launch ECS service's task shape over one closed interval."""

    start: datetime
    end: datetime
    cluster_name: str
    service_name: str
    resource_id: str
    running_count: int
    cpu: str
    memory: str


#: Any host span: the two span types share the ``start``/``end`` pair.
_Span = _EksNodeGroupSpan | _EcsHostSpan


@dataclass(frozen=True)
class _SplitContext:
    """Everything the split cost pass needs, resolved once per run.

    Host *costs* are deliberately absent: they are read from each rendered
    window's own rows, so a Reserved Instance or Savings Plan that covered a
    host hour is reflected in the split and no run-wide (host, hour) mapping has
    to be materialised.

    Attributes:
        sim_start: Start of the simulation window, the origin of ``hour_index``.
        eks_hosts: Node group ARN -> its capacity spans, in interval order.
        ecs_hosts: ``(account, region, cluster)`` -> instance ID -> capacity
            spans. Only instances whose customer tag ``ecs-cluster`` names a
            cluster that runs an EC2-launch service.
        ecs_cluster_of: Instance ID -> the cluster key it is a host of, so a
            rendered EC2 row can be recognised as an ECS host without scanning
            every cluster.
        ecs_services: ``(account, region, cluster)`` -> EC2-launch service spans.
    """

    sim_start: datetime
    eks_hosts: dict[str, tuple[_EksNodeGroupSpan, ...]]
    ecs_hosts: dict[tuple[str, str, str], dict[str, tuple[_EcsHostSpan, ...]]]
    ecs_cluster_of: dict[str, tuple[str, str, str]]
    ecs_services: dict[tuple[str, str, str], tuple[_EcsServiceSpan, ...]]

    @property
    def has_hosts(self) -> bool:
        """Whether the run has any container host to split at all."""
        return bool(self.eks_hosts or self.ecs_hosts)


def _column_or_null(frame: pl.DataFrame, name: str) -> pl.Expr:
    """Return ``name`` as a float expression, or a typed null when the frame lacks it.

    A commitment-free block carries none of the ``reservation_*`` /
    ``savings_plan_*`` columns, so the cost expression has to tolerate their
    absence rather than special-casing the caller.
    """
    if name in frame.columns:
        return pl.col(name).cast(pl.Float64)
    return pl.lit(None, dtype=pl.Float64)


def _cost_basis_expression(
    frame: pl.DataFrame, column_by_type: Mapping[str, str], default: str
) -> pl.Expr:
    """Build the per-row cost expression for one basis.

    A row's cost comes from the column its ``line_item_type`` implies -- a
    ``DiscountedUsage`` row bills nothing unblended and carries its amortized
    cost in ``reservation_effective_cost`` -- and from ``default`` otherwise,
    falling back to ``default`` again when the type-specific column is null.

    Args:
        frame: The rows being priced.
        column_by_type: Column name per line item type.
        default: Column to read for every other line item type.

    Returns:
        A float expression with one value per row.
    """
    fallback = _column_or_null(frame, default)
    expression = fallback
    for line_item_type, column in column_by_type.items():
        expression = (
            pl.when(pl.col("line_item_type") == line_item_type)
            .then(_column_or_null(frame, column))
            .otherwise(expression)
        )
    return expression.fill_null(fallback)


def _host_hour_costs(
    frame: pl.DataFrame,
    host_ids: Collection[str],
    discount: DiscountPolicy | None = None,
) -> dict[tuple[str, datetime], _HostCost]:
    """Sum one rendered window's rows into its host hours.

    Every line item of a host hour contributes its cost on three bases --
    amortized (effective), net and public on-demand -- so a host hour split by
    scale-up, by a second instance type or by commitment coverage still reads as
    one number, and the split rows reconcile to what the host's own rows bill.
    Only the frame's host rows are considered: the work is proportional to the
    window's host hours, not to the run.

    The net basis is net of a declared ``discount``, exactly as the rendered
    ``*_net_*`` columns are: a charge's net amount is its gross twin times
    ``1 - rate``, so the split's ``net_`` pair reconciles to the host's net
    effective cost rather than to its gross one. A run without a discount takes
    no such scaling, so ``net`` still equals ``effective`` there.

    Args:
        frame: One window's rendered rows, one hour per row.
        host_ids: Resource IDs of every container host in the run.
        discount: The scenario's resolved discount, or ``None``. Only its line
            item type and the row's own ``discount_rate`` matter here.

    Returns:
        ``(resource_id, hour)`` -> the hour's costs, empty when the window holds
        no host rows.
    """
    if frame.height == 0 or not host_ids:
        return {}
    excluded = (
        _NON_BASIS_LINE_ITEM_TYPES
        if discount is None
        else (
            *_NON_BASIS_LINE_ITEM_TYPES,
            discount.line_item_type,
        )
    )
    effective = _cost_basis_expression(frame, _EFFECTIVE_COST_COLUMN_BY_TYPE, "hourly_cost")
    net = _cost_basis_expression(
        frame, _NET_COST_COLUMN_BY_TYPE, "line_item_net_unblended_cost"
    ).fill_null(effective)
    if discount is not None:
        # Same arithmetic the renderer applies to every ``*_net_*`` column; a
        # null rate means "not discounted" (see ``_with_discounted_nets``).
        net = net * (1.0 - pl.col("discount_rate").cast(pl.Float64).fill_null(0.0))
    grouped = (
        frame.filter(
            pl.col("resource_id").is_in(sorted(host_ids))
            & ~pl.col("line_item_type").is_in(list(excluded))
        )
        .select(
            pl.col("resource_id"),
            pl.col("usage_start"),
            pl.col("operation"),
            effective=effective,
            net=net,
            public_on_demand=pl.col("public_on_demand_cost").cast(pl.Float64).fill_null(0.0),
        )
        .group_by(["resource_id", "usage_start"])
        .agg(
            # Fixed-point, so a host hour reconciles the same way twice
            # (see :mod:`curgen.exact_sum`).
            effective=exact_sum(pl.col("effective")),
            net=exact_sum(pl.col("net")),
            public_on_demand=exact_sum(pl.col("public_on_demand")),
            operation=pl.col("operation").first(),
        )
    )
    return {
        (resource_id, usage_start): _HostCost(
            effective=float(effective_cost),
            net=float(net_cost),
            public_on_demand=float(public_on_demand_cost),
            operation=str(operation or ""),
        )
        for resource_id, usage_start, effective_cost, net_cost, public_on_demand_cost, operation in (
            grouped.iter_rows()
        )
    }


def _hour_index(sim_start: datetime, hour: datetime) -> int:
    """Return ``hour``'s offset in whole hours from the simulation start."""
    return int((hour - sim_start) // timedelta(hours=1))


def _eks_cluster_from_nodegroup_arn(resource_id: str) -> str:
    """Return the cluster name embedded in a node group ARN.

    A node group ARN is
    ``arn:aws:eks:{region}:{account}:nodegroup/{cluster}/{group}/{uuid}``.
    """
    parts = resource_id.split("/")
    return parts[1] if len(parts) > 1 else ""


def _ecs_names_from_service_arn(resource_id: str) -> tuple[str, str]:
    """Return ``(cluster, service)`` names from an ECS service ARN."""
    parts = resource_id.split("/")
    if len(parts) >= 3:
        return parts[-2], parts[-1]
    return "", parts[-1] if parts else ""


def _node_group_capacity(instance_types: Sequence[str], desired_size: int) -> tuple[float, float]:
    """Total vCPU and memory of a node group, over pricing's node distribution.

    Capacity follows :func:`curgen.pricing.nodes_per_instance_type`, the split the
    bill uses, or the synthesized pods would not fit the nodes actually paid for.

    Args:
        instance_types: The node group's instance types.
        desired_size: The node group's desired node count.

    Returns:
        ``(vcpu, memory_gib)`` summed over all nodes.
    """
    vcpu = 0.0
    memory_gib = 0.0
    node_counts = nodes_per_instance_type(len(instance_types), desired_size)
    for instance_type, nodes in zip(instance_types, node_counts, strict=True):
        spec = instance_spec(instance_type)
        vcpu += spec.vcpu * nodes
        memory_gib += spec.memory_gib * nodes
    return vcpu, memory_gib


def _span_at(spans: Sequence[_Span], hour: datetime) -> _Span | None:
    """Return the span covering ``hour``, or ``None``."""
    for span in spans:
        if span.start <= hour < span.end:
            return span
    return None


def _split_row_records(
    rows: Sequence[SplitRow],
    *,
    host: Host,
    span: _Span,
    cost: _HostCost,
    hour: datetime,
    kind: str,
    interval_idx: int,
) -> list[dict[str, Any]]:
    """Turn one host hour's split rows into CUR 2.0 row dicts.

    Every cost and rate column is zero: the host's own row already bills the
    money, and a split row only reports how that money divides, so invoice
    totals are unchanged by the feature.

    Args:
        rows: The host hour's split rows, from :func:`curgen.split_cost.allocate`.
        host: The host, which supplies the parent ID, account and region.
        span: The host's interval span, whose tags and zone every row copies.
        cost: The host hour's rendered cost, whose operation every row copies.
        hour: The hour start the rows bill.
        kind: ``"eks"`` or ``"ecs"``.
        interval_idx: Index of the tag-less sentinel interval a split row points
            at, so the per-interval tag gather is null for it and the renderer
            falls back to the row's own tags.

    Returns:
        One CUR 2.0 row dict per split row.
    """
    platform = _SPLIT_PLATFORM[kind]
    product_code = f"Amazon{platform}"
    own_tags: tuple[tuple[str, str], ...] = span.tags
    records: list[dict[str, Any]] = []
    for row in rows:
        records.append(
            {
                "resource_id": row.resource_id,
                "account_id": host.account_id,
                "region": host.region,
                "product_code": product_code,
                "usage_type": regional(row.usage_type_suffix, host.region),
                "operation": cost.operation,
                "quantity": row.split_usage,
                "rate": 0.0,
                "pricing_unit": _SPLIT_PRICING_UNIT,
                "hourly_cost": 0.0,
                "instance_type": "",
                "volume_type": "",
                "memory_size": "",
                "billing_mode": "",
                "lb_type": "",
                # A split cost row belongs to no billing interval; its tags come
                # from ``_split_tags`` (see ``_split_tags_column``), and this
                # sentinel index makes the per-interval gather null for it.
                "interval_idx": interval_idx,
                "line_item_type": _DEFAULT_LINE_ITEM_TYPE,
                "pricing_term": _DEFAULT_PRICING_TERM,
                "public_on_demand_cost": 0.0,
                "public_on_demand_rate": 0.0,
                "usage_start": hour,
                "usage_end": hour + timedelta(hours=1),
                "line_item_line_item_description": (
                    f"$0.00 per {platform} split {row.dimension}-hour"
                ),
                "_split_availability_zone": span.availability_zone,
                "_split_tags": _split_tag_blob(own_tags, tuple(row.tags.items())),
                "split_line_item_parent_resource_id": row.parent_resource_id,
                "split_line_item_reserved_usage": row.reserved_usage,
                "split_line_item_actual_usage": row.actual_usage,
                "split_line_item_split_usage": row.split_usage,
                "split_line_item_split_usage_ratio": row.split_usage_ratio,
                "split_line_item_split_cost": row.split_cost,
                "split_line_item_unused_cost": row.unused_cost,
                "split_line_item_net_split_cost": row.net_split_cost,
                "split_line_item_net_unused_cost": row.net_unused_cost,
                "split_line_item_public_on_demand_split_cost": row.public_on_demand_split_cost,
                "split_line_item_public_on_demand_unused_cost": row.public_on_demand_unused_cost,
            }
        )
    return records


#: Split cost row columns a daily rollup sums, in schema order. The other
#: columns -- identity, product metadata, tags and ``interval_idx`` -- are group
#: keys; ``split_line_item_split_usage_ratio`` is recomputed from the day's
#: usage and the host's capacity.
_SPLIT_SUMMED_COLUMNS: tuple[str, ...] = (
    "quantity",
    "hourly_cost",
    "public_on_demand_cost",
    "split_line_item_reserved_usage",
    "split_line_item_actual_usage",
    "split_line_item_split_usage",
    "split_line_item_split_cost",
    "split_line_item_unused_cost",
    "split_line_item_net_split_cost",
    "split_line_item_net_unused_cost",
    "split_line_item_public_on_demand_split_cost",
    "split_line_item_public_on_demand_unused_cost",
)

#: Split cost row columns that a daily rollup groups by, in schema order.
_SPLIT_DAY_GROUP_COLUMNS: tuple[str, ...] = tuple(
    name
    for name in _SPLIT_ROW_DTYPE
    if name
    not in (
        *_SPLIT_SUMMED_COLUMNS,
        "split_line_item_split_usage_ratio",
        "usage_start",
        "usage_end",
    )
)


def _daily_split_rows(frame: pl.DataFrame) -> pl.DataFrame:
    """Roll one day-aligned window of split cost rows up to one row per UTC day.

    A split row's figures come from one host hour; rolling the window to a day
    sums its additive usage and cost columns with :func:`curgen.exact_sum` and
    spans the hours it covered. The ratio is recomputed for the day so it stays
    the share of the host's dimension capacity the workload used: each host
    hour's capacity denominator is recovered from its rows' usage and ratio sum
    (``usage / ratio``, the same ``max(capacity, total_usage)`` the allocator
    used), then summed over the day and the day's split usage divided by it.
    The host's own daily row is summed from the same hours, so
    ``Σ(split_cost + unused_cost)`` across a host day still equals the host
    day's own effective cost.

    Args:
        frame: One day-aligned window's split cost rows, from
            :meth:`CUR2Observer._split_rows_for_block`.

    Returns:
        One row per group and UTC day, in :data:`_SPLIT_ROW_DTYPE` order, sorted
        by ``usage_start`` and every group column so the order is total.
    """
    if frame.height == 0:
        return frame
    usage = pl.col("split_line_item_split_usage").fill_null(0.0)
    ratio = pl.col("split_line_item_split_usage_ratio").fill_null(0.0)
    with_day = frame.with_columns(day=pl.col("usage_start").dt.truncate("1d"))
    denominators = (
        with_day.group_by(
            ["split_line_item_parent_resource_id", "usage_type", "day", "usage_start"]
        )
        .agg(
            usage=exact_sum(usage),
            ratio=exact_sum(ratio),
        )
        .with_columns(
            denominator=pl.when(pl.col("ratio") > 0)
            .then(pl.col("usage") / pl.col("ratio"))
            .otherwise(0.0)
        )
        .group_by(["split_line_item_parent_resource_id", "usage_type", "day"])
        .agg(denominator=exact_sum(pl.col("denominator")))
    )
    rolled = (
        with_day.group_by([*_SPLIT_DAY_GROUP_COLUMNS, "day"])
        .agg(
            *(exact_sum(pl.col(name)).alias(name) for name in _SPLIT_SUMMED_COLUMNS),
            usage_start=pl.col("usage_start").min(),
            usage_end=pl.col("usage_end").max(),
        )
        .join(
            denominators,
            on=["split_line_item_parent_resource_id", "usage_type", "day"],
            how="left",
        )
        .with_columns(
            split_line_item_split_usage_ratio=pl.when(pl.col("denominator") > 0)
            .then(pl.col("split_line_item_split_usage") / pl.col("denominator"))
            .otherwise(0.0)
        )
        .select(list(_SPLIT_ROW_DTYPE))
    )
    return rolled.sort(
        ["usage_start", *_SPLIT_DAY_GROUP_COLUMNS], nulls_last=False, maintain_order=True
    )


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
        commitment_ledger: The director's Reserved Instances and Savings Plans.
        commitment_pricing: Optional provider of published commitment rates;
            built lazily at finalize only when the ledger is non-empty.
        discount: The scenario's resolved discount policy, or ``None`` when the
            scenario declares none -- in which case output is unchanged.
        support: The scenario's resolved AWS Support policy, or ``None`` when the
            scenario declares no plan -- in which case output is unchanged.
    """

    def __init__(
        self,
        output_dir: Path,
        world_state: WorldState,
        pricing_loader: PricingLoader,
        interval_ledger: IntervalLedger,
        scenario: ScenarioConfig,
        commitment_ledger: CommitmentLedger | None = None,
        commitment_pricing: CommitmentPricingProvider | None = None,
        jobs: int | None = None,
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
            commitment_ledger: The director's commitment ledger. Defaults to an
                empty ledger so callers that only render on-demand usage are
                unaffected.
            commitment_pricing: Optional pre-built commitment pricing provider.
                When omitted, one is created lazily at finalize time, and only
                if the commitment ledger is non-empty, so a commitment-free run
                never touches the commitment pricing artifact.
            jobs: Worker threads that render row chunks at finalize; ``None``
                picks a default (see :func:`curgen.parallel.resolve_jobs`).
                The output is identical for every value.
        """
        super().__init__(output_dir, world_state)
        self._jobs = resolve_jobs(jobs)
        self.pricing_loader = pricing_loader
        self.interval_ledger = interval_ledger
        self.commitment_ledger = commitment_ledger or CommitmentLedger()
        self._commitment_pricing = commitment_pricing
        self._seed = scenario.seed
        sim_start = _ensure_utc(scenario.simulation.start_date)
        sim_end = sim_start + timedelta(hours=scenario.simulation.duration_hours)
        self._sim_start = sim_start
        self._sim_end = sim_end
        self._billing_periods = calendar_billing_periods(sim_start, sim_end)
        cur_config = scenario.output.cur
        #: Codec and level for this run's CUR 2.0 data files, from
        #: ``output.cur.compression`` (zstd-7 by default).
        self._write_settings = settings_for_compression(cur_config.compression)
        #: Effective CUR 2.0 row granularity (``output.cur.granularity``).
        #: ``"daily"`` rolls every hourly row up to its UTC day; ``"hourly"``
        #: keeps hourly rows and leaves ``--fidelity aggregated`` to roll only
        #: the pre-cutoff window.
        self._granularity: str = cur_config.granularity
        #: Rows starting before this are rolled up to daily; ``None`` keeps
        #: everything hourly. Daily granularity rolls the whole run up by
        #: capping at the simulation end; otherwise ``--fidelity aggregated``
        #: rolls up before the window cutoff.
        if cur_config.granularity == "daily":
            self._hourly_cutoff: datetime | None = sim_end
        elif cur_config.aggregation_enabled:
            self._hourly_cutoff = hourly_cutoff(sim_end, cur_config.hourly_window_days)
        else:
            self._hourly_cutoff = None
        self._account_names: dict[str, str] = {
            account.id: account.name for account in scenario.simulation.accounts
        }
        self._payer_account_ids: dict[str, str] = resolve_payer_account_ids(
            scenario.simulation.accounts
        )
        self._marketplace = resolve_marketplace_subscriptions(scenario)
        #: Marketplace product code -> (seller, product name), for rendering.
        self._marketplace_products: dict[str, tuple[str, str]] = {
            subscription.product_code: (subscription.seller, subscription.product_name)
            for subscription in self._marketplace
        }
        #: Declared credits, refunds and tax entries (see :mod:`curgen.adjustments`).
        self._adjustments = resolve_adjustments(scenario)
        #: Remaining credit balances, carried from period to period.
        self._adjustment_state = initial_state(self._adjustments)
        #: The scenario's EDP / private-rate discount, or ``None``. Applies to
        #: every ``*_net_*`` column and adds one discount line item per
        #: discounted charge; a scenario without a ``discount`` block resolves to
        #: ``None`` and its output is unchanged.
        self._discount = resolve_discount(scenario)
        #: The scenario's AWS Support plan, or ``None``. When set, each billing
        #: period gains one plan-fee line item; a scenario without a ``support``
        #: block (or with ``plan: none``) resolves to ``None`` and its output is
        #: byte-identical to before.
        self._support: SupportPolicy | None = resolve_support(scenario)
        #: Whether CUR 2.0 output carries split cost allocation rows
        #: (``output.split_cost_allocation``, off by default).
        self._split_cost_allocation = scenario.output.split_cost_allocation
        #: Opt-in restated-bill settings (``output.cur.restated_bill``), or
        #: ``None`` when disabled -- the default one-file-per-month path.
        restated_bill = cur_config.restated_bill
        self._restated_bill: RestatedBillConfig | None = (
            restated_bill if restated_bill.enabled else None
        )
        #: Per-run split cost state, built at finalize and only when the flag is
        #: on, so a default run does no split cost work at all.
        self._split_context: _SplitContext | None = None
        #: ``interval_idx`` of the tag-less sentinel interval every split cost
        #: row points at (see :meth:`_split_rows_for_block`).
        self._split_tag_index = 0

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

        With ``output.cur.granularity == "daily"``, every hourly row is rolled
        up to one row per UTC day in every period, including committed usage
        (see :func:`_daily_commitment_rows`) and split cost allocation rows
        (see :func:`_daily_split_rows`). With the default ``hourly``
        granularity and ``output.cur.aggregation_enabled``, only usage before
        the last ``hourly_window_days`` days is rolled up (see
        :func:`_daily_rows`) and the rest stays hourly.

        Expands the ledger's closed intervals into hourly rows, decorates them
        with bill, identity, product and resource-tag columns, and writes each
        calendar month's rows, with the full pinned schema, to
        ``cur2/data/BILLING_PERIOD=YYYY-MM/`` plus a manifest under
        ``cur2/metadata/BILLING_PERIOD=YYYY-MM/``. A row belongs to the month
        its usage starts in. Every month the run touches gets a file, empty
        or not.

        With ``output.split_cost_allocation``, the per-run split cost state is
        resolved here (see :meth:`_build_split_context`) and each window's
        zero-cost ``AmazonEKS`` / ``AmazonECS`` rows are merged into its blocks
        as they render, so at most one window of them is resident at a time.

        With a ``support`` block, each period also gains one AWS Support plan-fee
        row (and its discount row) after that period's usage and adjustment rows
        (see :meth:`_with_period_tail`).
        """
        intervals = [
            interval for interval in self.interval_ledger.closed_intervals if interval.is_billable
        ]
        usage_template_cache: dict[tuple[Any, ...], _IntervalUsageTemplate] = {}
        usage = [
            item
            for idx, interval in enumerate(intervals)
            for item in _interval_usage_items(
                interval,
                self.pricing_loader,
                idx,
                self._discount,
                template_cache=usage_template_cache,
            )
        ]
        # Tags come from the interval itself (the tags in force during that
        # interval), never from current world state -- a resource's tags can
        # differ across its own intervals after a modify_tags mutation.
        tags_by_interval: dict[int, tuple[tuple[str, str], ...]] = {
            idx: interval.tags for idx, interval in enumerate(intervals)
        }
        # Marketplace subscriptions take the synthetic interval indices right
        # after the ledger's, so their rows expand, roll up and carry tags
        # through the same path as resource usage.
        for offset, subscription in enumerate(self._marketplace):
            marketplace_idx = len(intervals) + offset
            tags_by_interval[marketplace_idx] = subscription.tags
            usage.extend(_marketplace_usage_items(subscription, marketplace_idx, self._discount))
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
        if self._split_cost_allocation:
            # Split rows are generated per window, so cap the window even when
            # the ledger is sparse enough that the row-group sizing would ask
            # for a much wider one. Chunking re-cuts every window, so the file
            # is unchanged either way.
            width = min(width, _SPLIT_WINDOW_WIDTH)

        # Commitment allocation is a second pass over the expanded ledger. A
        # commitment-free run takes none of it: no provider, no allocator, no
        # extra columns, so its output is byte-for-byte what it was before.
        commitment_context: _CommitmentRenderContext | None = None
        if not self.commitment_ledger.is_empty:
            fee_tag_index: dict[str, int] = {}
            next_index = len(intervals) + len(self._marketplace)
            for commitment in self.commitment_ledger.commitments:
                if commitment.tags:
                    tags_by_interval[next_index] = tuple(sorted(commitment.tags.items()))
                    fee_tag_index[commitment.commitment_id] = next_index
                    next_index += 1
            commitment_context = self._build_commitment_context(
                usage, fee_tag_index, tag_set_of=tag_set_of, intervals=intervals
            )

        if self._split_cost_allocation:
            # Split rows carry their own tags, so they all point at one tag-less
            # sentinel interval: the per-interval tag gather is then null for
            # them and the renderer falls back to the row's own list.
            self._split_tag_index = max(tags_by_interval, default=-1) + 1
            tags_by_interval[self._split_tag_index] = ()
            self._split_context = self._build_split_context(intervals)

        # One accumulator for the whole run: credits carry across periods, and
        # refund resource IDs are validated against every period before any
        # adjustment is written. Runs without adjustments take the untouched
        # fast path. Concurrent period workers accumulate into their own local
        # accumulators and merge into these run-wide ones strictly in period
        # order (see _render_period and _with_period_tail).
        accumulator: BaseCostAccumulator | None = (
            None if self._adjustments.is_empty else BaseCostAccumulator()
        )
        #: Gross AWS charges, one accumulator for the whole run. Built only when
        #: a support plan is declared: the fee is a monthly figure, so every
        #: period's base has to be summed until that period is complete.
        support_costs: BaseCostAccumulator | None = (
            None if self._support is None else BaseCostAccumulator()
        )
        needs_billing = support_costs is not None or not self._adjustments.is_empty
        if accumulator is not None:
            validate_refund_resources(self._adjustments, _billed_resources(anchored))
        # Every interval's tags, rendered once for the whole run: the arrays
        # cover every interval, so rebuilding them per period cost
        # O(periods x intervals) and dominated long runs.
        tag_arrays = _cur2_tag_arrays(tags_by_interval)

        # Split the worker budget between months and the chunk pool inside each
        # month, so the total stays at ``self._jobs`` threads: a one-month run
        # renders its chunks on every worker, a year-long run writes
        # ``self._jobs`` months at once with one chunk thread each. Running both
        # pools at full width multiplied in-flight chunks (jobs x jobs) and
        # nearly doubled peak memory for a small speedup.
        periods = self._billing_periods
        period_jobs = max(1, min(self._jobs, len(periods)))
        chunk_jobs = max(1, self._jobs // period_jobs)

        if period_jobs == 1:
            # One month at a time: keep the simple sequential loop with no
            # cross-period coordination events.
            for period in periods:
                self._render_period(
                    period,
                    anchored=anchored,
                    width=width,
                    commitment_context=commitment_context,
                    tags_by_interval=tags_by_interval,
                    tag_arrays=tag_arrays,
                    accumulator=accumulator,
                    support_costs=support_costs,
                    chunk_jobs=chunk_jobs,
                )
            return

        # Periods are submitted in period order to the pool's FIFO work queue.
        # Hence a period's predecessor is always already running or finished
        # when the worker starts, so waiting on the predecessor's tail event
        # cannot deadlock. Each worker renders and writes its own period file
        # while the previous period's tail is already done; the only shared
        # state is the run-wide accumulators and self._adjustment_state, which
        # are touched strictly in period order after the wait.
        tail_done = [threading.Event() for _ in periods] if needs_billing else []
        with ThreadPoolExecutor(
            max_workers=period_jobs, thread_name_prefix="curgen-period"
        ) as pool:
            futures = [
                pool.submit(
                    self._render_period,
                    period,
                    anchored=anchored,
                    width=width,
                    commitment_context=commitment_context,
                    tags_by_interval=tags_by_interval,
                    tag_arrays=tag_arrays,
                    accumulator=accumulator,
                    support_costs=support_costs,
                    wait_for=tail_done[index - 1] if tail_done and index > 0 else None,
                    signal=tail_done[index] if tail_done else None,
                    chunk_jobs=chunk_jobs,
                )
                for index, period in enumerate(periods)
            ]
            for future in futures:
                future.result()

    def _render_period(
        self,
        period: tuple[datetime, datetime],
        *,
        anchored: pl.DataFrame,
        width: timedelta,
        commitment_context: _CommitmentRenderContext | None,
        tags_by_interval: Mapping[int, tuple[tuple[str, str], ...]],
        tag_arrays: tuple[pa.Array[Any], pa.Array[Any]],
        accumulator: BaseCostAccumulator | None,
        support_costs: BaseCostAccumulator | None,
        wait_for: threading.Event | None = None,
        signal: threading.Event | None = None,
        chunk_jobs: int = 1,
    ) -> None:
        """Render and write one billing period's data file and manifest.

        The period streams its usage rows through ``_iter_cur2_tables`` with
        ``jobs=chunk_jobs``, this period's share of the worker budget (see
        :meth:`finalize`). The output is byte-identical to a serial run. When the scenario has adjustments or a support plan,
        charges are folded into local accumulators for this period and folded
        into the run-wide ones in the period's tail (see
        :meth:`_with_period_tail`). The tail wrapper records where tail rows
        begin so opt-in restated-bill snapshots can include them only from the
        close snapshot onward; with restated bills off the holder is unused.

        Args:
            period: The billing period's ``(start, exclusive end)``.
            anchored: Anchored intervals with a ``tag_set`` column.
            width: Hourly window width.
            commitment_context: Commitment rendering state, or ``None`` for the
                zero-commitment fast path.
            tags_by_interval: Filtered, sorted customer tags keyed by
                ``interval_idx``.
            tag_arrays: Pre-built per-interval tag arrays shared by all periods.
            accumulator: The run-wide adjustment accumulator, or ``None`` when
                no adjustments are declared.
            support_costs: The run-wide gross-charge accumulator, or ``None``
                when no support plan is declared.
            wait_for: The predecessor period's tail-complete event, or ``None``
                for the first period or the sequential path.
            signal: This period's tail-complete event, or ``None`` for the
                sequential path. Always set in ``finally`` so an error cannot
                leave a successor blocked forever.
            chunk_jobs: Worker threads rendering this period's chunks.
        """
        try:
            # Local accumulators keep the streaming pass independent of other
            # periods; their keys include period_start, so merging them into
            # the run-wide accumulators is exact and order-independent.
            local_accumulator = None if accumulator is None else BaseCostAccumulator()
            local_support_costs = None if support_costs is None else BaseCostAccumulator()
            blocks = self._period_rows(
                anchored, period, width, commitment_context=commitment_context
            )
            if self._discount is not None:
                # One discount line item interleaved after each charge it
                # discounts, before chunking, so window and row-group sizing
                # see the rows they will actually write.
                blocks = (_with_discount_rows(block, self._discount) for block in blocks)
            if local_accumulator is not None or local_support_costs is not None:
                # Accumulate the interleaved blocks, so the base the adjustments
                # are computed from is the gross charge plus the negative
                # discount row that offsets it -- the charge after discount,
                # exactly as FOCUS bills it -- while the support fee base keeps
                # the gross charge with the discount rows filtered out.
                blocks = self._accumulating_frames(
                    blocks,
                    local_accumulator,
                    period,
                    support_costs=local_support_costs,
                )
            tables = _iter_cur2_tables(
                blocks,
                tags_by_interval=tags_by_interval,
                account_names=self._account_names,
                payer_account_ids=self._payer_account_ids,
                billing_period=period,
                invoice_id=self.invoice_id(period[0]),
                row_offset=0,
                marketplace_products=self._marketplace_products,
                discount=self._discount,
                tag_arrays=tag_arrays,
                jobs=chunk_jobs,
            )
            # Populated by _with_period_tail while the writer streams the
            # period; stays None when no tail wrapper runs (no tail rows).
            tail_start: list[int | None] = [None]
            if local_accumulator is not None or local_support_costs is not None:
                tables = self._with_period_tail(
                    tables,
                    accumulator,
                    period,
                    row_offset=0,
                    support_costs=support_costs,
                    local_accumulator=local_accumulator,
                    local_support_costs=local_support_costs,
                    wait_for=wait_for,
                    signal=signal,
                    tail_state=tail_start,
                )
            self._write_period(period, tables, tail_start_state=tail_start)
        finally:
            if signal is not None:
                signal.set()

    def _accumulating_frames(
        self,
        frames: Iterable[pl.DataFrame],
        accumulator: BaseCostAccumulator | None,
        period: tuple[datetime, datetime],
        *,
        support_costs: BaseCostAccumulator | None = None,
    ) -> Iterator[pl.DataFrame]:
        """Pass period rows through untouched while folding their costs in.

        Args:
            frames: The period's row blocks from :meth:`_period_rows`.
            accumulator: The period's adjustment accumulator (merged into the
                run-wide one by :meth:`_with_period_tail`), or ``None`` when the
                scenario declares no adjustments.
            period: The period those blocks belong to.
            support_costs: The period's gross-charge accumulator the support
                fee base reads, or ``None`` when the scenario declares no
                support plan.

        Yields:
            The same blocks, in order.
        """
        for frame in frames:
            _record_base_costs(
                frame,
                accumulator,
                period,
                self._marketplace_products,
                self._discount,
                support_costs=support_costs,
            )
            yield frame

    def _with_period_tail(
        self,
        tables: Iterable[pa.Table],
        accumulator: BaseCostAccumulator | None,
        period: tuple[datetime, datetime],
        *,
        row_offset: int,
        support_costs: BaseCostAccumulator | None,
        local_accumulator: BaseCostAccumulator | None = None,
        local_support_costs: BaseCostAccumulator | None = None,
        wait_for: threading.Event | None = None,
        signal: threading.Event | None = None,
        tail_state: list[int | None] | None = None,
    ) -> Iterator[pa.Table]:
        """Yield a period's rendered tables, then its adjustment and support rows.

        The adjustment records are computed only once the period's charges have
        been streamed -- the tax base is a whole-period figure -- and are
        written after them, so the file keeps its usage-first order. The period's
        AWS Support charge follows the adjustment rows for the same reason: its
        fee base is every charge the period billed. Their identity IDs continue
        the period's month-prefixed ordinals, which are known exactly because
        the tables are consumed here.

        In the concurrent path, the tail waits for the predecessor period's
        tail to finish, merges this period's local accumulators into the
        run-wide ones, computes the tail tables, yields them, and only then
        signals the successor -- after the tail tables have been handed to the
        writer stream, so the writer's final flush and close can overlap with
        the next period's tail. Per-period accumulation is exact because
        :class:`~curgen.adjustments.BaseCostAccumulator` keys include
        ``period_start`` and ``usage_date``, each period sums its routes in the
        same order as before, and ``compute_adjustments`` /
        ``compute_period_support`` filter by ``period_start``.

        Args:
            tables: The period's rendered tables, in row order.
            accumulator: The run-wide adjustment accumulator, or ``None`` when
                no adjustments are declared.
            period: The period's ``(start, exclusive end)``.
            row_offset: Rows already written earlier in this period's file.
            support_costs: The run-wide gross-charge accumulator, or ``None``
                when no support plan is declared.
            local_accumulator: This period's local adjustment accumulator to
                merge before computing, or ``None``.
            local_support_costs: This period's local gross-charge accumulator
                to merge before computing, or ``None``.
            wait_for: The predecessor period's tail-complete event to wait on
                before touching shared tail state, or ``None`` for the first
                period or the sequential path.
            signal: This period's tail-complete event, set after the tail
                tables have been handed to the caller (or on error/close).
            tail_state: Optional one-element holder set to the first tail-row
                position once the usage tables have streamed (used by the
                restated-bill snapshots to place the period's tail rows).

        Yields:
            The period's tables, then one adjustment table when the period has
            any adjustment record, then one support table when a plan is
            declared.
        """
        written = 0
        try:
            for table in tables:
                written += table.num_rows
                yield table
            next_row = row_offset + written
            if tail_state is not None:
                tail_state[0] = next_row
            if wait_for is not None:
                wait_for.wait()
            # Shared tail state is only touched after the predecessor signaled,
            # so access is strictly in period order without a lock. Keys include
            # period_start, so per-period accumulators have disjoint keys.
            if accumulator is not None and local_accumulator is not None:
                accumulator.merge(local_accumulator)
            if support_costs is not None and local_support_costs is not None:
                support_costs.merge(local_support_costs)
            period_records: Sequence[AdjustmentRecord] = []
            tail_tables: list[pa.Table] = []
            if accumulator is not None:
                period_records, self._adjustment_state = compute_adjustments(
                    self._adjustments,
                    period_start=period[0],
                    period_end=period[1],
                    run_start=self._sim_start,
                    run_end=self._sim_end,
                    costs=accumulator.costs,
                    state=self._adjustment_state,
                )
                if period_records:
                    adjustment_table = _build_adjustment_table(
                        period_records,
                        account_names=self._account_names,
                        payer_account_ids=self._payer_account_ids,
                        billing_period=period,
                        invoice_id=self.invoice_id(period[0]),
                        row_offset=next_row,
                        marketplace_products=self._marketplace_products,
                    )
                    next_row += adjustment_table.num_rows
                    tail_tables.append(adjustment_table)
            if support_costs is not None:
                # Guarded by finalize: support_costs exists only when a policy does.
                assert self._support is not None
                credit_total = (
                    credit_total_for_period(period_records, self._support)
                    if period_records
                    else Decimal(0)
                )
                charge = compute_period_support(
                    self._support,
                    costs=support_costs.costs,
                    period_start=period[0],
                    credit_total=credit_total,
                )
                tail_tables.append(
                    _build_support_table(
                        charge,
                        self._support,
                        self._discount,
                        account_names=self._account_names,
                        payer_account_ids=self._payer_account_ids,
                        billing_period=period,
                        invoice_id=self.invoice_id(period[0]),
                        row_offset=next_row,
                        usage_start=max(period[0], self._sim_start),
                        usage_end=min(period[1], self._sim_end),
                    )
                )
            for table in tail_tables:
                yield table
        finally:
            # Signal after the tail tables have been handed to the writer (or
            # if anything failed first), never after waiting for the file flush.
            if signal is not None:
                signal.set()

    def _build_commitment_context(
        self,
        usage: Sequence[_IntervalUsage],
        fee_tag_index: dict[str, int],
        *,
        tag_set_of: Mapping[int, int],
        intervals: Sequence[BillingInterval],
    ) -> _CommitmentRenderContext:
        """Build the state the commitment rendering path needs.

        The per-RI public on-demand rates are resolved once, up front, so even
        an hour with no usage prices an RI's ``discount_rate`` override against
        the published rate rather than against zero. The resolver covers every
        RI service, not just EC2, because the allocator matches RDS,
        ElastiCache, OpenSearch and Redshift reservations too.

        Args:
            usage: The resolved per-interval usage records.
            fee_tag_index: Synthetic tag-array indices for tagged commitments.
            tag_set_of: ``interval_idx`` -> tag-set id, so the aggregated
                commitment path can group a day's rows by tags.
            intervals: The billable intervals, in ``interval_idx`` order; each
                one's billing key supplies the engine and Multi-AZ scope its
                allocation rows carry.

        Returns:
            The per-run commitment rendering context.
        """
        provider = self._commitment_pricing or CommitmentPricingProvider()
        engine_by_interval: dict[int, str] = {}
        multi_az_by_interval: dict[int, bool] = {}
        for interval_idx, interval in enumerate(intervals):
            engine, multi_az = ri_scope_attributes(interval)
            engine_by_interval[interval_idx] = engine
            multi_az_by_interval[interval_idx] = multi_az
        product_meta_by_interval: dict[int, _ProductMeta] = {}
        service_by_interval: dict[int, str] = {}
        is_spot_by_interval: dict[int, bool] = {}
        operating_system_by_interval: dict[int, str] = {}
        tenancy_by_interval: dict[int, str] = {}
        transfer_endpoints: dict[int, tuple[str | None, ...]] = {}
        for item in usage:
            product_meta_by_interval.setdefault(
                item.interval_idx,
                (item.volume_type, item.memory_size, item.billing_mode, item.lb_type),
            )
            service_by_interval.setdefault(item.interval_idx, item.service)
            is_spot_by_interval.setdefault(item.interval_idx, item.is_spot)
            operating_system_by_interval.setdefault(item.interval_idx, item.operating_system)
            tenancy_by_interval.setdefault(item.interval_idx, item.tenancy)
            if item.from_location is not None:
                transfer_endpoints[item.interval_idx] = tuple(
                    getattr(item, name) for name in _TRANSFER_COLUMNS
                )
        discount = self._discount
        discount_rate_by_arn = (
            {}
            if discount is None
            else {
                commitment.arn: discount.rate_for(
                    _commitment_fee_service(commitment), marketplace=False
                )
                for commitment in self.commitment_ledger.commitments
            }
        )
        return _CommitmentRenderContext(
            pricing_provider=provider,
            ri_od_rates=resolve_ri_on_demand_rates(self.commitment_ledger, self.pricing_loader),
            product_meta_by_interval=product_meta_by_interval,
            service_by_interval=service_by_interval,
            is_spot_by_interval=is_spot_by_interval,
            operating_system_by_interval=operating_system_by_interval,
            tenancy_by_interval=tenancy_by_interval,
            engine_by_interval=engine_by_interval,
            multi_az_by_interval=multi_az_by_interval,
            fee_tag_index=fee_tag_index,
            tag_set_of=dict(tag_set_of),
            discount_rate_by_arn=discount_rate_by_arn,
            transfer_endpoints=transfer_endpoints,
            marketplace_codes=tuple(sorted(self._marketplace_products)),
        )

    def _build_split_context(self, intervals: Sequence[BillingInterval]) -> _SplitContext:
        """Resolve every container host in the run, from the interval ledger alone.

        Node groups and ECS services come from their closed intervals, and ECS
        hosts from EC2 intervals whose customer tag ``ecs-cluster`` names a
        cluster that runs an EC2-launch service in the same account and region.
        Each span resolves its tag list and Availability Zone once, so the
        per-window work is a lookup rather than a re-resolution.

        Host costs are not gathered here: they come from the rendered rows of
        each window (see :func:`_host_hour_costs`), which is what makes the split
        reflect the amortized cost a commitment actually covered.

        Args:
            intervals: The billable intervals, in ``interval_idx`` order.

        Returns:
            The per-run split cost context.
        """
        eks_hosts: dict[str, list[_EksNodeGroupSpan]] = {}
        ecs_services: dict[tuple[str, str, str], list[_EcsServiceSpan]] = {}
        cluster_keys: set[tuple[str, str, str]] = set()
        for interval in intervals:
            service = interval.resource_type
            if service in ("eks_nodegroup", "nodegroup"):
                instance_types = (
                    list(interval.key[4])
                    if len(interval.key) > 4 and isinstance(interval.key[4], (list, tuple))
                    else ["t3.medium"]
                )
                desired_size = int(interval.key[5]) if len(interval.key) > 5 else 2
                vcpu, memory_gib = _node_group_capacity(instance_types, desired_size)
                eks_hosts.setdefault(interval.resource_id, []).append(
                    _EksNodeGroupSpan(
                        start=_ensure_utc(interval.start_time),
                        end=_ensure_utc(interval.end_time),
                        account_id=interval.account_id,
                        region=interval.region,
                        cluster_name=_eks_cluster_from_nodegroup_arn(interval.resource_id),
                        vcpu=vcpu,
                        memory_gib=memory_gib,
                        node_count=max(desired_size, 0),
                        tags=tuple(sorted(filter_customer_tags(dict(interval.tags)).items())),
                        availability_zone=resolve_availability_zone(
                            interval.resource_id, interval.region, interval.availability_zone
                        ),
                    )
                )
            elif service == "ecs_service":
                # Fargate tasks are not split: AWS allocates only EC2-hosted
                # container capacity, and a Fargate task's cost is already its
                # own line item.
                launch_type = str(interval.key[4]) if len(interval.key) > 4 else "FARGATE"
                if launch_type != "EC2":
                    continue
                cluster_name, service_name = _ecs_names_from_service_arn(interval.resource_id)
                cluster_key = (interval.account_id, interval.region, cluster_name)
                cluster_keys.add(cluster_key)
                ecs_services.setdefault(cluster_key, []).append(
                    _EcsServiceSpan(
                        start=_ensure_utc(interval.start_time),
                        end=_ensure_utc(interval.end_time),
                        cluster_name=cluster_name,
                        service_name=service_name,
                        resource_id=interval.resource_id,
                        running_count=int(interval.key[5]) if len(interval.key) > 5 else 1,
                        cpu=str(interval.key[6]) if len(interval.key) > 6 else "256",
                        memory=str(interval.key[7]) if len(interval.key) > 7 else "512",
                    )
                )
        ecs_hosts: dict[tuple[str, str, str], dict[str, list[_EcsHostSpan]]] = {}
        ecs_cluster_of: dict[str, tuple[str, str, str]] = {}
        for interval in intervals:
            if interval.resource_type != "ec2":
                continue
            tagged_cluster = dict(interval.tags).get("ecs-cluster")
            if not tagged_cluster:
                continue
            cluster_key = (interval.account_id, interval.region, tagged_cluster)
            if cluster_key not in cluster_keys:
                continue
            spec = instance_spec(str(interval.key[3]) if len(interval.key) > 3 else "")
            ecs_hosts.setdefault(cluster_key, {}).setdefault(interval.resource_id, []).append(
                _EcsHostSpan(
                    start=_ensure_utc(interval.start_time),
                    end=_ensure_utc(interval.end_time),
                    account_id=interval.account_id,
                    region=interval.region,
                    cluster_name=tagged_cluster,
                    vcpu=spec.vcpu,
                    memory_gib=spec.memory_gib,
                    tags=tuple(sorted(filter_customer_tags(dict(interval.tags)).items())),
                    availability_zone=resolve_availability_zone(
                        interval.resource_id, interval.region, interval.availability_zone
                    ),
                )
            )
            ecs_cluster_of.setdefault(interval.resource_id, cluster_key)
        return _SplitContext(
            sim_start=self._sim_start,
            eks_hosts={name: tuple(spans) for name, spans in eks_hosts.items()},
            ecs_hosts={
                key: {name: tuple(spans) for name, spans in hosts.items()}
                for key, hosts in ecs_hosts.items()
            },
            ecs_cluster_of=ecs_cluster_of,
            ecs_services={key: tuple(spans) for key, spans in ecs_services.items()},
        )

    def _eks_split_rows(
        self, context: _SplitContext, costs: Mapping[tuple[str, datetime], _HostCost]
    ) -> list[dict[str, Any]]:
        """Render one window's EKS split rows, one node group hour at a time.

        Args:
            context: The per-run split cost state.
            costs: The window's host hours, from :func:`_host_hour_costs`.

        Returns:
            CUR 2.0 row dicts for every pod on every node group hour.
        """
        records: list[dict[str, Any]] = []
        for key in sorted(costs):
            resource_id, hour = key
            spans = context.eks_hosts.get(resource_id)
            if not spans:
                continue
            span = _span_at(spans, hour)
            if not isinstance(span, _EksNodeGroupSpan):
                continue
            cost = costs[key]
            host = Host(
                resource_id=resource_id,
                account_id=span.account_id,
                region=span.region,
                kind="eks",
                cluster_name=span.cluster_name,
                vcpu=span.vcpu,
                memory_gib=span.memory_gib,
                unblended_cost=cost.effective,
                net_cost=cost.net,
                public_on_demand_cost=cost.public_on_demand,
                node_count=span.node_count,
            )
            workloads = synthesize_eks_pods(self._seed, host, _hour_index(context.sim_start, hour))
            records.extend(
                _split_row_records(
                    allocate(host, workloads),
                    host=host,
                    span=span,
                    cost=cost,
                    hour=hour,
                    kind="eks",
                    interval_idx=self._split_tag_index,
                )
            )
        return records

    def _ecs_split_rows(
        self, context: _SplitContext, costs: Mapping[tuple[str, datetime], _HostCost]
    ) -> list[dict[str, Any]]:
        """Render one window's ECS split rows, one cluster hour at a time.

        Tasks are packed across every host of the cluster that is running in
        that hour (see :func:`curgen.split_cost.place_ecs_tasks`), then each
        host's cost is allocated over the tasks placed on it. A cluster hour
        with no hosts, or with no running tasks, produces no rows.

        Args:
            context: The per-run split cost state.
            costs: The window's host hours, from :func:`_host_hour_costs`.

        Returns:
            CUR 2.0 row dicts for every task on every host hour.
        """
        hosts_by_cluster_hour: dict[
            tuple[tuple[str, str, str], datetime], list[tuple[str, _EcsHostSpan, _HostCost]]
        ] = {}
        for key in sorted(costs):
            resource_id, hour = key
            cluster_key = context.ecs_cluster_of.get(resource_id)
            if cluster_key is None:
                continue
            spans = context.ecs_hosts.get(cluster_key, {}).get(resource_id)
            if not spans:
                continue
            span = _span_at(spans, hour)
            if not isinstance(span, _EcsHostSpan):
                continue
            hosts_by_cluster_hour.setdefault((cluster_key, hour), []).append(
                (resource_id, span, costs[key])
            )

        records: list[dict[str, Any]] = []
        for cluster_key, hour in sorted(hosts_by_cluster_hour):
            hour_index = _hour_index(context.sim_start, hour)
            tasks: list[Workload] = []
            for service in context.ecs_services.get(cluster_key, ()):
                if not service.start <= hour < service.end:
                    continue
                tasks.extend(
                    ecs_task_workloads(
                        self._seed,
                        service.cluster_name,
                        service.service_name,
                        service.resource_id,
                        cluster_key[0],
                        cluster_key[1],
                        service.running_count,
                        service.cpu,
                        service.memory,
                        hour_index,
                    )
                )
            if not tasks:
                continue
            host_objects: dict[str, Host] = {}
            host_spans: dict[str, tuple[_EcsHostSpan, _HostCost]] = {}
            for resource_id, span, cost in hosts_by_cluster_hour[(cluster_key, hour)]:
                host_objects[resource_id] = Host(
                    resource_id=resource_id,
                    account_id=span.account_id,
                    region=span.region,
                    kind="ecs",
                    cluster_name=span.cluster_name,
                    vcpu=span.vcpu,
                    memory_gib=span.memory_gib,
                    unblended_cost=cost.effective,
                    net_cost=cost.net,
                    public_on_demand_cost=cost.public_on_demand,
                )
                host_spans[resource_id] = (span, cost)
            placed = place_ecs_tasks(tasks, list(host_objects.values()))
            for resource_id in sorted(placed):
                host = host_objects[resource_id]
                span, cost = host_spans[resource_id]
                records.extend(
                    _split_row_records(
                        allocate(host, placed[resource_id]),
                        host=host,
                        span=span,
                        cost=cost,
                        hour=hour,
                        kind="ecs",
                        interval_idx=self._split_tag_index,
                    )
                )
        return records

    def _split_rows_for_block(self, hourly_rows: pl.DataFrame | None) -> pl.DataFrame:
        """Build one rendered block's split cost rows as a renderable frame.

        The host costs come from these rows, read on both bases: gross amortized
        cost for ``split_line_item_*`` and net effective cost for its ``net_``
        pair, scaled by the scenario's discount exactly as the rendered net
        columns are (see :func:`_host_hour_costs`). Adjustment and discount line
        items are left out of both, so a credit, refund, tax or discount row can
        never shift a host's basis.

        Args:
            hourly_rows: The block's *hourly* rows -- the same rows the block
                renders, before any daily rollup -- so a covered host hour is
                priced at its amortized cost. ``None`` for a block with no
                hourly source (the monthly ``RIFee`` rows).

        Returns:
            A frame in :data:`_SPLIT_ROW_DTYPE`, sorted by usage start,
            resource and usage type. Empty (with that schema) when there is
            nothing to split.
        """
        context = self._split_context
        if context is None or hourly_rows is None or not context.has_hosts:
            return pl.DataFrame(schema=_SPLIT_ROW_DTYPE)
        host_ids = set(context.eks_hosts) | set(context.ecs_cluster_of)
        costs = _host_hour_costs(hourly_rows, host_ids, self._discount)
        if not costs:
            return pl.DataFrame(schema=_SPLIT_ROW_DTYPE)
        records = self._eks_split_rows(context, costs)
        records.extend(self._ecs_split_rows(context, costs))
        if not records:
            return pl.DataFrame(schema=_SPLIT_ROW_DTYPE)
        frame = pl.DataFrame(records, schema=_SPLIT_ROW_DTYPE)
        return frame.sort(["usage_start", "resource_id", "usage_type"])

    def _merge_split_rows(
        self, block: pl.DataFrame, hourly_rows: pl.DataFrame | None = None
    ) -> pl.DataFrame:
        """Merge a block's split cost rows into it.

        Rows are interleaved by ``usage_start`` so the file stays ordered; the
        sort is stable, so the block's own order (which the caller already
        sorted with a total key) survives. Every block of a split cost run gains
        the split columns as typed nulls even when it has no split rows, in one
        fixed order, so chunks stay concatenable and the file has one schema.

        Args:
            block: The block's rows, already sorted.
            hourly_rows: The block's hourly rows, before any daily rollup, which
                the split cost is read from -- the block itself when it is
                already hourly, ``None`` when it has no hourly source.

        Returns:
            The block with its split rows merged in. ``block`` itself when split
            cost allocation is off.
        """
        if not self._split_cost_allocation:
            return block
        split = self._split_rows_for_block(hourly_rows)
        if self._granularity == "daily" and split.height:
            # Daily granularity rolls split rows to the same UTC day as their
            # host rows, so one file has one granularity. Hourly granularity
            # (including --fidelity aggregated) keeps today's mixed file.
            split = _daily_split_rows(split)
        merged = block
        if split.height:
            merged = pl.concat([block, split], how="diagonal_relaxed").sort(
                _HOURLY_SORT_KEY, nulls_last=False, maintain_order=True
            )
        for name, dtype in _SPLIT_MERGE_DTYPE.items():
            if name not in merged.columns:
                merged = merged.with_columns(pl.lit(None, dtype=dtype).alias(name))
        extra = [name for name in _SPLIT_MERGE_DTYPE if name not in block.columns]
        return merged.select([*block.columns, *extra])

    def _period_rows(
        self,
        anchored: pl.DataFrame,
        period: tuple[datetime, datetime],
        width: timedelta,
        *,
        commitment_context: _CommitmentRenderContext | None = None,
    ) -> Iterator[pl.DataFrame]:
        """One billing period's rows in order: daily rollups, then hourly detail.

        Daily rows all start before the hourly cutoff and every hourly row at
        or after it, so emitting the two blocks in sequence keeps the file
        sorted by ``usage_start``. Daily granularity sets the cutoff at the
        simulation end, so the whole period is one daily block; aggregated
        hourly output splits at the window cutoff.

        When commitments are active, every hour of the period is still expanded
        and allocated -- a commitment fee or an unused-RI tally exists even in
        an hour with no usage and must still be rendered -- but pre-cutoff
        rows are rolled up to one row per UTC day after allocation (see
        :meth:`_commitment_period_rows`). The monthly ``RIFee`` block follows
        the window blocks.

        Args:
            anchored: Anchored intervals with a ``tag_set`` column.
            period: The billing period's ``(start, exclusive end)``.
            width: Hourly window width.
            commitment_context: Commitment rendering state, or ``None`` for the
                zero-commitment fast path.

        Yields:
            Blocks of rows for :func:`_iter_cur2_tables`. With split cost
            allocation on, each window's split cost rows are merged into its
            block (see :meth:`_merge_split_rows`), which is why the aggregated
            path steps day-aligned windows rather than yielding one block per
            period.
        """
        start, end = period
        if commitment_context is not None:
            yield from self._commitment_period_rows(
                anchored,
                max(start, self._sim_start),
                min(end, self._sim_end),
                width,
                commitment_context,
            )
            return
        if self._hourly_cutoff is not None and self._hourly_cutoff > start:
            split = min(self._hourly_cutoff, end)
            if self._split_cost_allocation:
                # Day by day rather than one block per period, so each day's
                # split rows are read from its hourly rows before the rollup.
                for window_start, window_end in iter_day_aligned_windows(start, split, width):
                    hourly = next(
                        _iter_hourly_windows(
                            anchored, window_start, window_end, window_end - window_start
                        ),
                        None,
                    )
                    rows = self._merge_split_rows(
                        _daily_rows(anchored, window_start, window_end), hourly
                    )
                    if rows.height:
                        yield rows
            else:
                daily = _daily_rows(anchored, start, split)
                if daily.height:
                    yield daily
            start = split
        if self._split_cost_allocation:
            for frame in _iter_hourly_windows(anchored, start, end, width):
                rows = self._merge_split_rows(frame, frame)
                if rows.height:
                    yield rows
            return
        yield from _iter_hourly_windows(anchored, start, end, width)

    def _commitment_period_rows(
        self,
        anchored: pl.DataFrame,
        start: datetime,
        end: datetime,
        width: timedelta,
        context: _CommitmentRenderContext,
    ) -> Iterator[pl.DataFrame]:
        """Allocate one billing period's hours through RIs, plans and on-demand.

        Steps the period in consecutive windows. A window with active
        commitments but no usage is still allocated (and still yields its fee
        rows): an idle month must emit ``SavingsPlanRecurringFee`` and record
        ``RIFee`` tallies. The period's ``RIFee`` rows are emitted after the
        last window.

        Allocation always runs hour by hour over the whole period and feeds
        one :class:`PeriodRIAccumulator`, so RI tallies and the monthly
        ``RIFee`` are identical at every fidelity. Only the *rendering* of
        pre-cutoff rows differs: they are rolled up to one row per UTC day
        (see :func:`_daily_commitment_rows`), while the last
        ``hourly_window_days`` days stay hourly, mirroring the zero-commitment
        fast path in :meth:`_period_rows`; daily granularity rolls every
        hourly row up. A rolled-up column stays null when every hourly value
        in its group is null, at both granularities, matching the hourly rows
        it replaces.

        Args:
            anchored: Anchored intervals with a ``tag_set`` column.
            start: First hour of the billing period.
            end: Exclusive end of the billing period.
            width: Hourly (or preferred daily) window width.
            context: Commitment rendering state.

        Yields:
            Sorted blocks of post-allocation rows, then the period's ``RIFee``
            block when any reservation was active.
        """
        if start >= end:
            return
        accumulator = PeriodRIAccumulator(period_start=start, period_end=end)

        def allocate_rows(window_start: datetime, window_end: datetime) -> pl.DataFrame:
            """Allocate one window and tabulate its rows."""
            frame = next(
                _iter_hourly_windows(anchored, window_start, window_end, window_end - window_start),
                None,
            )
            marketplace_rows: pl.DataFrame | None = None
            if frame is not None and context.marketplace_codes:
                is_marketplace = pl.col("product_code").is_in(context.marketplace_codes)
                marketplace_rows = frame.filter(is_marketplace)
                frame = frame.filter(~is_marketplace)
            hourly_rows = (
                []
                if frame is None
                else _hourly_usage_rows(
                    frame,
                    service_by_interval=context.service_by_interval,
                    is_spot_by_interval=context.is_spot_by_interval,
                    operating_system_by_interval=context.operating_system_by_interval,
                    tenancy_by_interval=context.tenancy_by_interval,
                    engine_by_interval=context.engine_by_interval,
                    multi_az_by_interval=context.multi_az_by_interval,
                )
            )
            result = allocate_window(
                hourly_rows,
                self.commitment_ledger,
                window_start=window_start,
                window_end=window_end,
                payer_account_ids=self._payer_account_ids,
                pricing_provider=context.pricing_provider,
                ri_accumulator=accumulator,
                ri_od_rates=context.ri_od_rates,
            )
            rows = _commitment_row_frame(
                result.allocated_rows,
                [*result.sp_recurring_fee_rows, *result.upfront_fee_rows],
                product_meta_by_interval=context.product_meta_by_interval,
                fee_tag_index=context.fee_tag_index,
            )
            if marketplace_rows is not None and marketplace_rows.height:
                rows = pl.concat([rows, _as_commitment_rows(marketplace_rows)]).sort(
                    _COMMITMENT_SORT_KEY, nulls_last=False, maintain_order=True
                )
            rows = _with_transfer_endpoints(rows, context.transfer_endpoints)
            return self._with_discount_rate(rows, context)

        cutoff = self._hourly_cutoff
        split = start if cutoff is None or cutoff <= start else min(cutoff, end)
        if split > start:
            for window_start, window_end in iter_day_aligned_windows(start, split, width):
                hourly = allocate_rows(window_start, window_end)
                rows = self._merge_split_rows(
                    _daily_commitment_rows(hourly, context.tag_set_of),
                    hourly,
                )
                if rows.height:
                    yield rows
        window_start = split
        while window_start < end:
            window_end = min(window_start + width, end)
            hourly = allocate_rows(window_start, window_end)
            rows = self._merge_split_rows(hourly, hourly)
            if rows.height:
                yield rows
            window_start = window_end

        ri_fees = accumulator.finalize()
        if ri_fees:
            fee_rows = self._merge_split_rows(
                _commitment_row_frame(
                    [],
                    ri_fees,
                    product_meta_by_interval=context.product_meta_by_interval,
                    fee_tag_index=context.fee_tag_index,
                )
            )
            if fee_rows.height:
                fee_rows = _with_transfer_endpoints(fee_rows, context.transfer_endpoints)
                yield self._with_discount_rate(fee_rows, context)

    def _with_discount_rate(
        self, frame: pl.DataFrame, context: _CommitmentRenderContext
    ) -> pl.DataFrame:
        """Fill ``discount_rate`` on commitment rows from the charge that pays for them.

        The commitment path tabulates rows from the allocator rather than from
        :class:`_IntervalUsage`, so it resolves the rate here, once per window.
        A row is discounted at the rate of what actually pays for it:

        - a Marketplace row (``service == "marketplace"``) only when the
          scenario opts in;
        - a row attributed to a commitment (every ``DiscountedUsage``,
          ``SavingsPlanCoveredUsage``/``SavingsPlanNegation`` and fee row, all
          of which carry its ARN) at that commitment's *fee* service rate, so
          the amortized effective cost of a covered hour and the fee it
          amortizes are always discounted alike;
        - every other row at its own service's override or the default rate.

        A run with no discount leaves the column null.

        Args:
            frame: One window of commitment rows, carrying ``service`` and the
                commitment ARN columns.
            context: The per-run commitment rendering state, whose
                ``discount_rate_by_arn`` maps each commitment to its fee rate.

        Returns:
            The frame with ``discount_rate`` filled (or unchanged when the
            scenario declares no discount).
        """
        discount = self._discount
        if discount is None:
            return frame
        if discount.service_rates:
            rate: pl.Expr = pl.col("service").replace_strict(
                dict(discount.service_rates),
                default=discount.default_rate,
                return_dtype=pl.Float64,
            )
        else:
            rate = pl.lit(discount.default_rate, dtype=pl.Float64)
        if not discount.include_marketplace:
            rate = (
                pl.when(pl.col("service") == MARKETPLACE_SERVICE)
                .then(pl.lit(0.0, dtype=pl.Float64))
                .otherwise(rate)
            )
        if context.discount_rate_by_arn:
            commitment_rate = pl.coalesce(
                pl.col("savings_plan_savings_plan_a_r_n"),
                pl.col("reservation_reservation_a_r_n"),
            ).replace_strict(context.discount_rate_by_arn, default=None, return_dtype=pl.Float64)
            rate = pl.when(commitment_rate.is_not_null()).then(commitment_rate).otherwise(rate)
        return frame.with_columns(discount_rate=rate)

    def _write_period(
        self,
        period: tuple[datetime, datetime],
        tables: Iterable[pa.Table],
        *,
        tail_start_state: list[int | None] | None = None,
    ) -> int:
        """Write one billing period's data file(s) and manifest(s).

        Routes through :func:`curgen.parquet_writer.write_batches` so MAP
        columns keep their logical type (Polars sink_parquet would demote
        them to list<struct>) and the write settings built from
        ``output.cur.compression`` apply. ``tables`` is consumed lazily, so at
        most one chunk's worth of rendered rows is resident at a time.

        When ``output.cur.restated_bill.enabled`` is off (the default), writes
        the single monthly data file and manifest exactly as before. When it is
        on, the streamed table is written directly into the final snapshot's
        execution folder, then :func:`curgen.restated_bill.write_restated_versions`
        writes the filtered non-final snapshots and manifests (including the
        top-level latest-pointer manifest) around that final execution.

        Args:
            period: The billing period's ``(start, exclusive end)``.
            tables: Tables with the full pinned CUR 2.0 schema, in row order.
                May be empty, in which case a schema-only file is written.
            tail_start_state: Optional one-element holder carrying the first
                tail-row position once ``tables`` has been fully consumed.

        Returns:
            The number of rows written.
        """
        cur2_dir = self.output_dir / _CUR2_OUTPUT_DIRNAME
        restated_bill = self._restated_bill
        if restated_bill is None:
            partition = billing_period_partition(period[0])
            data_path = (
                cur2_dir / "data" / partition / _data_filename(self._write_settings.compression)
            )
            schema = cur2_schema()
            write_batches(
                tables, data_path, schema=schema, settings=self._write_settings, mkdir=True
            )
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

        schedule = snapshot_schedule(
            period,
            sim_start=self._sim_start,
            sim_end=self._sim_end,
            seed=self._seed,
            interval_hours=restated_bill.snapshot_interval_hours,
            post_close_days=restated_bill.post_close_days,
        )
        final = schedule[-1]
        if not final.final:
            raise ValueError("restated bill schedule did not end with a final snapshot")
        filename = _data_filename(self._write_settings.compression)
        final_path = snapshot_data_path(cur2_dir, period[0], final, filename)
        schema = cur2_schema()
        write_batches(tables, final_path, schema=schema, settings=self._write_settings, mkdir=True)
        row_count = pq.ParquetFile(final_path).metadata.num_rows
        # Only read after write_batches has fully consumed the tables iterable:
        # _with_period_tail sets the holder while streaming the period's tail.
        tail_start = tail_start_state[0] if tail_start_state is not None else None
        write_restated_versions(
            cur2_dir=cur2_dir,
            period=period,
            sim_end=self._sim_end,
            seed=self._seed,
            final_data_path=final_path,
            final_row_count=row_count,
            schema=schema,
            tail_start_row=tail_start,
            schedule=schedule,
            late_arrival_lag_hours=restated_bill.late_arrival_lag_hours,
            service_lag_hours=restated_bill.service_lag_hours,
            settings=self._write_settings,
        )
        return row_count
