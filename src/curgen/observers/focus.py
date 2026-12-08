"""FOCUS v1.4 renderer observer.

Renders the billing-interval ledger into FOCUS v1.4-shaped Parquet
using the pinned schema built from ``schemas/focus_v1_4_columns.json``. FOCUS
(FinOps Open Cost and Usage Specification) is a
vendor-neutral spec, not a reshuffling of CUR: this renderer must never
read ``usage_type`` or ``operation`` — those are AWS/CUR vocabulary. It gets
its per-interval data from :func:`curgen.expansion.get_interval_focus_metadata`,
a vendor-neutral resolver added alongside the existing CUR one, rather than
from :func:`curgen.expansion.get_interval_cur_metadata` (which returns
CUR-shaped fields including ``usage_type``).

FOCUS thinness: this simulator does
not model reservations, savings plans, or negotiated discounts. Every row
therefore has ``EffectiveCost == BilledCost == ContractedCost == ListCost``
and ``ChargeCategory == "Usage"``. This is intentional and conformant, not a
shortcut, but it means a green FOCUS validator does not by itself imply full
commitment-discount coverage. :func:`write_focus_thinness_readme` emits an
explicit caveat file alongside the Parquet output so this isn't left for the
data alone to imply.

Like :class:`~curgen.observers.cur2.CUR2Observer`, this observer is
ledger-driven: no per-event work, all rendering happens in :meth:`finalize`
from the director's closed, billable intervals. Output follows the same
calendar-month layout as CUR 2.0: one data file per billing period under
``focus/data/BILLING_PERIOD=YYYY-MM/`` and a manifest per period under
``focus/metadata/BILLING_PERIOD=YYYY-MM/``, written by
:meth:`FocusObserver._write_period`.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any

import polars as pl
import pyarrow as pa
import pyarrow.parquet as pq

from curgen.billing_interval import BillingInterval, IntervalLedger
from curgen.billing_periods import (
    ISO_FORMAT,
    billing_period_partition,
    calendar_billing_periods,
    invoice_id_for,
)
from curgen.expansion import (
    get_interval_focus_metadata,
    get_interval_line_items,
)
from curgen.focus_files import FOCUS_DIRNAME
from curgen.focus_metadata import (
    focus_availability_zone,
    focus_region_name,
    focus_unit,
)
from curgen.focus_names import charge_description, resource_display_name
from curgen.hourly import (
    anchored_intervals,
    iter_hourly_windows,
    rechunk,
    window_width,
)
from curgen.observers.base import Observer
from curgen.parquet_writer import DEFAULT_ROW_GROUP_SIZE, write_batches
from curgen.scenario import ACCOUNT_TYPE_STANDALONE, resolve_accounts
from curgen.schemas import focus_v1_4_schema

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Mapping

    from curgen.models import Resource, ResourceState
    from curgen.pricing import PricingLoader
    from curgen.scenario import ResolvedAccount, ScenarioConfig
    from curgen.world import WorldState

_FOCUS_OUTPUT_DIRNAME = FOCUS_DIRNAME
#: FOCUS calls this the export name: it prefixes data files and manifests.
_EXPORT_NAME = "curgen-focus"
#: One data file per calendar-month billing period.
_DATA_FILENAME = "curgen-focus-v1_4.parquet"
_MANIFEST_FILENAME = "curgen-focus-Manifest.json"
_FOCUS_README_FILENAME = "README.md"
_DEFAULT_CURRENCY = "USD"
_DEFAULT_CHARGE_CATEGORY = "Usage"
_DEFAULT_CHARGE_FREQUENCY = "Usage-Based"
_DEFAULT_INVOICE_ISSUER = "Amazon Web Services, Inc."
_DEFAULT_SERVICE_PROVIDER = "AWS"
#: FOCUS splits provider identity into the service provider that sells the
#: service and the host provider whose infrastructure runs it. Every simulated
#: service is AWS-hosted, so both columns carry the same canonical name.
_DEFAULT_HOST_PROVIDER = _DEFAULT_SERVICE_PROVIDER
#: FOCUS ``PricingCategory`` for on-demand list pricing, which is all CURGen
#: models (no commitments or dynamic pricing).
_DEFAULT_PRICING_CATEGORY = "Standard"
#: FOCUS ``SubAccountType`` display value. CURGen's sub accounts are AWS
#: accounts, not projects or folders, so one consistent label is correct.
_DEFAULT_SUB_ACCOUNT_TYPE = "Account"

#: Literal prefixes for the synthetic, vendor-neutral SKU identifiers. FOCUS
#: defines both columns as opaque strings; the prefix makes it obvious at a
#: glance which family an identifier belongs to when reading raw output.
_SKU_ID_PREFIX = "SKU-"
_SKU_PRICE_ID_PREFIX = "SKUPRICE-"
#: Hex characters kept from each SHA-1 digest. 16 hex characters (64 bits) is
#: ample for the handful of SKUs/price entries a simulation can produce while
#: keeping the emitted IDs readable.
_SKU_HASH_LENGTH = 16

#: Attribute-name fragments that describe pricing rather than functionality.
#: They never contribute to ``SkuId`` (which must survive price changes) and
#: are excluded from the functionality payload.
_NON_FUNCTIONAL_ATTRIBUTE_FRAGMENTS = ("price", "rate", "unit", "cost")

_FOCUS_THINNESS_README = """\
# FOCUS v1.4 output — thinness caveat

This dataset is a **thin but conformant** FOCUS v1.4 projection. CURGen does
not model reservations, savings plans, negotiated discounts, or amortized
prepaid commitments. As a direct consequence, on every row in this dataset:

- `EffectiveCost == BilledCost == ContractedCost == ListCost`
- `ChargeCategory == "Usage"`

A FOCUS validator passing against this data confirms schema and structural
conformance. It does **not** imply coverage of commitment-discount handling,
credits, refunds, taxes, or any other FOCUS charge category — those are out
of scope for this simulator today. Do not treat a green validator run alone
as evidence of full FOCUS feature coverage.

"""

_INTERVAL_USAGE_DTYPE: dict[str, Any] = {
    "resource_id": pl.String,
    "account_id": pl.String,
    "region": pl.String,
    "start_time": pl.Datetime("us", "UTC"),
    "end_time": pl.Datetime("us", "UTC"),
    "service_name": pl.String,
    "service_category": pl.String,
    "service_subcategory": pl.String,
    "resource_type": pl.String,
    "quantity": pl.Float64,
    "rate": pl.Float64,
    "hourly_cost": pl.Float64,
    "consumed_unit": pl.String,
    "pricing_unit": pl.String,
    "sku_meter": pl.String,
    "sku_id": pl.String,
    "sku_price_id": pl.String,
    "sku_details": pl.String,
    "interval_idx": pl.Int64,
}


@dataclass(frozen=True)
class _IntervalUsage:
    """Resolved vendor-neutral FOCUS attributes and hourly cost for one interval.

    Attributes:
        resource_id: Unique identifier of the resource.
        account_id: AWS account ID owning the resource.
        region: AWS region of the resource.
        start_time: Interval start (UTC), equal to the event timestamp.
        end_time: Interval end (UTC), exclusive.
        service_name: FOCUS ``ServiceName`` (vendor-neutral service identity).
        service_category: FOCUS ``ServiceCategory``.
        service_subcategory: FOCUS ``ServiceSubcategory``.
        resource_type: Simulator's internal resource type (e.g. ``ec2``).
        quantity: Real usage quantity for this line item (FOCUS
            ``ConsumedQuantity``/``PricingQuantity`` -- this simulator does
            not distinguish the two).
        rate: Per-unit rate for this line item (FOCUS ``ListUnitPrice``).
            ``hourly_cost == quantity * rate``.
        hourly_cost: Cost for one hour of this line item's usage.
        consumed_unit: FOCUS ``ConsumedUnit``, from the line item's real unit
            translated through :func:`curgen.focus_metadata.focus_unit`
            (for example ``GB-Mo`` becomes ``GB-Months``), not a hardcoded
            ``"Hours"``.
        pricing_unit: FOCUS ``PricingUnit``, same source as ``consumed_unit``.
        sku_meter: Vendor-neutral meter label for ``SkuMeter``.
        sku_id: Stable, vendor-neutral ``SkuId`` derived from the service,
            meter and functionality attributes (region and price excluded).
        sku_price_id: ``SkuPriceId`` derived from ``sku_id`` plus the
            price-list inputs (region, FOCUS unit and exact rate).
        sku_details: Compact JSON ``SkuPriceDetails`` for the price-list entry.
        interval_idx: Position of the source interval in the finalize-time
            ``intervals`` list, threaded through the Polars expansion so each
            hourly row can be traced back to the interval's tags (see
            :mod:`curgen.observers.cur2` for why a resource-id lookup is
            wrong: one resource can carry different tags across intervals).
    """

    resource_id: str
    account_id: str
    region: str
    start_time: datetime
    end_time: datetime
    service_name: str
    service_category: str
    service_subcategory: str
    resource_type: str
    quantity: float
    rate: float
    hourly_cost: float
    consumed_unit: str
    pricing_unit: str
    sku_meter: str
    sku_id: str
    sku_price_id: str
    sku_details: str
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


def _is_functional_attribute(name: str) -> bool:
    """Return whether a product attribute describes functionality, not price.

    ``SkuId`` must stay stable when a price changes, so pricing inputs and
    the region (which belongs in ``SkuPriceId`` instead) are excluded from the
    functionality payload.

    Args:
        name: A ``LineItem.product_attributes`` key.

    Returns:
        ``True`` when the attribute may contribute to ``SkuId``.
    """
    lowered = name.lower()
    if lowered == "region":
        return False
    return not any(fragment in lowered for fragment in _NON_FUNCTIONAL_ATTRIBUTE_FRAGMENTS)


def _canonical_json(payload: Any) -> str:
    """Serialize a payload deterministically for hashing and column output."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


def _stable_sku_id(service_name: str, meter: str, product_attributes: Mapping[str, str]) -> str:
    """Build a stable, vendor-neutral ``SkuId`` for one line-item component.

    The digest covers only the service, the meter and functionality
    attributes, so the same SKU keeps its ID across regions and price changes
    while a genuinely different functionality (instance type, engine, storage
    class, ...) produces a different ID.

    Args:
        service_name: FOCUS ``ServiceName``.
        meter: Vendor-neutral meter label from the line item.
        product_attributes: The line item's product attributes.

    Returns:
        ``"SKU-"`` followed by uppercase hex from a SHA-1 digest.
    """
    functionality = {
        name: value
        for name, value in sorted(product_attributes.items())
        if _is_functional_attribute(name)
    }
    payload = _canonical_json(
        {"service": service_name, "meter": meter, "attributes": functionality}
    )
    digest = hashlib.sha1(payload.encode()).hexdigest()[:_SKU_HASH_LENGTH].upper()
    return f"{_SKU_ID_PREFIX}{digest}"


def _stable_sku_price_id(sku_id: str, region: str, unit: str, rate: Decimal) -> str:
    """Build a stable ``SkuPriceId`` for one price-list entry.

    Region, FOCUS unit and the exact line-item rate are the price-list inputs
    that distinguish one entry from another; the same inputs always hash to
    the same identifier, and a price change yields a new entry.

    Args:
        sku_id: The line item's ``SkuId``.
        region: AWS region code the price applies to.
        unit: The line item's FOCUS unit spelling.
        rate: The exact line-item rate.

    Returns:
        ``"SKUPRICE-"`` followed by uppercase hex from a SHA-1 digest.
    """
    payload = _canonical_json(
        {"sku_id": sku_id, "region": region, "unit": unit, "rate": f"{rate:f}"}
    )
    digest = hashlib.sha1(payload.encode()).hexdigest()[:_SKU_HASH_LENGTH].upper()
    return f"{_SKU_PRICE_ID_PREFIX}{digest}"


#: Functionality attribute -> FOCUS-defined ``SkuPriceDetails`` key.
_SKU_DETAIL_FOCUS_KEYS: dict[str, str] = {
    "instanceType": "InstanceType",
    "storageClass": "StorageClass",
}

#: Functionality attribute -> custom ``x_``-prefixed ``SkuPriceDetails`` key.
_SKU_DETAIL_CUSTOM_KEYS: dict[str, str] = {
    "service": "x_Service",
    "engine": "x_DatabaseEngine",
    "volumeType": "x_VolumeType",
    "multi_az": "x_MultiAZ",
    "region": "x_Region",
    "storage_class": "x_StorageClass",
    "instance_type": "x_InstanceType",
    "loadBalancerType": "x_LoadBalancerType",
    "node_type": "x_NodeType",
    "number_of_nodes": "x_NumberOfNodes",
    "fifo_queue": "x_FifoQueue",
    "fifo_topic": "x_FifoTopic",
    "key_spec": "x_KeySpec",
    "api_type": "x_ApiType",
    "desired_size": "x_DesiredSize",
    "billing_mode": "x_BillingMode",
    "memory_mb": "x_MemoryMb",
    "cpu": "x_Cpu",
    "memory": "x_Memory",
    "spot": "x_Spot",
    "provider": "x_Provider",
    "model": "x_Model",
    "tier": "x_Tier",
}


def _pascal_case(name: str) -> str:
    """Convert an attribute key to PascalCase for an ``x_`` details key."""
    parts = [part for part in name.replace("-", "_").split("_") if part]
    if not parts:
        return "Value"
    return "".join(part[:1].upper() + part[1:] for part in parts)


def _sku_detail_key(name: str) -> str:
    """Map a product attribute name to its ``SkuPriceDetails`` key."""
    focus_key = _SKU_DETAIL_FOCUS_KEYS.get(name)
    if focus_key is not None:
        return focus_key
    custom_key = _SKU_DETAIL_CUSTOM_KEYS.get(name)
    if custom_key is not None:
        return custom_key
    return f"x_{_pascal_case(name)}"


def _sku_price_details(meter: str, product_attributes: Mapping[str, str]) -> str:
    """Build compact JSON ``SkuPriceDetails`` for a line item.

    FOCUS-defined keys are used where they exist (``InstanceType``,
    ``StorageClass``); every other functional attribute becomes an
    ``x_``-prefixed PascalCase key. ``x_Meter`` is always present so the
    column is never null.

    Args:
        meter: Vendor-neutral meter label for the line item.
        product_attributes: The line item's product attributes.

    Returns:
        A compact JSON object string with sorted keys.
    """
    details: dict[str, str] = {"x_Meter": meter}
    # Region is a price-list input captured by ``SkuPriceId``, but it is still
    # a meaningful property of the entry, so include it as ``x_Region``.
    for name, value in sorted(product_attributes.items()):
        details[_sku_detail_key(name)] = str(value)
    return _canonical_json(details)


def _interval_usage_items(
    interval: BillingInterval, pricing_loader: PricingLoader, interval_idx: int
) -> list[_IntervalUsage]:
    """Resolve one FOCUS usage row per decomposed line item for an interval.

    Uses :func:`curgen.expansion.get_interval_focus_metadata` for the
    vendor-neutral descriptive attributes (constant across an interval's line
    items) and :func:`curgen.expansion.get_interval_line_items` for the
    priced side (real quantity/unit/rate per component). By design,
    this only ever reads a :class:`~curgen.pricing.LineItem`'s ``meter``,
    ``unit``, ``quantity``, ``rate`` and vendor-neutral
    ``product_attributes`` -- never its ``usage_type``/``operation``, which
    are AWS/CUR vocabulary that must not leak into FOCUS output.

    Args:
        interval: The closed billing interval to resolve.
        pricing_loader: Loader for AWS pricing data.
        interval_idx: This interval's position in the finalize-time
            ``intervals`` list, threaded through so hourly rows can be traced
            back to the interval's tags after expansion.

    Returns:
        One resolved per-interval usage record per line item, in UTC.
    """
    meta = get_interval_focus_metadata(interval, pricing_loader)
    line_items = get_interval_line_items(interval, pricing_loader)
    start_time = _ensure_utc(interval.start_time)
    end_time = _ensure_utc(interval.end_time)
    items: list[_IntervalUsage] = []
    for item in line_items:
        sku_meter = item.meter
        sku_id = _stable_sku_id(meta.service_name, sku_meter, item.product_attributes)
        unit = focus_unit(item.unit)
        items.append(
            _IntervalUsage(
                resource_id=interval.resource_id,
                account_id=interval.account_id,
                region=interval.region,
                start_time=start_time,
                end_time=end_time,
                service_name=meta.service_name,
                service_category=meta.service_category,
                service_subcategory=meta.service_subcategory,
                resource_type=meta.resource_type,
                quantity=float(item.quantity),
                rate=float(item.rate),
                hourly_cost=float(item.cost),
                consumed_unit=unit,
                pricing_unit=unit,
                sku_meter=sku_meter,
                sku_id=sku_id,
                sku_price_id=_stable_sku_price_id(sku_id, interval.region, unit, item.rate),
                sku_details=_sku_price_details(sku_meter, item.product_attributes),
                interval_idx=interval_idx,
            )
        )
    return items


#: Rows rendered into one pyarrow table at a time. Rendering builds every
#: column of the 65-column schema, so it costs far more per row than the hourly
#: frame it reads; a quarter of a row group keeps that transient small (the
#: same trade-off CUR 2.0 measured -- see :mod:`curgen.observers.cur2`). It
#: divides the row-group size, so the writer still emits full row groups.
_RENDER_CHUNK_ROWS = DEFAULT_ROW_GROUP_SIZE // 4
#: Sorting by ``usage_start`` first lets :func:`curgen.hourly.iter_hourly_windows`
#: emit each window independently and still concatenate into one globally
#: ordered file. The remaining keys make the order total, so ``InvoiceDetailId``
#: and byte-level output are deterministic.
_HOURLY_SORT_KEY = ["usage_start", "resource_id", "service_name", "sku_id", "interval_idx"]
#: Columns of every block of rows handed to rendering, in one order so blocks
#: can be concatenated.
_ROW_COLUMNS = [
    *(name for name in _INTERVAL_USAGE_DTYPE if name not in ("start_time", "end_time")),
    "usage_start",
    "usage_end",
]


def _account_or_none(
    accounts: Mapping[str, ResolvedAccount], account_id: str
) -> ResolvedAccount | None:
    """Return the resolved scenario account, or ``None`` for an unknown ID."""
    return accounts.get(account_id)


def _billing_account_type(
    accounts: Mapping[str, ResolvedAccount], resolved: ResolvedAccount | None
) -> str:
    """Return the readable type of the row's billing account.

    ``BillingAccountId`` is the effective payer, so its type comes from the
    resolved payer: ``"Management Account"`` under consolidated billing and
    ``"Standalone"`` otherwise. Unknown accounts fall back to ``"Standalone"``
    because the pinned column is non-nullable.
    """
    if resolved is None:
        return ACCOUNT_TYPE_STANDALONE
    payer = accounts.get(resolved.payer_id)
    return (payer or resolved).account_type


def _build_focus_table(
    hourly: pl.DataFrame,
    *,
    tags_by_interval: Mapping[int, tuple[tuple[str, str], ...]],
    accounts: Mapping[str, ResolvedAccount],
    resources: Mapping[str, Resource],
    billing_period: tuple[datetime, datetime],
    invoice_id: str,
    row_offset: int = 0,
) -> pa.Table:
    """Assemble one chunk of hourly rows into a pyarrow table.

    Every row's ``EffectiveCost``/``ContractedCost``/
    ``ListCost`` equal ``BilledCost`` and ``ChargeCategory`` is always
    ``"Usage"``, since no commitments/discounts are modeled. With no
    negotiated pricing, the contracted and list unit prices are the same
    line-item rate as ``ListUnitPrice``.

    Args:
        hourly: A (possibly sliced) chunk of the hourly rows produced by
            :func:`curgen.hourly.iter_hourly_windows`. The frame is expected
            to already be sorted; this function does not re-sort it.
        tags_by_interval: Filtered, sorted customer tags keyed by
            ``interval_idx`` -- the interval each row was expanded from, so a
            resource's ``Tags`` reflect what was in force during that
            specific hour rather than the resource's final tags.
        accounts: Resolved scenario accounts keyed by account ID (see
            :func:`curgen.scenario.resolve_accounts`), supplying the billing
            and sub-account IDs, names and types.
        resources: Live world resources keyed by ID. Used to recover
            user-assigned display names; resources that were pruned fall back
            to the ARN resolver in :mod:`curgen.focus_names`.
        billing_period: The calendar month's ``(start, exclusive end)``, the
            same one CUR 2.0 partitions by. Every row in the chunk belongs to
            this period, so the columns are constant rather than re-derived
            from ``usage_start``.
        invoice_id: Deterministic invoice ID for this billing period.
        row_offset: Rows already emitted earlier in this period's file, so
            ``InvoiceDetailId`` keeps counting instead of restarting at 1 for
            each rendered chunk.

    Returns:
        A pyarrow table with exactly the pinned FOCUS v1.4 schema; columns
        this renderer does not populate are null.
    """
    n = hourly.height
    hourly_costs = hourly["hourly_cost"].to_list()
    costs = [Decimal(f"{value:.10f}") for value in hourly_costs]
    quantities = [Decimal(f"{value:.10f}") for value in hourly["quantity"].to_list()]
    rates = [Decimal(f"{value:.10f}") for value in hourly["rate"].to_list()]
    starts = hourly["usage_start"].to_list()
    ends = hourly["usage_end"].to_list()
    interval_idxs = hourly["interval_idx"].to_list()
    account_ids = [str(v) for v in hourly["account_id"].to_list()]
    resolved_accounts = [_account_or_none(accounts, v) for v in account_ids]
    billing_account_ids = [
        resolved.payer_id if resolved is not None else v
        for v, resolved in zip(account_ids, resolved_accounts, strict=True)
    ]
    billing_account_names = [
        resolved.payer_name if resolved is not None else None for resolved in resolved_accounts
    ]
    billing_account_types = [
        _billing_account_type(accounts, resolved) for resolved in resolved_accounts
    ]
    sub_account_names = [
        resolved.name if resolved is not None else None for resolved in resolved_accounts
    ]
    resource_ids = [str(v) for v in hourly["resource_id"].to_list()]
    resource_types = [str(v) for v in hourly["resource_type"].to_list()]
    region_codes = [str(v) for v in hourly["region"].to_list()]
    region_names = [focus_region_name(region) for region in region_codes]
    availability_zones = [
        focus_availability_zone(resource_type, region)
        for resource_type, region in zip(resource_types, region_codes, strict=True)
    ]
    service_names = [str(v) for v in hourly["service_name"].to_list()]
    service_categories = [str(v) for v in hourly["service_category"].to_list()]
    service_subcategories = [str(v) for v in hourly["service_subcategory"].to_list()]
    consumed_units = [str(v) for v in hourly["consumed_unit"].to_list()]
    pricing_units = [str(v) for v in hourly["pricing_unit"].to_list()]
    sku_meters = [str(v) for v in hourly["sku_meter"].to_list()]
    sku_ids = [str(v) for v in hourly["sku_id"].to_list()]
    sku_price_ids = [str(v) for v in hourly["sku_price_id"].to_list()]
    sku_details = [str(v) for v in hourly["sku_details"].to_list()]
    resource_names = [
        resource_display_name(
            resource=resources.get(resource_id),
            resource_id=resource_id,
            resource_type=resource_type,
            tags=dict(tags_by_interval.get(idx, ())),
        )
        for resource_id, resource_type, idx in zip(
            resource_ids, resource_types, interval_idxs, strict=True
        )
    ]
    charge_descriptions = [
        charge_description(
            service_name=service_name,
            meter=sku_meter,
            region_name=region_name,
            resource_name=resource_name,
        )
        for service_name, sku_meter, region_name, resource_name in zip(
            service_names, sku_meters, region_names, resource_names, strict=True
        )
    ]
    # Billing period and invoice are the calendar month the file covers,
    # exactly as in CUR 2.0 (``curgen.billing_periods.calendar_billing_periods``).
    period_start = _ensure_utc(billing_period[0])
    period_end = _ensure_utc(billing_period[1])
    detail_ids = [
        f"{invoice_id}-{ordinal:08d}" for ordinal in range(row_offset + 1, row_offset + n + 1)
    ]

    data: dict[str, Any] = {
        "AvailabilityZone": availability_zones,
        "BilledCost": costs,
        "BillingAccountId": billing_account_ids,
        "BillingAccountName": billing_account_names,
        "BillingAccountType": billing_account_types,
        "BillingCurrency": [_DEFAULT_CURRENCY] * n,
        "BillingPeriodEnd": [period_end] * n,
        "BillingPeriodStart": [period_start] * n,
        "ChargeCategory": [_DEFAULT_CHARGE_CATEGORY] * n,
        "ChargeDescription": charge_descriptions,
        "ChargeFrequency": [_DEFAULT_CHARGE_FREQUENCY] * n,
        "ChargePeriodEnd": ends,
        "ChargePeriodStart": starts,
        "ConsumedQuantity": quantities,
        "ConsumedUnit": consumed_units,
        "ContractedCost": costs,
        "ContractedUnitPrice": rates,
        "EffectiveCost": costs,
        "HostProviderName": [_DEFAULT_HOST_PROVIDER] * n,
        "InvoiceDetailId": detail_ids,
        "InvoiceId": [invoice_id] * n,
        "InvoiceIssuerName": [_DEFAULT_INVOICE_ISSUER] * n,
        "ListCost": costs,
        "ListUnitPrice": rates,
        "PricingCategory": [_DEFAULT_PRICING_CATEGORY] * n,
        "PricingCurrency": [_DEFAULT_CURRENCY] * n,
        "PricingCurrencyContractedUnitPrice": rates,
        "PricingCurrencyEffectiveCost": costs,
        "PricingCurrencyListUnitPrice": rates,
        "PricingQuantity": quantities,
        "PricingUnit": pricing_units,
        "RegionId": region_codes,
        "RegionName": region_names,
        "ResourceId": resource_ids,
        "ResourceName": resource_names,
        "ResourceType": resource_types,
        "ServiceCategory": service_categories,
        "ServiceName": service_names,
        "ServiceProviderName": [_DEFAULT_SERVICE_PROVIDER] * n,
        "ServiceSubcategory": service_subcategories,
        "SkuId": sku_ids,
        "SkuMeter": sku_meters,
        "SkuPriceDetails": sku_details,
        "SkuPriceId": sku_price_ids,
        "SubAccountId": account_ids,
        "SubAccountName": sub_account_names,
        "SubAccountType": [_DEFAULT_SUB_ACCOUNT_TYPE] * n,
        "Tags": [
            json.dumps(dict(tags_by_interval[idx]), sort_keys=True)
            if tags_by_interval.get(idx)
            else None
            for idx in interval_idxs
        ],
    }
    schema = focus_v1_4_schema()
    for field in schema:
        if field.name not in data:
            data[field.name] = pa.nulls(n, type=field.type)
    return pa.Table.from_pydict(data, schema=schema)


def _iter_focus_tables(
    chunks: Iterable[pl.DataFrame],
    *,
    tags_by_interval: Mapping[int, tuple[tuple[str, str], ...]],
    accounts: Mapping[str, ResolvedAccount],
    resources: Mapping[str, Resource],
    billing_period: tuple[datetime, datetime],
    invoice_id: str,
    row_offset: int = 0,
) -> Iterator[pa.Table]:
    """Lazily build one pyarrow table per rendered chunk of hourly rows.

    ``chunks`` is normally :func:`curgen.hourly.rechunk` output, so every
    chunk but the last has exactly the render chunk size. A running row offset
    is threaded through the chunks so ``InvoiceDetailId`` is unique across the
    whole billing period's file. Only one chunk is resident at a time.

    Args:
        chunks: Consecutive, individually sorted blocks of hourly rows.
        tags_by_interval: Filtered, sorted customer tags keyed by
            ``interval_idx``.
        accounts: Resolved scenario accounts keyed by account ID.
        resources: Live world resources keyed by ID.
        billing_period: The calendar month's ``(start, exclusive end)``.
        invoice_id: Deterministic invoice ID for this billing period.
        row_offset: Rows already emitted earlier in this period's file.

    Yields:
        One pyarrow table per chunk, in row order. Yields nothing when there
        are no chunks.
    """
    offset = row_offset
    for chunk in chunks:
        yield _build_focus_table(
            chunk,
            tags_by_interval=tags_by_interval,
            accounts=accounts,
            resources=resources,
            billing_period=billing_period,
            invoice_id=invoice_id,
            row_offset=offset,
        )
        offset += chunk.height


def write_focus_thinness_readme(output_dir: Path) -> Path:
    """Write the D-E thinness caveat statement alongside the FOCUS output.

    Args:
        output_dir: The FOCUS output directory (``<run>/focus``).

    Returns:
        The path of the written README file.
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    path = output_dir / _FOCUS_README_FILENAME
    path.write_text(_FOCUS_THINNESS_README, encoding="utf-8")
    return path


class FocusObserver(Observer):
    """Observer that renders the billing-interval ledger into FOCUS v1.4 Parquet.

    Ledger-driven like :class:`~curgen.observers.cur2.CUR2Observer`: no
    per-event work, all rendering happens in :meth:`finalize` from the
    director's closed, billable intervals. Must never read ``usage_type`` or
    ``operation`` — see :func:`curgen.expansion.get_interval_focus_metadata`.

    Attributes:
        output_dir: Directory where the FOCUS output will be written.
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
        """Initialize the FOCUS observer.

        Args:
            output_dir: Directory where FOCUS Parquet will be written.
            world_state: Reference to the shared WorldState container.
            pricing_loader: Loader for AWS pricing data.
            interval_ledger: The director's interval ledger to render from.
            scenario: The scenario being simulated; supplies the seed, the
                simulation window (and so the billing periods) and the
                account hierarchy.
        """
        super().__init__(output_dir, world_state)
        self.pricing_loader = pricing_loader
        self.interval_ledger = interval_ledger
        self._seed = scenario.seed
        sim_start = _ensure_utc(scenario.simulation.start_date)
        sim_end = sim_start + timedelta(hours=scenario.simulation.duration_hours)
        self._billing_periods = calendar_billing_periods(sim_start, sim_end)
        self._accounts: dict[str, ResolvedAccount] = resolve_accounts(scenario.simulation.accounts)
        # Kept for callers/tests that read the effective payer map directly;
        # derived from the resolver so both views cannot drift apart.
        self._payer_account_ids: dict[str, str] = {
            account_id: resolved.payer_id for account_id, resolved in self._accounts.items()
        }

    def invoice_id(self, period_start: datetime) -> str:
        """Deterministic invoice ID for one billing period, the same one CUR 2.0 uses.

        Args:
            period_start: Start of the billing period (first of the month).

        Returns:
            ``curgen-<seed>-<YYYYMM>``.
        """
        return invoice_id_for(self._seed, period_start)

    def on_state_change(
        self,
        resource: Resource,  # noqa: ARG002 - observer protocol argument
        old_state: ResourceState,  # noqa: ARG002 - observer protocol argument
        new_state: ResourceState,  # noqa: ARG002 - observer protocol argument
        timestamp: datetime,  # noqa: ARG002 - observer protocol argument
    ) -> None:
        """Handle a resource state change event.

        Rendering is ledger-driven and happens at finalize; state changes are
        already reflected in the interval ledger by the director, so this is
        a no-op.
        """

    def on_hour_boundary(
        self,
        hour: int,  # noqa: ARG002 - observer protocol argument
        timestamp: datetime,  # noqa: ARG002 - observer protocol argument
    ) -> None:
        """Handle an hour boundary event.

        No per-hour work is needed: intervals are expanded to hourly rows at
        finalize time from the ledger.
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
        finalize reads tags off each closed interval into the ``Tags``
        column, so this observer needs no per-event bookkeeping of its own.
        """

    def finalize(self) -> None:
        """Render all closed billable intervals, one Parquet file per billing period.

        Expands the ledger's closed intervals into hourly rows (FOCUS always
        stays hourly, even when CUR 2.0 rolls older usage up), decorates them
        with bill/charge/service columns, and writes each calendar month's
        rows, with the full pinned FOCUS v1.4 schema, to
        ``focus/data/BILLING_PERIOD=YYYY-MM/`` plus a manifest under
        ``focus/metadata/BILLING_PERIOD=YYYY-MM/``. A row belongs to the month
        its charge starts in. Every month the run touches gets a file, empty
        or not. The D-E thinness caveat README is written once alongside the
        partitions.
        """
        intervals = [
            interval for interval in self.interval_ledger.closed_intervals if interval.is_billable
        ]
        usage = [
            item
            for idx, interval in enumerate(intervals)
            for item in _interval_usage_items(interval, self.pricing_loader, idx)
        ]
        anchored = anchored_intervals(usage, _INTERVAL_USAGE_DTYPE)
        width = window_width(anchored)

        # Tags come from the interval itself (the tags in force during that
        # interval), never from current world state -- a resource's tags can
        # differ across its own intervals after a modify_tags mutation.
        tags_by_interval: dict[int, tuple[tuple[str, str], ...]] = {
            idx: interval.tags for idx, interval in enumerate(intervals)
        }

        # Build the resource lookup once for the whole render. The live world
        # may no longer hold a resource that billed earlier (a terminated EC2
        # instance is pruned), which is fine: the name resolver falls back to
        # an ARN-derived name where one is genuine and returns null otherwise.
        resources_by_id = self.world_state.resources

        for period in self._billing_periods:
            windows = iter_hourly_windows(
                anchored,
                period[0],
                period[1],
                width,
                row_columns=_ROW_COLUMNS,
                sort_key=_HOURLY_SORT_KEY,
            )
            tables = _iter_focus_tables(
                rechunk(windows, _RENDER_CHUNK_ROWS),
                tags_by_interval=tags_by_interval,
                accounts=self._accounts,
                resources=resources_by_id,
                billing_period=period,
                invoice_id=self.invoice_id(period[0]),
                row_offset=0,
            )
            self._write_period(period, tables)

        write_focus_thinness_readme(self.output_dir / _FOCUS_OUTPUT_DIRNAME)

    def _write_period(self, period: tuple[datetime, datetime], tables: Iterable[pa.Table]) -> None:
        """Write one billing period's data file and manifest.

        Routes through :func:`curgen.parquet_writer.write_batches` so the
        pinned schema (including its timestamp types) is written exactly and
        the benchmarked settings apply. ``tables`` is consumed lazily, so at
        most one rendered chunk is resident at a time.

        Args:
            period: The billing period's ``(start, exclusive end)``.
            tables: Tables with the full pinned FOCUS v1.4 schema, in row
                order. May be empty, in which case a schema-only file and a
                zero-row manifest are written, exactly as CUR 2.0 does.
        """
        focus_dir = self.output_dir / _FOCUS_OUTPUT_DIRNAME
        partition = billing_period_partition(period[0])
        data_path = focus_dir / "data" / partition / _DATA_FILENAME
        schema = focus_v1_4_schema()
        write_batches(tables, data_path, schema=schema, mkdir=True)
        row_count = pq.ParquetFile(data_path).metadata.num_rows

        manifest = {
            "exportName": _EXPORT_NAME,
            "billingPeriod": {
                "start": period[0].strftime(ISO_FORMAT),
                "end": period[1].strftime(ISO_FORMAT),
            },
            "dataFiles": [data_path.relative_to(focus_dir).as_posix()],
            "rowCount": row_count,
            "columns": [{"name": field.name, "type": str(field.type)} for field in schema],
        }
        manifest_path = focus_dir / "metadata" / partition / _MANIFEST_FILENAME
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")
