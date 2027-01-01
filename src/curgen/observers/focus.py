"""FOCUS renderer observer.

Renders the billing-interval ledger into FOCUS-shaped Parquet for one or more
supported spec versions (v1.2, v1.4 and v1.5), using the pinned schemas built
from ``schemas/focus_v1_*_columns.json``. Every requested version is projected
from the same expanded ledger, so asking for more versions adds files, never
different numbers. FOCUS (FinOps Open Cost and Usage Specification) is a
vendor-neutral spec, not a reshuffling of CUR: this renderer must never
read ``usage_type`` or ``operation`` — those are AWS/CUR vocabulary. It gets
its per-interval data from :func:`curgen.expansion.get_interval_focus_metadata`,
a vendor-neutral resolver added alongside the existing CUR one, rather than
from :func:`curgen.expansion.get_interval_cur_metadata` (which returns
CUR-shaped fields including ``usage_type``).

FOCUS thinness: this simulator now models reservations and savings plans, so
the shape it renders depends on whether the run has a commitment ledger. A
commitment-free run still renders the thin shape: every row has
``EffectiveCost == BilledCost == ContractedCost == ListCost`` and
``ChargeCategory == "Usage"``. That is intentional and conformant, not a
shortcut, but it means a green FOCUS validator does not by itself imply full
commitment-discount coverage. :func:`write_focus_thinness_readme` emits an
explicit caveat file alongside the Parquet output so this isn't left for the
data alone to imply.

A run whose commitment ledger holds Reserved Instances or Savings Plans renders
the four charge shapes FOCUS v1.4 asks a commitment-aware data generator for:

* uncovered usage (``ChargeCategory="Usage"``, ``PricingCategory="Standard"``,
  every cost metric equal to the public on-demand cost);
* covered usage (``ChargeCategory="Usage"``, ``PricingCategory="Committed"``,
  ``BilledCost=0``, ``EffectiveCost`` from the allocator, ``ListCost`` still the
  public on-demand cost);
* unused commitment (``ChargeCategory="Usage"``, ``PricingCategory="Committed"``,
  ``CommitmentDiscountStatus="Unused"``, ``BilledCost=0``, ``ListCost=0``,
  ``EffectiveCost`` equal to the amortized fee nobody consumed);
* commitment purchase (``ChargeCategory="Purchase"``, ``ChargeFrequency``
  ``"One-Time"`` or ``"Recurring"``, ``BilledCost`` equal to the cash fee,
  ``EffectiveCost=0`` because the amortization lands on the usage rows).

That split is what makes the three-basis reconciliation hold: ``SUM(BilledCost)``,
``SUM(EffectiveCost)`` and ``SUM(ListCost)`` over this dataset each equal the
corresponding CUR 2.0 total, because both renderers run the same allocator over
the same input rows.

A scenario that declares an EDP or private-pricing discount pays less than the
public rate, and FOCUS models that the way its Discount Handling appendix asks:
as reduced pricing inside the charge itself, never as a separate offsetting
row. A discounted charge's ``BilledCost``, ``ContractedCost`` and
``EffectiveCost`` (and ``ContractedUnitPrice``, when the row prices a unit) are
the after-discount amounts, while ``ListCost`` and ``ListUnitPrice`` stay at the
public price, so ``ListCost - BilledCost`` is the saving. CUR 2.0 keeps the
gross unblended cost and adds the discount as its own negative line item, so
per-row ``BilledCost`` is not comparable between the renderers even though
``SUM(BilledCost)`` and ``SUM(EffectiveCost)`` still reconcile.
:mod:`curgen.discounts` resolves the rate;
:meth:`FocusObserver.__init__` resolves it once, so both renderers agree.

Feeding that allocator without letting AWS/CUR vocabulary into FOCUS is the job
of :mod:`curgen.commitments.adapter`. That module is the only place
``usage_type``/``operation`` are read while building allocation input; this
module consumes only its vendor-neutral output, the
:class:`~curgen.commitments.records.AllocatedUsageRow` values the allocator
returns.

v1.2 is the one version written as AWS's own export table rather than the plain
specification, and the one exception to the vocabulary rule: its ``SkuMeter``,
``x_Operation`` and ``x_ServiceCode`` columns hold AWS values carried in
internal columns no other version selects. :mod:`curgen.focus_aws` owns that
table.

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

from curgen.adjustments import (
    AWS_BILLING_ENTITY,
    AdjustmentCategory,
    AdjustmentRecord,
    BaseCostAccumulator,
    compute_adjustments,
    initial_state,
    resolve_adjustments,
    validate_refund_resources,
)
from curgen.billing_interval import BillingInterval, IntervalLedger, capacity_reservation_arn
from curgen.billing_periods import (
    ISO_FORMAT,
    billing_period_partition,
    calendar_billing_periods,
    invoice_id_for,
)
from curgen.commitments.adapter import (
    IntervalLineItem,
    aws_operation,
    aws_usage_type,
    build_interval_line_items,
    build_window_usage_rows,
    commitment_usage_type,
    resolve_ri_on_demand_rates,
    usage_join_key,
)
from curgen.commitments.engine import WindowAllocationResult, allocate_window
from curgen.commitments.models import (
    DYNAMODB_CAPACITY_UNITS,
    Commitment,
    CommitmentFamily,
    CommitmentLedger,
    CommitmentTerm,
    ReservedInstanceCommitment,
    SavingsPlanCommitment,
    SavingsPlanOfferingType,
)
from curgen.commitments.normalization import unit_normalization_factor
from curgen.commitments.pricing import CommitmentPricingProvider
from curgen.commitments.records import (
    AllocatedUsageRow,
    CommitmentFeeRow,
    RIHourTally,
)
from curgen.commitments.ri_allocator import PeriodRIAccumulator, product_code_for_service
from curgen.discounts import (
    DISCOUNT_EXEMPT_LINE_ITEM_TYPES,
    DiscountPolicy,
    resolve_discount,
)
from curgen.edge_geography import focus_region
from curgen.exact_sum import exact_sum
from curgen.expansion import (
    get_interval_focus_metadata,
    get_interval_line_items,
)
from curgen.focus_aws import (
    AWS_FOCUS_VERSION,
    CARRIER_FIELDS,
    DISCOUNT_AMOUNT,
    OPERATION,
    PLAN_AMOUNT,
    PLAN_HOURS,
    SERVICE_CODE,
    USAGE_TYPE,
    to_aws_table,
)
from curgen.focus_files import FOCUS_DIRNAME, focus_filename, manifest_filename
from curgen.focus_metadata import (
    SAVINGS_PLAN_GLOBAL_REGION,
    FocusServiceInfo,
    focus_availability_zone,
    focus_region_name,
    focus_service_info,
    focus_unit,
)
from curgen.focus_names import charge_description, resource_display_name
from curgen.focus_split import FocusSplitAllocator, HourWeight
from curgen.hourly import (
    anchored_intervals,
    iter_day_aligned_windows,
    iter_hourly_windows,
    rechunk,
    window_width,
)
from curgen.marketplace import (
    MARKETPLACE_BILLING_ENTITY,
    MARKETPLACE_SERVICE,
    MarketplaceCharge,
    MarketplacePricing,
    MarketplaceSubscription,
    marketplace_charges,
    resolve_marketplace_subscriptions,
)
from curgen.observers.base import Observer
from curgen.parallel import ordered_map, resolve_jobs
from curgen.parquet_writer import (
    DEFAULT_ROW_GROUP_SIZE,
    ParquetTarget,
    ParquetWriteSettings,
    settings_for_compression,
    write_batches_many,
)
from curgen.scenario import ACCOUNT_TYPE_STANDALONE, normalize_focus_versions, resolve_accounts
from curgen.schemas import SUPPORTED_FOCUS_VERSIONS, focus_schema
from curgen.service_names import pricing_service_for_resource_type
from curgen.split_hosts import build_split_context
from curgen.support import (
    SUPPORT_USAGE_TYPE,
    SupportCharge,
    SupportPolicy,
    compute_period_support,
    credit_total_for_period,
    resolve_support,
)
from curgen.usage_tiers import apply_usage_tiers
from curgen.usage_types import reservation_operation

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Mapping, Sequence

    from curgen.models import Resource, ResourceState
    from curgen.pricing import LineItem, PricingLoader
    from curgen.scenario import ResolvedAccount, ScenarioConfig
    from curgen.world import WorldState

_FOCUS_OUTPUT_DIRNAME = FOCUS_DIRNAME
#: FOCUS calls this the export name: it prefixes data files and manifests.
_EXPORT_NAME = "curgen-focus"
_FOCUS_README_FILENAME = "README.md"
#: The spec version the renderer always builds first. Each requested version is
#: projected from this one table, so it has to be the version with every column:
#: ``AllocatedServiceName`` only exists from v1.5.
_RENDER_BASE_VERSION = SUPPORTED_FOCUS_VERSIONS[-1]
#: Versions whose ``SkuPriceDetails`` may carry the FOCUS AI model properties.
_AI_MODEL_VERSIONS = frozenset({"1.5"})
_DEFAULT_CURRENCY = "USD"
_DEFAULT_CHARGE_CATEGORY = "Usage"
_DEFAULT_CHARGE_FREQUENCY = "Usage-Based"
_DEFAULT_INVOICE_ISSUER = "Amazon Web Services, Inc."
_DEFAULT_SERVICE_PROVIDER = "AWS"
#: FOCUS splits provider identity into the service provider that sells the
#: service and the host provider whose infrastructure runs it. Every simulated
#: service is AWS-hosted, so both columns carry the same canonical name.
_DEFAULT_HOST_PROVIDER = _DEFAULT_SERVICE_PROVIDER
#: FOCUS ``PricingCategory`` for on-demand list pricing.
_DEFAULT_PRICING_CATEGORY = "Standard"
#: FOCUS ``PricingCategory`` for Spot pricing (the published market price).
_PRICING_CATEGORY_DYNAMIC = "Dynamic"
#: FOCUS ``SubAccountType`` display value. CURGen's sub accounts are AWS
#: accounts, not projects or folders, so one consistent label is correct.
_DEFAULT_SUB_ACCOUNT_TYPE = "Account"

#: FOCUS charge shapes a commitment-aware run renders (see the module docstring).
_CHARGE_CATEGORY_USAGE = "Usage"
_CHARGE_CATEGORY_PURCHASE = "Purchase"
#: The charge categories the three adjustment kinds render as.
_CHARGE_CATEGORY_CREDIT = "Credit"
_CHARGE_CATEGORY_ADJUSTMENT = "Adjustment"
_CHARGE_CATEGORY_TAX = "Tax"
_ADJUSTMENT_CHARGE_CATEGORY: dict[AdjustmentCategory, str] = {
    AdjustmentCategory.CREDIT: _CHARGE_CATEGORY_CREDIT,
    AdjustmentCategory.REFUND: _CHARGE_CATEGORY_ADJUSTMENT,
    AdjustmentCategory.TAX: _CHARGE_CATEGORY_TAX,
}
_FREQUENCY_USAGE_BASED = "Usage-Based"
_FREQUENCY_ONE_TIME = "One-Time"
_FREQUENCY_RECURRING = "Recurring"
_PRICING_CATEGORY_COMMITTED = "Committed"
_STATUS_USED = "Used"
_STATUS_UNUSED = "Unused"

#: ``ResourceType`` of a row a capacity reservation itself is charged for.
_CAPACITY_RESERVATION_TYPE = "capacity_reservation"

#: ``CommitmentDiscountCategory`` values: a reservation discounts a usage
#: quantity, a savings plan discounts spend.
_DISCOUNT_CATEGORY_USAGE = "Usage"
_DISCOUNT_CATEGORY_SPEND = "Spend"
#: ``CommitmentDiscountUnit`` values, one per discount category. A commitment
#: keeps its unit across every row it appears on (FOCUS C-008-M).
_UNIT_NORMALIZED = "Normalized Units"
_UNIT_SPEND = _DEFAULT_CURRENCY

#: Commitment row types that are upfront cash purchases: billed, but never
#: credit-eligible, unlike usage and recurring-fee rows.
_UPFRONT_FEE_LINE_ITEM_TYPES = frozenset({"Fee", "SavingsPlanUpfrontFee"})

#: ``CommitmentDiscountType`` labels, as AWS names the products.
_TYPE_RESERVED_INSTANCE = "Reserved Instance"
_TYPE_COMPUTE_SAVINGS_PLAN = "Compute Savings Plan"
_TYPE_EC2_INSTANCE_SAVINGS_PLAN = "EC2 Instance Savings Plan"

#: FOCUS identity for Savings Plan charges. Amazon publishes savings plans as
#: their own offering, so the plans' purchase and unused rows carry this
#: identity rather than the covered service's.
_SAVINGS_PLAN_SERVICE = FocusServiceInfo("AWS Savings Plans", "Compute", "Other (Compute)")
#: ``SkuMeter`` labels for the two commitment families' non-usage charges.
_METER_RESERVED_INSTANCE = "Reserved Instance"
_METER_SAVINGS_PLAN = "Savings Plan"
_METER_MARKETPLACE_USAGE = "Software Usage"
_METER_MARKETPLACE_SUBSCRIPTION = "Software Subscription"
_MARKETPLACE_SERVICE_CATEGORY = "Other"
_MARKETPLACE_SERVICE_SUBCATEGORY = "Other (Other)"
#: AWS Support plan fees are monthly charges billed in `Months`.
_METER_SUPPORT = "Support"
_SUPPORT_OPERATION = "Support"
_SUPPORT_PRICING_UNIT = "Months"

#: Service key a savings plan's own charges are discounted under.
#:
#: A plan spans services, so no per-service override can describe the plan's own
#: fee and it takes the scenario's default rate. The value is deliberately not a
#: :data:`curgen.discounts.DISCOUNTABLE_SERVICES` key, so it can never be
#: overridden by accident; CUR 2.0's fee rows get the same result through their
#: own ``savingsplans`` service value. Marketplace charges use
#: :data:`curgen.marketplace.MARKETPLACE_SERVICE`, which is likewise not a
#: service key, so only ``include_marketplace`` can discount them.
_SAVINGS_PLAN_DISCOUNT_SERVICE = "savings_plan"

#: Line-item types a discount never touches, shared with the other renderers:
#: a Savings Plan's covered-usage row and the negation cancelling it already
#: reconcile to nothing (see :data:`curgen.discounts.DISCOUNT_EXEMPT_LINE_ITEM_TYPES`).
_DISCOUNT_EXEMPT_LINE_ITEM_TYPES = DISCOUNT_EXEMPT_LINE_ITEM_TYPES

#: The cost columns a discount moves on the charge row. FOCUS represents a
#: negotiated discount as reduced pricing reflected directly in the charge it
#: pertains to (spec appendix, Discount Handling), so ``BilledCost``,
#: ``ContractedCost`` and ``EffectiveCost`` all carry the after-discount amount;
#: only ``ListCost`` and ``ListUnitPrice`` stay at the public list price.
_DISCOUNTED_COST_COLUMNS = (
    "BilledCost",
    "ContractedCost",
    "EffectiveCost",
    "PricingCurrencyEffectiveCost",
)

#: The unit-price columns a discount lowers. FOCUS's ``ContractedUnitPrice`` is
#: inclusive of negotiated discounts, unlike ``ListUnitPrice``.
_CONTRACTED_UNIT_PRICE_COLUMNS = (
    "ContractedUnitPrice",
    "PricingCurrencyContractedUnitPrice",
)

#: ``decimal128(20, 10)`` is the pinned FOCUS money type, so every emitted cost
#: and quantity is quantized to ten decimal places -- the same rounding
#: boundary the on-demand path applies through ``Decimal(f"{value:.10f}")``.
_MONEY_QUANTUM = Decimal("0.0000000001")
_ZERO_COST = Decimal("0")
#: Hours in one hourly Savings Plan charge, for AWS's FOCUS 1.2 table.
_ONE_HOUR = Decimal("1")

#: Window floor for the commitment path. ``window_width`` sizes a window from
#: the usage density, and an idle month has no usage to size from: the shared
#: helper then returns one hour, which would allocate a month of idle
#: commitments in 700+ window calls. One window per day bounds that, and it
#: never widens a window that already has usage to size from.
_COMMITMENT_IDLE_WINDOW = timedelta(hours=24)

#: FOCUS cost and quantity columns whose values are sums over time. Every other
#: column is an identity attribute and is kept in the daily group key, unit
#: prices included: a mid-day price change then stays two rows for that day,
#: each still satisfying ``cost == quantity * unit price``.
_ADDITIVE_COLUMNS: frozenset[str] = frozenset(
    {
        "BilledCost",
        "CommitmentDiscountQuantity",
        "ConsumedQuantity",
        "ContractedCost",
        "EffectiveCost",
        "ListCost",
        "PricingCurrencyEffectiveCost",
        "PricingQuantity",
    }
)
#: The internal columns that are sums too.
_ADDITIVE_CARRIERS: frozenset[str] = frozenset({DISCOUNT_AMOUNT, PLAN_AMOUNT, PLAN_HOURS})

#: The longest charge period a daily rollup merges. A one-hour row is exactly
#: what the hourly renderer emits for usage, unused commitment and hourly
#: recurring fees; longer rows (a monthly reservation fee) and one-off charges
#: pass through untouched.
_ROLLUP_PERIOD = timedelta(hours=1)

#: FOCUS row granularities the observer accepts.
_FOCUS_GRANULARITIES = ("hourly", "daily")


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
# FOCUS {versions} output — thinness caveat

This dataset is a **thin but conformant** FOCUS {versions} projection. CURGen does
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

#: The four charge shapes a commitment-aware run renders, shared by the
#: commitment caveat with and without a negotiated discount.
_FOCUS_COMMITMENT_SHAPES = """\
- `Usage` rows are either uncovered (`PricingCategory == "Standard"`, every cost
  metric equal to the public on-demand cost) or committed
  (`PricingCategory == "Committed"`, `CommitmentDiscountStatus == "Used"` with
  `BilledCost == 0`, or `CommitmentDiscountStatus == "Unused"` with
  `BilledCost == 0` and `ListCost == 0`).
- `Purchase` rows carry the commitment's cash fee
  (`ChargeFrequency == "One-Time"` for an upfront payment,
  `"Recurring"` for the monthly reservation or hourly plan fee) with
  `EffectiveCost == 0`, because the prepaid amount is amortized onto the usage
  rows that consumed it.
- `ListCost` stays the public on-demand cost of the usage a commitment covered,
  so `ListCost - EffectiveCost` is the saving the commitment delivered.
"""

_FOCUS_COMMITMENT_README = (
    """\
# FOCUS {versions} output — commitment-aware caveat

This dataset is a **conformant** FOCUS {versions} projection. CURGen models AWS
Reserved Instances and Savings Plans, so `ChargeCategory` carries two values and
the cost metrics deliberately diverge:

"""
    + _FOCUS_COMMITMENT_SHAPES
    + """
Across a billing period, `SUM(BilledCost)` equals the invoiced cash,
`SUM(EffectiveCost)` equals the amortized cost, and `SUM(ListCost)` equals the
public on-demand cost — the same three totals CUR 2.0 reports.

Still **out of scope**, and therefore absent from this dataset: credits, refunds,
taxes, billing corrections, and split cost allocation. This run declares no
negotiated discount, so no charge is priced below the agreed list rate; a
scenario that declares one gets the discounted caveat instead. `ChargeClass` is
null because no correction rows exist. A FOCUS validator passing against this
data confirms schema, structural and commitment-discount conformance; it does
not imply coverage of those remaining features.
"""
)

#: What a negotiated discount adds to a run, shared by the two discounted caveats.
_FOCUS_DISCOUNT_SHAPES = """\
- A discounted charge bills the reduced amount. `BilledCost`, `ContractedCost` and
  `EffectiveCost` are each the public amount net of the rate, and
  `ContractedUnitPrice` (when the row prices a unit) is the net unit price.
- `ListCost` and `ListUnitPrice` stay the public on-demand amounts, so
  `ListCost - BilledCost` is the saving the discount delivered.
- A charge that bills nothing (usage a commitment covered) still bills nothing and
  carries its amortized `EffectiveCost`; a commitment purchase carries the net
  fee. Every charge shape follows the same rule, so no `Credit` row is emitted --
  FOCUS represents a discount as reduced pricing, not as an offsetting charge.
"""

_FOCUS_DISCOUNT_README = (
    """\
# FOCUS {versions} output — discounted caveat

This dataset is a **conformant** FOCUS {versions} projection of a scenario that
declares a negotiated discount. CURGen does not model reservations, savings
plans or amortized prepaid commitments in this run, but an EDP or privately
negotiated rate lowers what is paid below AWS's public on-demand price, so the
cost metrics deliberately diverge:

"""
    + _FOCUS_DISCOUNT_SHAPES
    + """
Across a billing period, `SUM(BilledCost)` equals the cash invoiced after the
discount; with no commitment modelled `SUM(EffectiveCost)` equals it too, and
`SUM(ListCost)` stays the public on-demand cost. Each total matches CUR 2.0's,
even though CUR 2.0 keeps the gross unblended cost and adds an `EdpDiscount` /
`PrivateRateDiscount` line item, so compare totals rather than per-row
`BilledCost` with `line_item_unblended_cost`.

Still **out of scope**, and therefore absent from this dataset: refunds, taxes,
billing corrections, and split cost allocation. `ChargeClass` is null because
no correction rows exist. A FOCUS validator passing against this data confirms
schema and structural conformance; it does not imply coverage of those
remaining features.
"""
)

_FOCUS_COMMITMENT_DISCOUNT_README = (
    """\
# FOCUS {versions} output — commitment-aware and discounted caveat

This dataset is a **conformant** FOCUS {versions} projection of a scenario that
models both AWS Reserved Instances or Savings Plans and a negotiated discount,
so `ChargeCategory` carries two values and the cost metrics deliberately
diverge:

"""
    + _FOCUS_COMMITMENT_SHAPES
    + _FOCUS_DISCOUNT_SHAPES
    + """
Across a billing period, `SUM(BilledCost)` equals the cash invoiced after the
discount, `SUM(EffectiveCost)` equals the amortized cost after it, and
`SUM(ListCost)` equals the public on-demand cost. Each total matches CUR 2.0's,
even though CUR 2.0 keeps the gross unblended cost and adds an `EdpDiscount` /
`PrivateRateDiscount` line item, so compare totals rather than per-row
`BilledCost` with `line_item_unblended_cost`.

Still **out of scope**, and therefore absent from this dataset: refunds, taxes,
billing corrections, and split cost allocation. `ChargeClass` is null because
no correction rows exist. A FOCUS validator passing against this data confirms
schema, structural and commitment-discount conformance; it does not imply
coverage of those remaining features.
"""
)

_INTERVAL_USAGE_DTYPE: dict[str, Any] = {
    "resource_id": pl.String,
    "account_id": pl.String,
    "region": pl.String,
    "availability_zone_pin": pl.String,
    "start_time": pl.Datetime("us", "UTC"),
    "end_time": pl.Datetime("us", "UTC"),
    "service_name": pl.String,
    "service_category": pl.String,
    "service_subcategory": pl.String,
    "resource_type": pl.String,
    "product_code": pl.String,
    "quantity": pl.Float64,
    "rate": pl.Float64,
    "hourly_cost": pl.Float64,
    "list_rate": pl.Float64,
    "list_cost": pl.Float64,
    "consumed_unit": pl.String,
    "pricing_unit": pl.String,
    "sku_meter": pl.String,
    "sku_id": pl.String,
    "sku_price_id": pl.String,
    "sku_details": pl.String,
    "pricing_quantity": pl.String,
    "pricing_rate": pl.String,
    "list_pricing_rate": pl.String,
    "x_operation": pl.String,
    "x_usage_type": pl.String,
    "interval_idx": pl.Int64,
    "is_spot": pl.Boolean,
    "capacity_reservation_id": pl.String,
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
        product_code: The CUR product code the interval bills under. It never
            reaches a FOCUS column; the adjustment calculation keys charges by
            it, so all three renderers agree on what a tax entry taxes.
        quantity: Real usage quantity for this line item (FOCUS
            ``ConsumedQuantity``; this simulator does not distinguish consumed
            and pricing quantities before pricing blocks).
        rate: Per-unit billed rate for this line item (FOCUS
            ``ContractedUnitPrice`` before a pricing block). ``hourly_cost ==
            quantity * rate``. For EC2 Spot this is the Spot rate.
        hourly_cost: Cost for one hour of this line item's usage at the billed
            rate.
        list_rate: Per-unit public On-Demand rate for this line item (FOCUS
            ``ListUnitPrice`` before a pricing block). Equal to :attr:`rate`
            except on EC2 Spot rows, where the line item carries the on-demand
            rate the Spot rate was discounted from.
        list_cost: Cost for one hour of this line item's usage at the public
            On-Demand rate.
        consumed_unit: FOCUS ``ConsumedUnit``, from the line item's real unit
            translated through :func:`curgen.focus_metadata.focus_unit`
            (for example ``GB-Mo`` becomes ``GB-Months``), not a hardcoded
            ``"Hours"``.
        pricing_unit: FOCUS ``PricingUnit``: the consumed unit, or the unit
            prefixed with the line item's pricing block when it prices in
            blocks (``Tokens`` becomes ``1000000 Tokens`` on Bedrock rows).
        sku_meter: Vendor-neutral meter label for ``SkuMeter``.
        sku_id: Stable, vendor-neutral ``SkuId`` derived from the service,
            meter and functionality attributes (region and price excluded).
        sku_price_id: ``SkuPriceId`` derived from ``sku_id`` plus the
            price-list inputs (region, FOCUS pricing unit and exact price-block
            rate).
        sku_details: Compact JSON ``SkuPriceDetails`` for the price-list entry.
        pricing_quantity: Exact decimal string of ``quantity / pricing_block``
            when the line item prices in blocks; empty when the FOCUS pricing
            quantity equals the consumed quantity.
        pricing_rate: Exact decimal string of ``rate * pricing_block`` when the
            line item prices in blocks, computed in Decimal before any rounding
            or float conversion; empty when the pricing rate equals ``rate``.
        list_pricing_rate: Exact decimal string of
            ``list_rate * pricing_block`` when the line item prices in blocks;
            empty when the list pricing rate equals ``list_rate``.
        x_operation: The AWS operation behind the line item. It only ever reaches
            the ``x_Operation`` column of the AWS-shaped FOCUS 1.2 table.
        x_usage_type: The AWS usage type for ``SkuMeter`` in FOCUS 1.2 only.
        interval_idx: Position of the source interval in the finalize-time
            ``intervals`` list, threaded through the Polars expansion so each
            hourly row can be traced back to the interval's tags (see
            :mod:`curgen.observers.cur2` for why a resource-id lookup is
            wrong: one resource can carry different tags across intervals).
        availability_zone_pin: The scenario-pinned Availability Zone, or
            ``None`` when the zone is derived from the resource ID via
            :func:`curgen.zones.resolve_availability_zone`.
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
    product_code: str
    quantity: float
    rate: float
    hourly_cost: float
    list_rate: float
    list_cost: float
    consumed_unit: str
    pricing_unit: str
    sku_meter: str
    sku_id: str
    sku_price_id: str
    sku_details: str
    pricing_quantity: str
    pricing_rate: str
    list_pricing_rate: str
    x_operation: str
    x_usage_type: str
    interval_idx: int
    availability_zone_pin: str | None = None
    is_spot: bool = False
    capacity_reservation_id: str | None = None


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
    "table_class": "x_TableClass",
    "memory_mb": "x_MemoryMb",
    "cpu": "x_Cpu",
    "memory": "x_Memory",
    "spot": "x_Spot",
    "provider": "x_Provider",
    "model": "x_Model",
    "tier": "x_Tier",
}

#: FOCUS 1.5 AI model billing keys in ``SkuPriceDetails``. FOCUS 1.4 does not
#: define them and requires non-FOCUS keys to start with ``"x_"``, so the 1.4
#: projection drops them while 1.5 carries them.
_FOCUS_AI_MODEL_PROPERTIES: frozenset[str] = frozenset(
    {
        "TokenDirection",
        "TokenCacheAction",
        "ModelDeveloper",
        "ModelFamily",
        "ModelId",
        "ModelVersion",
    }
)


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


def _sku_price_details(
    meter: str,
    product_attributes: Mapping[str, str],
    focus_properties: Mapping[str, str] | None = None,
) -> str:
    """Build compact JSON ``SkuPriceDetails`` for a line item.

    FOCUS-defined keys are used where they exist (``InstanceType``,
    ``StorageClass``); every other functional attribute becomes an
    ``x_``-prefixed PascalCase key. Line items may also carry FOCUS-defined
    properties directly (the AI model billing keys on Bedrock rows), which are
    emitted unchanged. ``x_Meter`` is always present so the column is never
    null.

    Args:
        meter: Vendor-neutral meter label for the line item.
        product_attributes: The line item's product attributes.
        focus_properties: FOCUS-defined properties to merge verbatim, if any.

    Returns:
        A compact JSON object string with sorted keys.
    """
    details: dict[str, str] = {"x_Meter": meter}
    # Region is a price-list input captured by ``SkuPriceId``, but it is still
    # a meaningful property of the entry, so include it as ``x_Region``.
    for name, value in sorted(product_attributes.items()):
        details[_sku_detail_key(name)] = str(value)
    if focus_properties:
        for name, value in sorted(focus_properties.items()):
            details[name] = str(value)
    return _canonical_json(details)


def _repeats_reserved_capacity(interval: BillingInterval, item: LineItem) -> bool:
    """Report whether a line item is the $0 total of what a capacity reservation holds.

    FOCUS has a status for capacity used and for capacity unused, and none for their
    sum, so the total is left out: its hours are already on those rows.
    """
    return (
        interval.resource_type == _CAPACITY_RESERVATION_TYPE
        and item.product_attributes.get("capacity_status") == "Reserved"
    )


def _capacity_reservation_status(resource_id: str, reservation_id: str | None) -> str | None:
    """Return ``CapacityReservationStatus``: a reservation's own rows are unused capacity."""
    if reservation_id is None:
        return None
    return _STATUS_UNUSED if resource_id == reservation_id else _STATUS_USED


def _interval_usage_items(
    interval: BillingInterval, pricing_loader: PricingLoader, interval_idx: int
) -> list[_IntervalUsage]:
    """Resolve one FOCUS usage row per decomposed line item for an interval.

    Uses :func:`curgen.expansion.get_interval_focus_metadata` for the
    vendor-neutral descriptive attributes (constant across an interval's line
    items) and :func:`curgen.expansion.get_interval_line_items` for the
    priced side (real quantity/unit/rate per component). By design,
    this only ever reads a :class:`~curgen.pricing.LineItem`'s ``meter``,
    ``unit``, ``quantity``, ``rate``, ``pricing_block``, ``focus_properties``
    and vendor-neutral ``product_attributes``. The adapter supplies the operation
    and usage type separately, for AWS's FOCUS 1.2 table and for the edge geography
    of a CloudFront row.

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
    reservation = capacity_reservation_arn(interval)
    for item in line_items:
        if _repeats_reserved_capacity(interval, item):
            continue
        x_usage_type = aws_usage_type(item)
        region = focus_region(meta.product_code, x_usage_type, interval.region)[0] or ""
        sku_meter = item.meter
        sku_id = _stable_sku_id(meta.service_name, sku_meter, item.product_attributes)
        unit = focus_unit(item.unit)
        list_pricing_rate = ""
        if item.pricing_block == 1:
            pricing_unit = unit
            pricing_quantity = ""
            pricing_rate = ""
            sku_price_rate = item.rate
        else:
            block = Decimal(item.pricing_block)
            pricing_unit = f"{item.pricing_block} {unit}"
            pricing_quantity = format(item.quantity / block, "f")
            sku_price_rate = item.rate * block
            pricing_rate = format(sku_price_rate, "f")
            list_pricing_rate = format(item.on_demand_rate * block, "f")
        items.append(
            _IntervalUsage(
                resource_id=interval.billed_resource_id,
                account_id=interval.account_id,
                region=region,
                start_time=start_time,
                end_time=end_time,
                service_name=meta.service_name,
                service_category=meta.service_category,
                service_subcategory=meta.service_subcategory,
                resource_type=meta.resource_type,
                product_code=meta.product_code,
                quantity=float(item.quantity),
                rate=float(item.rate),
                hourly_cost=float(item.cost),
                list_rate=float(item.on_demand_rate),
                list_cost=float(item.public_on_demand_cost),
                consumed_unit=unit,
                pricing_unit=pricing_unit,
                sku_meter=sku_meter,
                sku_id=sku_id,
                sku_price_id=_stable_sku_price_id(sku_id, region, pricing_unit, sku_price_rate),
                sku_details=_sku_price_details(
                    sku_meter, item.product_attributes, item.focus_properties
                ),
                pricing_quantity=pricing_quantity,
                pricing_rate=pricing_rate,
                list_pricing_rate=list_pricing_rate,
                x_operation=aws_operation(item),
                x_usage_type=x_usage_type,
                interval_idx=interval_idx,
                availability_zone_pin=interval.availability_zone,
                is_spot=(
                    meta.product_code == "AmazonEC2"
                    and item.product_attributes.get("spot") == "True"
                ),
                capacity_reservation_id=reservation,
            )
        )
    return items


#: Rows rendered into one pyarrow table at a time. Rendering builds every
#: column of the 65-column schema, so it costs far more per row than the hourly
#: frame it reads; a quarter of a row group keeps that transient small (the
#: same trade-off CUR 2.0 measured -- see :mod:`curgen.observers.cur2`). It
#: divides the row-group size, so the writer still emits full row groups.
_RENDER_CHUNK_ROWS = DEFAULT_ROW_GROUP_SIZE // 4
#: Longest window rendered at once when host charges are split. A split window's
#: workloads are held while it renders, so a day bounds them, as in CUR 2.0.
_SPLIT_WINDOW_WIDTH = timedelta(hours=24)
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


def _discount_fraction(
    policy: DiscountPolicy | None, service: str, *, marketplace: bool = False
) -> Decimal:
    """Return the fraction a charge is discounted by, as an exact ``Decimal``.

    Args:
        policy: The scenario's resolved discount, or ``None`` when it declares none.
        service: The charge's ``service`` value -- for a Marketplace or savings plan
            charge, one of the sentinels that deliberately matches no override.
        marketplace: Whether the charge is an AWS Marketplace one.

    Returns:
        The fraction to take off the public amount: ``0`` for a run with no
        discount and for a Marketplace charge the scenario leaves out, otherwise
        the declared rate. ``DiscountPolicy`` carries rates as floats, so the
        value is converted through ``str`` to keep the arithmetic exact at the
        pinned ten-decimal cost scale.
    """
    if policy is None:
        return _ZERO_COST
    return Decimal(str(policy.rate_for(service, marketplace=marketplace)))


def _apply_discount(values: dict[str, Any], fraction: Decimal) -> None:
    """Move one charge row's costs to the reduced price, in place.

    FOCUS represents a negotiated discount as reduced pricing inside the charge
    it pertains to, so ``BilledCost``, ``ContractedCost`` and ``EffectiveCost``
    all carry the after-discount amount and ``ContractedUnitPrice`` is the net
    unit price. ``ListCost`` and ``ListUnitPrice`` keep the public list price, so
    ``ListCost - BilledCost`` is the saving the discount delivered -- the same
    relationship CUR 2.0 shows between its unblended-cost total and the net
    columns its discount line item produces.

    Args:
        values: The charge row's FOCUS column dict, mutated in place.
        fraction: The discount as a fraction of the public amount, ``0 < f < 1``.
    """
    factor = 1 - fraction
    gross = values.get("BilledCost")
    for column in _DISCOUNTED_COST_COLUMNS:
        value = values.get(column)
        if value is not None:
            values[column] = _quantize(value * factor)
    for column in _CONTRACTED_UNIT_PRICE_COLUMNS:
        value = values.get(column)
        if value is not None:
            values[column] = _quantize(value * factor)
    if gross:
        values[DISCOUNT_AMOUNT] = values["BilledCost"] - gross


def _discounted(
    values: dict[str, Any],
    policy: DiscountPolicy | None,
    *,
    service: str,
    marketplace: bool = False,
) -> dict[str, Any]:
    """Return one charge row with the scenario's discount applied, if any.

    The rate is looked up per row, so a per-service override and the
    ``include_marketplace`` opt-in apply to exactly the rows they name. Nothing
    here draws on randomness, so declaring a discount never shifts a row.

    Args:
        values: The charge row's FOCUS column dict, mutated in place.
        policy: The scenario's resolved discount, or ``None``.
        service: The charge's ``service`` value, for the per-service override.
        marketplace: Whether the charge is an AWS Marketplace one.

    Returns:
        The same row dict, discounted when a rate applies to it.
    """
    fraction = _discount_fraction(policy, service, marketplace=marketplace)
    if fraction > _ZERO_COST:
        _apply_discount(values, fraction)
    return values


def _render_schema() -> pa.Schema:
    """Return the schema of every rendered table: the base version plus carriers."""
    return pa.schema([*focus_schema(_RENDER_BASE_VERSION), *CARRIER_FIELDS])


#: Position of a row's line item in the anchored frame, which is also its row in the
#: table :func:`_render_line_items` returns.
_ITEM_INDEX = "item_idx"

#: FOCUS columns copied unchanged from the hourly frame.
_COPIED_COLUMNS: dict[str, str] = {
    "CapacityReservationId": "capacity_reservation_id",
    "ConsumedUnit": "consumed_unit",
    "PricingUnit": "pricing_unit",
    "RegionId": "region",
    "ResourceId": "resource_id",
    "ResourceType": "resource_type",
    "ServiceCategory": "service_category",
    "ServiceName": "service_name",
    "ServiceSubcategory": "service_subcategory",
    "SkuId": "sku_id",
    "SkuMeter": "sku_meter",
    "SkuPriceDetails": "sku_details",
    "SkuPriceId": "sku_price_id",
    "SubAccountId": "account_id",
    "ChargePeriodEnd": "usage_end",
    "ChargePeriodStart": "usage_start",
    SERVICE_CODE: "product_code",
}

#: Copied FOCUS columns left null where the frame column named here is empty: a charge AWS
#: ties to no resource has no resource type either, and a global one has no region.
_NULL_WHEN_EMPTY: dict[str, str] = {
    "RegionId": "region",
    "ResourceId": "resource_id",
    "ResourceType": "resource_id",
}

#: FOCUS columns with one value on every on-demand usage row.
_CONSTANT_COLUMNS: dict[str, str] = {
    "BillingCurrency": _DEFAULT_CURRENCY,
    "ChargeCategory": _DEFAULT_CHARGE_CATEGORY,
    "ChargeFrequency": _DEFAULT_CHARGE_FREQUENCY,
    "HostProviderName": _DEFAULT_HOST_PROVIDER,
    "InvoiceIssuerName": _DEFAULT_INVOICE_ISSUER,
    "PricingCurrency": _DEFAULT_CURRENCY,
    "ServiceProviderName": _DEFAULT_SERVICE_PROVIDER,
    "SubAccountType": _DEFAULT_SUB_ACCOUNT_TYPE,
}


def _render_line_items(
    anchored: pl.DataFrame,
    *,
    tags_by_interval: Mapping[int, tuple[tuple[str, str], ...]],
    accounts: Mapping[str, ResolvedAccount],
    resources: Mapping[int, Resource],
    discount: DiscountPolicy | None = None,
) -> pa.Table:
    """Compute every on-demand FOCUS value that needs Python, once per line item.

    A line item bills the same amounts under the same names for every hour of its
    interval, so these columns are computed here, once per run, and
    :func:`_build_focus_table` gathers them for each hourly row. That keeps the
    per-row work inside Arrow, which is faster and, because Arrow releases the
    GIL, lets render threads run at once.

    Without a discount every row's ``EffectiveCost``/``ContractedCost``/
    ``ListCost`` equal ``BilledCost``. With one, each discounted row bills the
    reduced price: ``BilledCost``, ``ContractedCost`` and ``EffectiveCost`` (and
    ``ContractedUnitPrice``) are net of the rate, while ``ListCost``/
    ``ListUnitPrice`` keep the public amounts.

    Args:
        anchored: Anchored intervals from :func:`curgen.hourly.anchored_intervals`,
            one row per line item.
        tags_by_interval: Filtered, sorted customer tags keyed by
            ``interval_idx`` -- the interval each row was expanded from, so a
            resource's ``Tags`` reflect what was in force during that
            specific hour rather than the resource's final tags.
        accounts: Resolved scenario accounts keyed by account ID (see
            :func:`curgen.scenario.resolve_accounts`), supplying the billing
            and sub-account IDs, names and types.
        resources: Live world resources keyed by ``interval_idx``. Used to recover
            user-assigned display names; resources that were pruned fall back
            to the ARN resolver in :mod:`curgen.focus_names`.
        discount: The scenario's resolved discount, or ``None`` when it declares none.

    Returns:
        One row per row of ``anchored``, in its order, with the computed subset of
        :func:`_render_schema`'s columns.
    """
    costs = [Decimal(f"{value:.10f}") for value in anchored["hourly_cost"].to_list()]
    list_costs = [Decimal(f"{value:.10f}") for value in anchored["list_cost"].to_list()]
    quantities = [Decimal(f"{value:.10f}") for value in anchored["quantity"].to_list()]
    rates = [Decimal(f"{value:.10f}") for value in anchored["rate"].to_list()]
    list_rates = [Decimal(f"{value:.10f}") for value in anchored["list_rate"].to_list()]
    pricing_quantities = [
        _quantize(Decimal(value)) if value else quantity
        for value, quantity in zip(anchored["pricing_quantity"].to_list(), quantities, strict=True)
    ]
    unit_prices = [
        _quantize(Decimal(value)) if value else rate
        for value, rate in zip(anchored["pricing_rate"].to_list(), rates, strict=True)
    ]
    list_unit_prices = [
        _quantize(Decimal(value)) if value else rate
        for value, rate in zip(anchored["list_pricing_rate"].to_list(), list_rates, strict=True)
    ]
    interval_idxs = anchored["interval_idx"].to_list()
    account_ids = anchored["account_id"].to_list()
    resolved_accounts = [_account_or_none(accounts, v) for v in account_ids]
    resource_ids = anchored["resource_id"].to_list()
    resource_types = anchored["resource_type"].to_list()
    region_codes = anchored["region"].to_list()
    region_names = [
        focus_region(product_code, x_usage_type, region)[1]
        for product_code, x_usage_type, region in zip(
            anchored["product_code"].to_list(),
            anchored["x_usage_type"].to_list(),
            region_codes,
            strict=True,
        )
    ]
    resource_names = [
        None
        if not resource_id
        else resource_display_name(
            resource=resources.get(idx),
            resource_id=resource_id,
            resource_type=resource_type,
            tags=dict(tags_by_interval.get(idx, ())),
        )
        for resource_id, resource_type, idx in zip(
            resource_ids, resource_types, interval_idxs, strict=True
        )
    ]

    data: dict[str, Any] = {
        "AvailabilityZone": [
            focus_availability_zone(resource_type, region, resource_id, pinned)
            for resource_type, region, resource_id, pinned in zip(
                resource_types,
                region_codes,
                resource_ids,
                anchored["availability_zone_pin"].to_list(),
                strict=True,
            )
        ],
        "BilledCost": costs,
        "BillingAccountId": [
            resolved.payer_id if resolved is not None else v
            for v, resolved in zip(account_ids, resolved_accounts, strict=True)
        ],
        "BillingAccountName": [
            resolved.payer_name if resolved is not None else None for resolved in resolved_accounts
        ],
        "BillingAccountType": [
            _billing_account_type(accounts, resolved) for resolved in resolved_accounts
        ],
        "CapacityReservationStatus": [
            _capacity_reservation_status(resource_id, reservation_id)
            for resource_id, reservation_id in zip(
                resource_ids, anchored["capacity_reservation_id"].to_list(), strict=True
            )
        ],
        "ChargeDescription": [
            charge_description(
                service_name=service_name,
                meter=sku_meter,
                region_name=region_name or "",
                resource_name=resource_name,
            )
            for service_name, sku_meter, region_name, resource_name in zip(
                anchored["service_name"].to_list(),
                anchored["sku_meter"].to_list(),
                region_names,
                resource_names,
                strict=True,
            )
        ],
        "ConsumedQuantity": quantities,
        "ContractedCost": costs,
        "ContractedUnitPrice": unit_prices,
        "EffectiveCost": costs,
        "ListCost": list_costs,
        "ListUnitPrice": list_unit_prices,
        "PricingCategory": [
            _PRICING_CATEGORY_DYNAMIC if is_spot else _DEFAULT_PRICING_CATEGORY
            for is_spot in anchored["is_spot"].to_list()
        ],
        "PricingCurrencyContractedUnitPrice": unit_prices,
        "PricingCurrencyEffectiveCost": costs,
        "PricingCurrencyListUnitPrice": list_unit_prices,
        "PricingQuantity": pricing_quantities,
        "RegionName": region_names,
        "ResourceName": resource_names,
        "SubAccountName": [
            resolved.name if resolved is not None else None for resolved in resolved_accounts
        ],
        "Tags": [
            json.dumps(dict(tags), sort_keys=True) if tags else None
            for tags in map(tags_by_interval.get, interval_idxs)
        ],
        OPERATION: [v or None for v in anchored["x_operation"].to_list()],
        USAGE_TYPE: [v or None for v in anchored["x_usage_type"].to_list()],
    }

    # A scenario-level discount is reduced pricing inside the charge: the billed,
    # contracted and effective amounts (and the contracted unit price) move to the
    # agreed rate, while the list amounts stay at the public price (see the module
    # docstring).
    if discount is not None:
        discounted: dict[str, list[Decimal]] = {
            column: list(costs) for column in _DISCOUNTED_COST_COLUMNS
        }
        discounted.update({column: list(unit_prices) for column in _CONTRACTED_UNIT_PRICE_COLUMNS})
        for index, resource_type in enumerate(resource_types):
            fraction = _discount_fraction(
                discount, pricing_service_for_resource_type(resource_type)
            )
            if fraction <= _ZERO_COST:
                continue
            factor = 1 - fraction
            for column, values in discounted.items():
                values[index] = _quantize(data[column][index] * factor)
        data.update(discounted)
        data[DISCOUNT_AMOUNT] = [
            (net - gross) or None for net, gross in zip(data["BilledCost"], costs, strict=True)
        ]

    schema = pa.schema([field for field in _render_schema() if field.name in data])
    return pa.Table.from_pydict(data, schema=schema)


def _build_focus_table(
    hourly: pl.DataFrame,
    *,
    line_items: pa.Table,
    billing_period: tuple[datetime, datetime],
    invoice_id: str,
    row_offset: int = 0,
) -> pa.Table:
    """Assemble one chunk of hourly rows into a pyarrow table.

    Each column is copied from the chunk, gathered from ``line_items`` or constant,
    so nothing here runs once per row in Python.

    Args:
        hourly: A (possibly sliced) chunk of the hourly rows produced by
            :func:`curgen.hourly.iter_hourly_windows`, including the
            :data:`_ITEM_INDEX` column. The frame is expected to already be
            sorted; this function does not re-sort it.
        line_items: The run's :func:`_render_line_items` table.
        billing_period: The calendar month's ``(start, exclusive end)``, the
            same one CUR 2.0 partitions by. Every row in the chunk belongs to
            this period, so the columns are constant rather than re-derived
            from ``usage_start``.
        invoice_id: Deterministic invoice ID for this billing period.
        row_offset: Rows already emitted earlier in this period's file, so
            ``InvoiceDetailId`` keeps counting instead of restarting at 1 for
            each rendered chunk.

    Returns:
        A pyarrow table with the schema of :func:`_render_schema`; columns this
        renderer does not populate are null.
    """
    n = hourly.height
    gathered = line_items.take(hourly[_ITEM_INDEX].to_arrow())
    ordinals = pl.Series(pl.int_range(row_offset + 1, row_offset + n + 1, eager=True))
    detail_ids = f"{invoice_id}-" + ordinals.cast(pl.String).str.zfill(8)
    # Billing period and invoice are the calendar month the file covers,
    # exactly as in CUR 2.0 (``curgen.billing_periods.calendar_billing_periods``).
    constants: dict[str, Any] = {
        **_CONSTANT_COLUMNS,
        "BillingPeriodEnd": _ensure_utc(billing_period[1]),
        "BillingPeriodStart": _ensure_utc(billing_period[0]),
        "InvoiceId": invoice_id,
    }

    schema = _render_schema()
    computed = set(gathered.schema.names)
    arrays: list[Any] = []
    for field in schema:
        if field.name in computed:
            arrays.append(gathered[field.name])
        elif field.name in _NULL_WHEN_EMPTY:
            values = hourly.select(
                pl.when(pl.col(_NULL_WHEN_EMPTY[field.name]) != "").then(
                    pl.col(_COPIED_COLUMNS[field.name])
                )
            ).to_series()
            arrays.append(values.to_arrow().cast(field.type))
        elif field.name in _COPIED_COLUMNS:
            arrays.append(hourly[_COPIED_COLUMNS[field.name]].to_arrow().cast(field.type))
        elif field.name in constants:
            arrays.append(pa.repeat(pa.scalar(constants[field.name], type=field.type), n))
        elif field.name == "InvoiceDetailId":
            arrays.append(detail_ids.to_arrow().cast(field.type))
        else:
            arrays.append(pa.nulls(n, type=field.type))
    return pa.Table.from_arrays(arrays, schema=schema)


def _iter_focus_tables(
    chunks: Iterable[pl.DataFrame],
    *,
    line_items: pa.Table,
    billing_period: tuple[datetime, datetime],
    invoice_id: str,
    row_offset: int = 0,
    jobs: int = 1,
) -> Iterator[pa.Table]:
    """Lazily build one pyarrow table per rendered chunk of hourly rows.

    ``chunks`` is normally :func:`curgen.hourly.rechunk` output, so every
    chunk but the last has exactly the render chunk size. A running row offset
    is threaded through the chunks so ``InvoiceDetailId`` is unique across the
    whole billing period's file. With ``jobs > 1`` up to ``jobs`` chunks render
    at once on worker threads (see :func:`curgen.parallel.ordered_map`); each
    chunk's offset is fixed before it is handed off and results come back in
    order, so the tables match a serial render.

    Args:
        chunks: Consecutive, individually sorted blocks of hourly rows.
        line_items: The run's :func:`_render_line_items` table.
        billing_period: The calendar month's ``(start, exclusive end)``.
        invoice_id: Deterministic invoice ID for this billing period.
        row_offset: Rows already emitted earlier in this period's file.
        jobs: Worker threads rendering chunks; ``1`` renders on the calling
            thread.

    Yields:
        One pyarrow table per chunk, in row order. Yields nothing when there
        are no chunks.
    """

    def offset_chunks() -> Iterator[tuple[pl.DataFrame, int]]:
        offset = row_offset
        for chunk in chunks:
            yield chunk, offset
            offset += chunk.height

    def render(job: tuple[pl.DataFrame, int]) -> pa.Table:
        chunk, offset = job
        return _build_focus_table(
            chunk,
            line_items=line_items,
            billing_period=billing_period,
            invoice_id=invoice_id,
            row_offset=offset,
        )

    yield from ordered_map(render, offset_chunks(), jobs)


def _strip_ai_model_properties(table: pa.Table) -> pa.Table:
    """Drop FOCUS 1.5 AI model properties from a table's ``SkuPriceDetails``.

    FOCUS 1.4 does not define ``TokenDirection``, ``TokenCacheAction``,
    ``ModelDeveloper``, ``ModelFamily``, ``ModelId`` or ``ModelVersion`` and
    requires custom keys to begin with ``"x_"``. Values are parsed as JSON (not
    matched by regex), and each distinct value in the column's Arrow dictionary
    is transformed once so a large table of repeated SKU details stays cheap.
    A table with none of these keys is returned untouched.

    Args:
        table: A table with the render base version's schema.

    Returns:
        The table with non-FOCUS AI model keys removed from ``SkuPriceDetails``,
        or the original table when there is nothing to remove.
    """
    index = table.schema.get_field_index("SkuPriceDetails")
    if index < 0:
        return table
    column = table.column(index)
    transformed: dict[str, str] = {}
    changed = False
    new_chunks: list[Any] = []
    for chunk in column.chunks:
        encoded = chunk.dictionary_encode()
        new_unique: list[str | None] = []
        chunk_changed = False
        for raw in encoded.dictionary.to_pylist():
            if raw is None:
                new_unique.append(None)
                continue
            cached = transformed.get(raw)
            if cached is not None:
                new_unique.append(cached)
                if cached != raw:
                    chunk_changed = True
                    changed = True
                continue
            parsed = json.loads(raw)
            filtered = {
                key: value for key, value in parsed.items() if key not in _FOCUS_AI_MODEL_PROPERTIES
            }
            if len(filtered) == len(parsed):
                updated = raw
            else:
                updated = _canonical_json(filtered)
                chunk_changed = True
                changed = True
            transformed[raw] = updated
            new_unique.append(updated)
        if chunk_changed:
            new_chunk = pa.DictionaryArray.from_arrays(
                encoded.indices,
                pa.array(new_unique, type=pa.string()),
            ).cast(chunk.type)
        else:
            new_chunk = chunk
        new_chunks.append(new_chunk)
    if not changed:
        return table
    field = table.schema.field(index)
    return table.set_column(index, field, pa.chunked_array(new_chunks, type=column.type))


def _project_focus_table(
    table: pa.Table, version: str, *, discount_key: str | None = None
) -> pa.Table:
    """Project a rendered FOCUS table into one spec version's pinned schema.

    The table is built with the newest version's columns, so a version projection
    selects that version's columns in pinned order. FOCUS 1.2 is AWS's own table
    and is converted by :mod:`curgen.focus_aws`. FOCUS 1.4 drops the
    four Conditional columns v1.5 adds, ``AllocatedServiceName`` among them. FOCUS 1.4
    also strips the v1.5 AI model billing properties out of ``SkuPriceDetails``
    because it does not define them.

    Args:
        table: A table built with the render base version's schema.
        version: FOCUS spec version, one of
            :data:`curgen.schemas.SUPPORTED_FOCUS_VERSIONS`.
        discount_key: The ``x_Discounts`` key of the run's discount, if any.

    Returns:
        A table with exactly ``version``'s pinned schema and the same row count
        and values for the columns both schemas share.
    """
    if version not in _AI_MODEL_VERSIONS:
        table = _strip_ai_model_properties(table)
    if version == AWS_FOCUS_VERSION:
        return to_aws_table(table, discount_key=discount_key)
    schema = focus_schema(version)
    if table.schema.names == schema.names:
        return table
    by_name = {field.name: table.column(field.name) for field in table.schema}
    arrays = [
        by_name[field.name].cast(field.type)
        if field.name in by_name
        else pa.nulls(table.num_rows, type=field.type)
        for field in schema
    ]
    return pa.Table.from_arrays(arrays, schema=schema)


@dataclass(frozen=True)
class _RenderedTable:
    """A rendered table and the FOCUS versions whose files its rows belong in.

    Most tables feed every version. Two cases need a table per kind of version,
    because AWS's FOCUS 1.2 table differs in its rows and not just its columns:
    split host charges, which only the later versions can express, and a daily
    rollup, whose groups must not depend on columns a version does not have.
    """

    table: pa.Table
    versions: tuple[str, ...]

    @property
    def numbered_rows(self) -> int:
        """Rows that take an ``InvoiceDetailId``, a column FOCUS 1.2 lacks."""
        return self.table.num_rows if set(self.versions) - {AWS_FOCUS_VERSION} else 0


def _rendered_tables(
    table: pa.Table,
    versions: tuple[str, ...],
    *,
    daily: bool,
    allocator: FocusSplitAllocator | None = None,
) -> Iterator[_RenderedTable]:
    """Roll up and split one window's rows as each requested version needs.

    Args:
        table: Hourly rows with the schema of :func:`_render_schema`. Day-aligned
            when ``daily``.
        versions: The FOCUS versions the run writes.
        daily: Whether to roll the rows up to one row per UTC day.
        allocator: The run's split cost allocator, or ``None``.

    Yields:
        One table for every version when they can share it, else the tables of the
        specification versions followed by that of AWS's FOCUS 1.2.
    """
    if not daily and allocator is None:
        yield _RenderedTable(table, versions)
        return
    spec_versions = tuple(v for v in versions if v != AWS_FOCUS_VERSION)
    if spec_versions:
        # Without the carriers, so asking for 1.2 as well cannot change the
        # groups, order or values of another version's rows.
        plain = table.select(focus_schema(_RENDER_BASE_VERSION).names)
        if daily:
            tables = _roll_up_daily(plain, allocator)
        else:
            assert allocator is not None
            tables = allocator.expand(plain)
        for part in tables:
            yield _RenderedTable(part, spec_versions)
    if AWS_FOCUS_VERSION in versions:
        for part in _roll_up_daily(table) if daily else (table,):
            yield _RenderedTable(part, (AWS_FOCUS_VERSION,))


def _concat_tables(tables: Iterable[pa.Table]) -> pa.Table | None:
    """Concatenate a window's rendered blocks, or ``None`` when all are empty."""
    parts = [table for table in tables if table.num_rows]
    if not parts:
        return None
    return pa.concat_tables(parts)


def _cast_to_schema(table: pa.Table, schema: pa.Schema) -> pa.Table:
    """Cast a Polars-produced table back to ``schema``, column by column."""
    return pa.Table.from_arrays(
        [table.column(field.name).cast(field.type) for field in schema], schema=schema
    )


def _roll_up_daily(
    table: pa.Table, allocator: FocusSplitAllocator | None = None
) -> Iterator[pa.Table]:
    """Roll one day-aligned window of rendered rows up to one row per UTC day.

    Every column that is not a cost or quantity is an identity attribute and
    joins the group key, unit prices included, so a mid-day price change stays
    two rows, each still ``cost == quantity * unit price``. The additive
    columns are summed by Polars as exact ``Decimal`` values (never through
    ``float``), and ``ChargePeriodStart`` / ``ChargePeriodEnd`` span the hours
    actually billed in the day, following CUR 2.0's daily rows. A one-off
    charge, or any row already longer than an hour, passes through unchanged.

    ``InvoiceDetailId`` is carried only as a deterministic tie-breaker for the
    sort; the caller renumbers it across the whole billing period, because
    rolling rows up necessarily drops and reorders some of the hourly IDs.

    With split cost allocation on, host charges are split after the rollup, by the
    shares of the hours each rolled row merged. A host's hours with nothing
    running on them stay in a row of their own, as they do at hourly granularity.

    Args:
        table: One day-aligned window's rows, with the render base version's
            pinned schema, with or without the carrier columns.
        allocator: The run's split cost allocator, or ``None``.

    Yields:
        The window's rows, one per distinct group and UTC day (or that row's
        allocated charges), ordered by ``ChargePeriodStart``, then every
        non-additive column, then the original detail ID. Same schema as ``table``.
    """
    if table.num_rows == 0:
        yield table
        return
    schema = table.schema
    frame = pl.from_arrow(table)
    assert isinstance(frame, pl.DataFrame)
    additive = sorted((_ADDITIVE_COLUMNS | _ADDITIVE_CARRIERS).intersection(schema.names))
    grouped = [
        name
        for name in schema.names
        if name not in additive
        and name not in ("ChargePeriodStart", "ChargePeriodEnd", "InvoiceDetailId")
    ]
    rollable = (pl.col("ChargeFrequency") != _FREQUENCY_ONE_TIME) & (
        (pl.col("ChargePeriodEnd") - pl.col("ChargePeriodStart"))
        <= pl.duration(microseconds=_ROLLUP_PERIOD // timedelta(microseconds=1))
    )
    tagged = frame.with_columns(
        __order=pl.col("InvoiceDetailId"),
        __day=pl.col("ChargePeriodStart").dt.truncate("1d"),
    )
    group_key = [*grouped, "__day"]
    split_columns: list[str] = []
    split_aggregates: list[pl.Expr] = []
    if allocator is not None:
        tagged = _with_allocated_hours(tagged, rollable, allocator)
        group_key.append("__split")
        split_columns = ["__hours"]
        split_aggregates = [
            pl.struct("ChargePeriodStart", "PricingQuantity")
            .filter(pl.col("__split"))
            .alias("__hours")
        ]
    rolled = (
        tagged.filter(rollable)
        .group_by(group_key)
        .agg(
            *split_aggregates,
            # Already exact: these columns are ``decimal128(20, 10)`` in the
            # pinned schema, so Polars adds them as integers and the order
            # cannot matter. No ``exact_sum`` needed here (see
            # :mod:`curgen.exact_sum` for the f64 case the other aggregations
            # use it for).
            # Polars sums an all-null group to 0, but FOCUS requires a column such
            # as ``ConsumedQuantity`` to stay null where hourly rows left it null.
            *(
                pl.when(pl.col(name).count() > 0).then(pl.col(name).sum()).alias(name)
                for name in additive
            ),
            InvoiceDetailId=pl.col("InvoiceDetailId").min(),
            ChargePeriodStart=pl.col("ChargePeriodStart").min(),
            ChargePeriodEnd=pl.col("ChargePeriodEnd").max(),
            __order=pl.col("__order").min(),
        )
    )
    combined = pl.concat(
        [tagged.filter(~rollable), rolled],
        how="diagonal_relaxed",
    )
    assert isinstance(combined, pl.DataFrame)
    ordered = combined.select([*schema.names, "__order", *split_columns]).sort(
        ["ChargePeriodStart", *grouped, "__order"],
        nulls_last=False,
        maintain_order=True,
    )
    result = _cast_to_schema(ordered.select(schema.names).to_arrow(), schema)
    if allocator is None:
        yield result
        return
    hours: list[list[HourWeight] | None] = [
        [(hour["ChargePeriodStart"], hour["PricingQuantity"]) for hour in merged]
        if merged
        else None
        for merged in ordered["__hours"].to_list()
    ]
    yield from allocator.expand(result, hours)


def _with_allocated_hours(
    frame: pl.DataFrame, rollable: pl.Expr, allocator: FocusSplitAllocator
) -> pl.DataFrame:
    """Add ``__split``: whether an hourly row is a host charge that gets split.

    Args:
        frame: One window's hourly rows.
        rollable: The expression selecting rows a daily rollup merges.
        allocator: The run's split cost allocator.

    Returns:
        ``frame`` with a non-null boolean ``__split`` column.
    """
    host_charge = (
        rollable
        & (pl.col("ChargeCategory") == _CHARGE_CATEGORY_USAGE)
        & pl.col("ResourceId").is_in(list(allocator.host_ids))
    ).fill_null(value=False)
    keys = ["ResourceId", "ChargePeriodStart"]
    host_hours = (
        frame.filter(host_charge).select(keys).unique().sort(["ChargePeriodStart", "ResourceId"])
    )
    host_hours = host_hours.with_columns(
        __has_workload=pl.Series(
            [allocator.is_allocated(name, hour) for name, hour in host_hours.iter_rows()],
            dtype=pl.Boolean,
        )
    )
    return (
        frame.join(host_hours, on=keys, how="left", maintain_order="left")
        .with_columns(__split=host_charge & pl.col("__has_workload").fill_null(value=False))
        .drop("__has_workload")
    )


def _renumber_invoice_details(
    tables: Iterable[_RenderedTable], invoice_id: str
) -> Iterator[_RenderedTable]:
    """Renumber ``InvoiceDetailId`` across a period's rolled tables.

    A rollup merges and reorders rows, so the IDs the hourly builder assigned
    no longer describe the file. This assigns ``<invoice_id>-00000001`` upward
    in the order the tables are yielded, which is deterministic because every
    table was built from a total sort order. Tables for FOCUS 1.2 alone, which has
    no such column, pass through without using up numbers.

    Args:
        tables: The period's rolled tables, in row order.
        invoice_id: The period's deterministic ID for the plain monthly AWS
            bill, used if a table lacks its own ``InvoiceId`` column.

    Yields:
        The same tables with the column replaced.
    """
    offset = 0
    for rendered in tables:
        table = rendered.table
        count = rendered.numbered_rows
        if count:
            index = table.schema.get_field_index("InvoiceDetailId")
            field = table.schema.field(index)
            invoice_ids = (
                table.column("InvoiceId").to_pylist()
                if "InvoiceId" in table.column_names
                else [invoice_id] * count
            )
            detail_ids = pa.array(
                [
                    f"{row_invoice}-{ordinal:08d}"
                    for row_invoice, ordinal in zip(
                        invoice_ids, range(offset + 1, offset + count + 1), strict=True
                    )
                ],
                type=field.type,
            )
            table = table.set_column(index, field, detail_ids)
            offset += count
        yield _RenderedTable(table, rendered.versions)


def _iter_hourly_period_windows(
    start: datetime, end: datetime, width: timedelta
) -> Iterator[tuple[datetime, datetime]]:
    """Step ``[start, end)`` in consecutive windows of ``width``."""
    window_start = start
    while window_start < end:
        window_end = min(window_start + width, end)
        yield window_start, window_end
        window_start = window_end


def _write_period_tables(
    focus_dir: Path,
    partition: str,
    tables: Iterable[_RenderedTable],
    versions: Sequence[str],
    settings: ParquetWriteSettings,
    *,
    discount_key: str | None = None,
) -> dict[str, tuple[Path, int]]:
    """Write one period's chunks to every requested version, once through ``tables``.

    Args:
        focus_dir: The run's ``focus/`` directory.
        partition: The billing period partition name (``BILLING_PERIOD=YYYY-MM``).
        tables: Rendered chunks in row order. Consumed exactly once.
        versions: FOCUS spec versions to write.
        settings: Parquet write settings; the codec also names the files.
        discount_key: The ``x_Discounts`` key of the run's discount, if any.

    Returns:
        Version to ``(data path, row count)`` for the files written.
    """
    targets = {
        version: ParquetTarget(
            path=focus_dir / "data" / partition / focus_filename(version, settings.compression),
            schema=focus_schema(version),
        )
        for version in versions
    }
    projected = (
        {
            version: _project_focus_table(rendered.table, version, discount_key=discount_key)
            if version in rendered.versions
            else targets[version].schema.empty_table()
            for version in versions
        }
        for rendered in tables
    )
    write_batches_many(projected, targets, settings=settings, mkdir=True)

    written: dict[str, tuple[Path, int]] = {}
    for version, target in targets.items():
        written[version] = (
            target.path,
            pq.ParquetFile(target.path).metadata.num_rows,
        )
    return written


_FOCUS_MARKETPLACE_README = """
## AWS Marketplace

This run also bills AWS Marketplace subscriptions, and the statements above
describe AWS's own charges only. Marketplace rows have `ServiceProviderName`
set to the seller, `ServiceName` set to the listing's product name,
`InvoiceIssuerName` set to AWS, and a null `HostProviderName` (CURGen does not
know where a seller hosts its product). Hourly subscriptions are `Usage` rows
with `ChargeFrequency == "Usage-Based"`; monthly subscriptions are `Purchase`
rows with `ChargeFrequency == "Recurring"` and a null `ConsumedQuantity`.

{closing}
"""

#: The Marketplace caveat's closing claim when the scenario leaves Marketplace out
#: of its discount, which is the default. It carries no trailing newline: the
#: template above supplies the one that ends the file, so a run without a
#: discount writes exactly the text this caveat had before discounts existed.
_FOCUS_MARKETPLACE_NOT_DISCOUNTED = """\
No commitment or discount ever applies to a Marketplace charge, so on every
Marketplace row, `Purchase` rows included,
`EffectiveCost == BilledCost == ContractedCost == ListCost`: a Marketplace fee
is not amortized."""

#: The same claim when the scenario opts Marketplace into its discount.
_FOCUS_MARKETPLACE_DISCOUNTED = """\
No commitment ever applies to a Marketplace charge, so no Marketplace fee is
amortized. The scenario does opt Marketplace into its discount, though, so a
Marketplace charge is priced exactly like an AWS one: `BilledCost`,
`ContractedCost` and `EffectiveCost` are the seller's price net of the rate,
while `ListCost` stays the listing price."""


_FOCUS_ADJUSTMENTS_README = """
## Credits, refunds and tax

This run also declares billing adjustments. Their rows use the `Credit`,
`Adjustment` and `Tax` charge categories, and a credit or tax is computed from
the charge *after* any negotiated discount:

- `Credit` rows apply a declared USD balance to eligible AWS usage and
  recurring-fee charges. They are never applied to upfront fees or Marketplace
  charges, and the balance carries across billing periods.
- `Adjustment` rows are refunds: one negative charge on a declared account and
  product code, spanning the billing period the refund is dated in.
- `Tax` rows apply a declared rate to the period's net charges per account,
  product code and billing entity, after credits and refunds. Several tax
  entries tax the same base independently.

Every adjustment row is `ChargeFrequency == "One-Time"`. Unit prices,
quantities and the `Sku*` columns are null, because nothing was consumed at a
price, and every cost metric (`BilledCost`, `EffectiveCost`, `ListCost`,
`ContractedCost`, `PricingCurrencyEffectiveCost`) equals the signed amount.
`ChargeClass` stays null: an adjustment is not a correction to a closed billing
period.
"""

_FOCUS_SUPPORT_README = """
## AWS Support

This run declares an AWS Support plan. Each billing period gains one `Usage`
row with `ChargeFrequency == "Usage-Based"` and quantity `1` `Months` at the
period's plan fee: `ListCost` is the gross fee and, when the scenario declares a
discount, `BilledCost`, `ContractedCost` and `EffectiveCost` are net of it.
Support is outside the credit, refund and tax bases.
"""

_FOCUS_SPLIT_README = """
## Split cost allocation

This run splits container host charges. An EKS node group's charge, or that of an
EC2 instance running ECS tasks, is replaced by one row per pod or task plus one row
for the capacity nobody used:

- `ResourceId` is still the host, and every other dimension and unit price is the
  host charge's own. `AllocatedResourceId` is the pod or task, and is null on the
  unused-capacity row.
- Costs and quantities are divided, so summing the rows of one host charge gives
  exactly the charge without allocation. Totals are unaffected.
- `AllocatedMethodDetails` holds the share of each row. The shares of one host
  charge add up to 1.

The `Allocated*` columns are null on every other row, including a host hour in which
no task ran. The pods and tasks are synthesized, not simulated. The method behind
`AllocatedMethodId` is documented in CURGen's output format specification.
"""

_FOCUS_AWS_README = """
## FOCUS 1.2 is AWS's export table

The v1.2 files follow the published schema of `FOCUS_1_2_AWS`, the table AWS Data
Exports writes, instead of the plain specification:

- Three AWS columns are added. `x_ServiceCode` and `x_Operation` hold the product
  code and operation CUR 2.0 reports, and `x_Discounts` holds what a negotiated
  discount took off the charge, as a negative amount.
- `SkuMeter` holds the AWS usage type CUR 2.0 reports as `line_item_usage_type`.
- Costs, prices and quantities are doubles. `Tags`, `SkuPriceDetails` and
  `x_Discounts` are maps.
- `ProviderName` and `PublisherName` take the place of `ServiceProviderName` and
  `HostProviderName`. `ProviderName` is always `AWS`; on an AWS Marketplace charge
  `PublisherName` is the seller.
- A Savings Plan's hourly fee and unused commitment are priced per hour, and their
  `ListCost` and `ContractedCost` are the fee or the unused amount instead of 0. With
  a Savings Plan, `SUM(ListCost)` is therefore the public on-demand cost plus those
  amounts, and differs from the other versions and from CUR 2.0.
- Container host charges are never split, whatever the scenario asks for.

AWS does not document every value it writes. CURGen's output format specification
lists the ones that are assumptions.
"""

#: What the caveats above say is out of scope, corrected for a run that splits host
#: charges. Applied after the adjustment rewrites, which shorten the same list.
_SPLIT_CAVEAT_REWRITES: tuple[tuple[str, str], ...] = (
    (": billing corrections, and split cost allocation.", ": billing corrections."),
    ("billing corrections, and split cost allocation.", "and billing corrections."),
)

#: Sentences in the caveats above that stop being true once a run declares
#: credits, refunds or tax, each with its replacement. A run without them keeps
#: the templates verbatim.
_ADJUSTMENT_CAVEAT_REWRITES: tuple[tuple[str, str], ...] = (
    ("on every row in this dataset:", "on every usage row in this dataset:"),
    (
        "credits, refunds, taxes, or any other FOCUS charge category — those are out\n"
        "of scope for this simulator today.",
        "or any FOCUS charge\ncategory this dataset does not contain.",
    ),
    ("credits, refunds,\ntaxes, billing", "billing"),
    ("refunds, taxes,\nbilling", "billing"),
    ("so no `Credit` row is emitted", "so a discount emits no `Credit` row"),
)


def write_focus_thinness_readme(
    output_dir: Path,
    versions: Sequence[str],
    *,
    has_commitments: bool = False,
    has_marketplace: bool = False,
    has_adjustments: bool = False,
    has_discount: bool = False,
    discounts_marketplace: bool = False,
    has_split_charges: bool = False,
    has_support: bool = False,
) -> Path:
    """Write the FOCUS caveat statement alongside the FOCUS output.

    A commitment-free run gets the original D-E thinness caveat verbatim, so
    existing fixtures and consumers see byte-identical text. A run that
    modelled Reserved Instances or Savings Plans gets the commitment-aware
    statement instead, which documents the four charge shapes actually present
    and the features that remain out of scope. A run that declares an EDP or
    private-pricing discount gets a statement describing the reduced prices on
    its charges, combined with the commitment one when the run has both. A run
    with AWS Marketplace subscriptions gets a Marketplace section appended to
    whichever statement applies. A run that declares credits, refunds or tax gets
    a final section describing the adjustment rows, and the statement's sentences
    that only hold without them are rewritten; so are those of a run that splits
    container host charges. A run that declares an AWS Support plan gets a
    section describing its monthly fee row. The caveat names every
    spec version written, so a reader knows what the neighbouring Parquet files
    contain, and explains how FOCUS 1.2 differs when it is one of them.

    Args:
        output_dir: The FOCUS output directory (``<run>/focus``).
        versions: The FOCUS spec versions written in this directory.
        has_commitments: Whether the run's commitment ledger was non-empty.
        has_marketplace: Whether the run declared Marketplace subscriptions.
        has_adjustments: Whether the run declared credits, refunds or tax.
        has_discount: Whether the scenario declares a discount that lowers at
            least one rate.
        discounts_marketplace: Whether that discount also covers Marketplace
            charges (``discount.include_marketplace``).
        has_split_charges: Whether the run splits container host charges.
        has_support: Whether the run declares an AWS Support plan.

    Returns:
        The path of the written README file.
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    path = output_dir / _FOCUS_README_FILENAME
    names = [f"v{version}" for version in versions]
    versions_text = " and ".join([", ".join(names[:-1]), names[-1]] if names[1:] else names)
    if has_discount:
        template = _FOCUS_COMMITMENT_DISCOUNT_README if has_commitments else _FOCUS_DISCOUNT_README
    else:
        template = _FOCUS_COMMITMENT_README if has_commitments else _FOCUS_THINNESS_README
    text = template.format(versions=versions_text)
    if has_marketplace:
        section = (
            _FOCUS_MARKETPLACE_DISCOUNTED
            if has_discount and discounts_marketplace
            else _FOCUS_MARKETPLACE_NOT_DISCOUNTED
        )
        text += _FOCUS_MARKETPLACE_README.format(closing=section)
    if has_adjustments:
        for stale, current in _ADJUSTMENT_CAVEAT_REWRITES:
            text = text.replace(stale, current)
        text += _FOCUS_ADJUSTMENTS_README
    if has_support:
        text += _FOCUS_SUPPORT_README
    if has_split_charges:
        for stale, current in _SPLIT_CAVEAT_REWRITES:
            text = text.replace(stale, current)
        text += _FOCUS_SPLIT_README
    if AWS_FOCUS_VERSION in versions:
        text += _FOCUS_AWS_README
    path.write_text(text, encoding="utf-8")
    return path


@dataclass(frozen=True)
class _CommitmentRenderContext:
    """Per-run state the commitment rendering path needs for every window.

    Attributes:
        pricing_provider: Source of per-unit commitment rates.
        ri_od_rates: Public on-demand rate per EC2 reservation, so an idle hour
            still prices a ``discount_rate`` override correctly.
        commitments_by_id: The ledger's commitments keyed by ID, so a fee or
            utilization row can recover the customer-facing identity
            (name, service, region, tags) behind a commitment ARN.
        sku_index: FOCUS SKU identities for the usage rows.
        line_items: Every resolved interval/line-item pair, expanded into
            allocation input rows window by window.
        capacity_reservations: The capacity reservation of each interval that has one,
            keyed by ``interval_idx``.
        discount: The scenario's resolved discount, or ``None`` when it declares
            none.
        seed: The scenario seed, for the invoice ID of an upfront reservation
            purchase.
    """

    pricing_provider: CommitmentPricingProvider
    ri_od_rates: dict[str, Decimal]
    commitments_by_id: dict[str, Commitment]
    sku_index: _SkuIndex
    line_items: Sequence[IntervalLineItem]
    capacity_reservations: Mapping[int, str]
    discount: DiscountPolicy | None = None
    seed: int = 0

    def sku_identity(
        self, interval_idx: int, usage_key: str, pricing_unit: str, rate: Decimal
    ) -> _SkuIdentity | None:
        """Return the FOCUS SKU identity of the line item a usage row came from."""
        return self.sku_index.lookup(interval_idx, usage_key, pricing_unit, rate)


@dataclass(frozen=True)
class _SkuIdentity:
    """Vendor-neutral SKU identity for one priced component.

    Attributes:
        sku_id: Stable ``SkuId`` (survives price changes).
        sku_meter: ``SkuMeter`` label.
        sku_details: Compact JSON ``SkuPriceDetails`` payload.
        pricing_block: Units in one FOCUS price block for the component.
        pricing_rate: Exact price-block rate when ``pricing_block != 1``, so the
            commitment path computes the same unit price and ``SkuPriceId`` as
            the plain path without a float round-trip; ``None`` otherwise.
    """

    sku_id: str
    sku_meter: str
    sku_details: str
    pricing_block: int = 1
    pricing_rate: Decimal | None = None


def _rate_key(rate: Decimal) -> str:
    """Render a rate as a hashable, formatting-stable lookup key."""
    return format(rate.normalize(), "f")


@dataclass(frozen=True)
class _SkuIndex:
    """Per-line-item FOCUS SKU identities, keyed so an allocated row can find its own.

    The allocator returns :class:`~curgen.commitments.records.AllocatedUsageRow`
    values, which do not carry the line item's meter or product attributes --
    the two inputs ``SkuId`` is derived from. The renderer therefore indexes the
    identities it resolved at expansion time and looks each allocated row up by
    ``(interval_idx, usage_key, pricing unit, rate)``. ``usage_key`` is the
    private join key from :func:`curgen.commitments.adapter.usage_join_key`
    (the source line item's AWS usage type), never emitted in FOCUS output: two
    components can cost the same per unit (for example Bedrock input and output
    tokens at $0.72 per million), so the rate alone does not distinguish them.
    ``by_unit`` is the fallback for the pathological case where two line items
    share all four inputs.
    """

    by_rate: dict[tuple[int, str, str, str], _SkuIdentity]
    by_unit: dict[tuple[int, str, str], _SkuIdentity]

    def lookup(
        self, interval_idx: int, usage_key: str, pricing_unit: str, rate: Decimal
    ) -> _SkuIdentity | None:
        """Return the SKU identity of the line item a row was allocated from."""
        identity = self.by_rate.get((interval_idx, usage_key, pricing_unit, _rate_key(rate)))
        if identity is not None:
            return identity
        return self.by_unit.get((interval_idx, usage_key, pricing_unit))


def _build_sku_index(items: Iterable[IntervalLineItem], pricing_loader: PricingLoader) -> _SkuIndex:
    """Index every resolved line item's FOCUS SKU identity.

    The service name in ``SkuId`` comes from the interval's resolved FOCUS
    metadata, the same source the usage path uses, so a covered row's SKU is
    identical to the SKU its uncovered hour would have carried. The interval
    metadata is resolved once per interval and reused for each of its line
    items.

    Args:
        items: Resolved interval/line-item pairs.
        pricing_loader: Loader for AWS pricing data.

    Returns:
        The lookup tables :class:`_SkuIndex` exposes.
    """
    by_rate: dict[tuple[int, str, str, str], _SkuIdentity] = {}
    by_unit: dict[tuple[int, str, str], _SkuIdentity] = {}
    service_name_by_interval: dict[int, str] = {}
    for resolved in items:
        item = resolved.item
        service_name = service_name_by_interval.get(resolved.interval_idx)
        if service_name is None:
            service_name = get_interval_focus_metadata(
                resolved.interval, pricing_loader
            ).service_name
            service_name_by_interval[resolved.interval_idx] = service_name
        pricing_rate = item.rate * Decimal(item.pricing_block) if item.pricing_block != 1 else None
        identity = _SkuIdentity(
            sku_id=_stable_sku_id(service_name, item.meter, item.product_attributes),
            sku_meter=item.meter,
            sku_details=_sku_price_details(
                item.meter, item.product_attributes, item.focus_properties
            ),
            pricing_block=item.pricing_block,
            pricing_rate=pricing_rate,
        )
        unit = focus_unit(item.unit)
        usage_key = usage_join_key(item)
        by_rate[(resolved.interval_idx, usage_key, unit, _rate_key(item.rate))] = identity
        by_unit.setdefault((resolved.interval_idx, usage_key, unit), identity)
    return _SkuIndex(by_rate=by_rate, by_unit=by_unit)


def _quantize(value: Decimal) -> Decimal:
    """Round a cost or quantity to the pinned ``decimal128(20, 10)`` scale."""
    return value.quantize(_MONEY_QUANTUM)


def _commitment_service(commitment: Commitment) -> FocusServiceInfo:
    """Return the FOCUS service identity a commitment's non-usage rows carry.

    A reservation names the service it reserves for, through the same AWS
    product-code mapping the allocator matches usage against. A Savings Plan is
    sold as its own offering with no product code, so its purchase and unused
    rows keep the ``AWS Savings Plans`` identity they always had.
    """
    if isinstance(commitment, ReservedInstanceCommitment):
        return focus_service_info(product_code_for_service(commitment.service))
    return _SAVINGS_PLAN_SERVICE


def _commitment_discount_service(commitment: Commitment) -> str:
    """Return the ``service`` key a commitment's own charges are discounted under.

    A reservation prices one service, so a per-service override applies to its
    fees exactly as it applies to the usage. A savings plan spans services, so no
    per-service key describes the plan's own fee: it takes the scenario's default
    rate through :data:`_SAVINGS_PLAN_DISCOUNT_SERVICE`, which is deliberately
    not a :data:`curgen.discounts.DISCOUNTABLE_SERVICES` key.
    """
    if isinstance(commitment, ReservedInstanceCommitment):
        return commitment.service
    return _SAVINGS_PLAN_DISCOUNT_SERVICE


def _usage_discount_service(row: AllocatedUsageRow, context: _CommitmentRenderContext) -> str:
    """Return the ``service`` key a usage row's discount is looked up under.

    Uncovered usage pays the public rate of the service it uses, so its own
    service key applies. Usage a commitment covers is part of that commitment's
    economics: the amortized ``EffectiveCost`` it carries has to add up to the
    commitment's own discounted fee, so it takes the covering commitment's rate
    (see :func:`_commitment_discount_service`). Using the covered service's rate
    instead would make a savings plan whose fee is discounted at the default rate
    reconcile against usage discounted at a per-service override.

    Args:
        row: One allocator output row.
        context: Per-run commitment rendering state, for the ledger lookup.

    Returns:
        The service key to resolve the row's discount rate with.
    """
    if row.line_item_type == "Usage":
        return row.service
    commitment = context.commitments_by_id[row.commitment_id or ""]
    return _commitment_discount_service(commitment)


def _reservation_operation(commitment: ReservedInstanceCommitment) -> str | None:
    """Return the AWS operation of the usage a reservation covers, if known."""
    return (
        reservation_operation(
            commitment.service,
            commitment.operating_system or "Linux",
            commitment.engine or "",
        )
        or None
    )


def _commitment_type(commitment: Commitment) -> str:
    """Return the ``CommitmentDiscountType`` label for a commitment."""
    if isinstance(commitment, ReservedInstanceCommitment):
        return _TYPE_RESERVED_INSTANCE
    if commitment.offering_type is SavingsPlanOfferingType.EC2_INSTANCE:
        return _TYPE_EC2_INSTANCE_SAVINGS_PLAN
    return _TYPE_COMPUTE_SAVINGS_PLAN


def _commitment_discount_category(commitment: Commitment) -> str:
    """Return the ``CommitmentDiscountCategory`` for a commitment."""
    if isinstance(commitment, ReservedInstanceCommitment):
        return _DISCOUNT_CATEGORY_USAGE
    return _DISCOUNT_CATEGORY_SPEND


def _commitment_discount_unit(commitment: Commitment) -> str:
    """Return the ``CommitmentDiscountUnit`` for a commitment.

    An instance reservation is measured in normalized units; DynamoDB reserved
    capacity has no sizes, so it is measured in the capacity units it reserves.
    """
    if isinstance(commitment, ReservedInstanceCommitment):
        if commitment.service == "dynamodb":
            return focus_unit(DYNAMODB_CAPACITY_UNITS[commitment.instance_type])
        return _UNIT_NORMALIZED
    return _UNIT_SPEND


def _commitment_region(commitment: Commitment) -> str | None:
    """Return the region a commitment is bought for, if any.

    A reservation or EC2 Instance Savings Plan is tied to one region; a Compute
    Savings Plan applies anywhere. A plan's recurring fee and unused commitment
    still report :data:`SAVINGS_PLAN_GLOBAL_REGION` as their ``RegionId``, for
    either kind of plan. The plan's own region stays in ``SkuPriceId`` and
    ``ChargeDescription``.
    """
    return commitment.region


def _commitment_resource_type(commitment: Commitment) -> str:
    """Return the ``ResourceType`` a commitment's non-usage rows describe."""
    if isinstance(commitment, ReservedInstanceCommitment):
        return _TYPE_RESERVED_INSTANCE
    return "Savings Plan"


def _commitment_sku_identity(commitment: Commitment) -> _SkuIdentity:
    """Derive the synthetic but stable SKU identity of a commitment's own charges.

    A reservation or plan is itself a purchasable SKU, so its purchase and
    unused rows need an identity of their own rather than one borrowed from the
    usage they cover. Only functionality inputs feed ``SkuId``, so a price
    change does not mint a new one.

    Args:
        commitment: The commitment being billed.

    Returns:
        The commitment's SKU identity.
    """
    meter = (
        _METER_RESERVED_INSTANCE
        if isinstance(commitment, ReservedInstanceCommitment)
        else _METER_SAVINGS_PLAN
    )
    attributes = {
        "commitment_family": _commitment_family_label(commitment),
        "lease_contract_length": commitment.term.value,
        "purchase_option": commitment.payment_option.value,
    }
    if isinstance(commitment, ReservedInstanceCommitment):
        attributes["instance_type"] = commitment.instance_type
        attributes["offering_class"] = commitment.offering_class.value
    else:
        attributes["offering_type"] = commitment.offering_type.value
        attributes["instance_type_family"] = commitment.instance_type_family or ""
    service_name = _commitment_service(commitment).name
    return _SkuIdentity(
        sku_id=_stable_sku_id(service_name, meter, attributes),
        sku_meter=meter,
        sku_details=_sku_price_details(meter, attributes),
    )


def _commitment_family_label(commitment: Commitment) -> str:
    """Return ``"reserved_instance"`` or ``"savings_plan"`` for a commitment."""
    return (
        CommitmentFamily.RESERVED_INSTANCE.value
        if isinstance(commitment, ReservedInstanceCommitment)
        else CommitmentFamily.SAVINGS_PLAN.value
    )


def _sku_columns(
    identity: _SkuIdentity, *, region: str | None, unit: str, rate: Decimal
) -> dict[str, Any]:
    """Build the four FOCUS SKU columns for one priced entry."""
    return {
        "SkuId": identity.sku_id,
        "SkuMeter": identity.sku_meter,
        "SkuPriceDetails": identity.sku_details,
        "SkuPriceId": _stable_sku_price_id(identity.sku_id, region or "", unit, rate),
    }


def _focus_identity_columns(
    *,
    account_id: str,
    region: str | None,
    availability_zone: str | None,
    service: FocusServiceInfo,
    resource_id: str | None,
    resource_name: str | None,
    resource_type: str | None,
    tags: tuple[tuple[str, str], ...] | None,
    accounts: Mapping[str, ResolvedAccount],
) -> dict[str, Any]:
    """Build the account, region, resource and service columns shared by every row."""
    resolved = _account_or_none(accounts, account_id)
    return {
        "AvailabilityZone": availability_zone,
        "BillingAccountId": resolved.payer_id if resolved is not None else account_id,
        "BillingAccountName": resolved.payer_name if resolved is not None else None,
        "BillingAccountType": _billing_account_type(accounts, resolved),
        "BillingCurrency": _DEFAULT_CURRENCY,
        "HostProviderName": _DEFAULT_HOST_PROVIDER,
        "InvoiceIssuerName": _DEFAULT_INVOICE_ISSUER,
        "PricingCurrency": _DEFAULT_CURRENCY,
        "RegionId": region,
        "RegionName": focus_region_name(region) if region else None,
        "ResourceId": resource_id,
        "ResourceName": resource_name,
        "ResourceType": resource_type,
        "ServiceCategory": service.category,
        "ServiceName": service.name,
        "ServiceProviderName": _DEFAULT_SERVICE_PROVIDER,
        "ServiceSubcategory": service.subcategory,
        "SubAccountId": account_id,
        "SubAccountName": resolved.name if resolved is not None else None,
        "SubAccountType": _DEFAULT_SUB_ACCOUNT_TYPE,
        "Tags": json.dumps(dict(tags), sort_keys=True) if tags else None,
    }


def _usage_row_values(
    row: AllocatedUsageRow,
    *,
    context: _CommitmentRenderContext,
    tags_by_interval: Mapping[int, tuple[tuple[str, str], ...]],
    accounts: Mapping[str, ResolvedAccount],
    resources: Mapping[int, Resource],
) -> dict[str, Any]:
    """Render one allocated usage row as FOCUS columns.

    Args:
        row: The allocator's output row (uncovered, RI-covered or
            Savings-Plan-covered; negation rows never reach here).
        context: Per-run commitment rendering state.
        tags_by_interval: Tags in force for each interval.
        accounts: Resolved scenario accounts.
        resources: The resource behind each interval, for display names.

    Returns:
        The row's FOCUS column values.
    """
    tags = tags_by_interval.get(row.interval_idx)
    # The service identity is AWS's product-code mapping, so an EBS-only or
    # NAT-Gateway hour names the service its ``line_item_product_code`` does.
    service = focus_service_info(row.product_code)
    region, region_name = focus_region(row.product_code, aws_usage_type(row), row.region)
    reservation = context.capacity_reservations.get(row.interval_idx)
    resource_type = _CAPACITY_RESERVATION_TYPE if row.resource_id == reservation else row.service
    unit = focus_unit(row.pricing_unit)
    ec2_spot = row.is_spot and row.product_code == "AmazonEC2"
    # Contracted and billed pricing is the line item's own rate, which for EC2
    # Spot is the Spot rate. The list price is always the public On-Demand price,
    # as CUR 2.0 reports it in ``pricing_public_on_demand_*``.
    contracted_rate = row.unblended_rate if ec2_spot else row.public_on_demand_rate
    contracted_cost = row.unblended_cost if ec2_spot else row.public_on_demand_cost
    list_rate = row.public_on_demand_rate
    list_cost = row.public_on_demand_cost
    # Look the SKU up, and hash ``SkuPriceId``, with the actual line-item rate
    # so neither identifier changes when the list price is published apart from
    # the Spot rate.
    identity = context.sku_identity(row.interval_idx, usage_join_key(row), unit, contracted_rate)
    pricing_block = identity.pricing_block if identity is not None else 1
    if pricing_block != 1:
        block = Decimal(pricing_block)
        pricing_unit = f"{pricing_block} {unit}"
        pricing_quantity = _quantize(row.quantity / block)
        unit_price_rate = (
            identity.pricing_rate
            if identity is not None and identity.pricing_rate is not None
            else contracted_rate * block
        )
        list_unit_price_rate = (
            unit_price_rate if list_rate == contracted_rate else list_rate * block
        )
    else:
        pricing_unit = unit
        pricing_quantity = _quantize(row.quantity)
        unit_price_rate = contracted_rate
        list_unit_price_rate = list_rate
    sku = (
        _sku_columns(identity, region=region, unit=pricing_unit, rate=unit_price_rate)
        if identity is not None
        else {"SkuId": None, "SkuMeter": None, "SkuPriceDetails": None, "SkuPriceId": None}
    )
    resource_name = resource_display_name(
        resource=resources.get(row.interval_idx),
        resource_id=row.resource_id,
        resource_type=resource_type,
        tags=dict(tags or ()),
    )
    covered = row.line_item_type != "Usage"
    values: dict[str, Any] = {
        **_focus_identity_columns(
            account_id=row.account_id,
            region=region,
            availability_zone=row.availability_zone,
            service=service,
            resource_id=row.resource_id,
            resource_name=resource_name,
            resource_type=resource_type,
            tags=tags,
            accounts=accounts,
        ),
        "RegionName": region_name,
        **sku,
        SERVICE_CODE: row.product_code,
        OPERATION: aws_operation(row) or None,
        USAGE_TYPE: aws_usage_type(row) or None,
        "CapacityReservationId": reservation,
        "CapacityReservationStatus": _capacity_reservation_status(row.resource_id, reservation),
        "ChargeCategory": _CHARGE_CATEGORY_USAGE,
        "ChargeDescription": charge_description(
            service_name=service.name,
            meter=sku["SkuMeter"] or "",
            region_name=region_name or "",
            resource_name=resource_name,
        ),
        "ChargeFrequency": _FREQUENCY_USAGE_BASED,
        "ChargePeriodStart": row.usage_start,
        "ChargePeriodEnd": row.usage_end,
        "PricingUnit": pricing_unit,
        "PricingQuantity": pricing_quantity,
        "ConsumedUnit": unit,
        "ConsumedQuantity": _quantize(row.quantity),
        "PricingCurrencyEffectiveCost": _quantize(row.effective_cost),
        "EffectiveCost": _quantize(row.effective_cost),
        "PricingCurrencyListUnitPrice": _quantize(list_unit_price_rate),
        "ListUnitPrice": _quantize(list_unit_price_rate),
        "ListCost": _quantize(list_cost),
        "PricingCurrencyContractedUnitPrice": _quantize(unit_price_rate),
        "ContractedUnitPrice": _quantize(unit_price_rate),
        "ContractedCost": _quantize(contracted_cost),
        "BilledCost": _ZERO_COST,
    }
    if not covered:
        # Uncovered usage is billed at the public rate: every metric agrees.
        values["PricingCategory"] = (
            _PRICING_CATEGORY_DYNAMIC if ec2_spot else _DEFAULT_PRICING_CATEGORY
        )
        values["BilledCost"] = _quantize(row.unblended_cost)
        return values

    commitment = context.commitments_by_id[row.commitment_id or ""]
    values.update(
        PricingCategory=_PRICING_CATEGORY_COMMITTED,
        CommitmentDiscountCategory=_commitment_discount_category(commitment),
        CommitmentDiscountId=row.commitment_arn,
        CommitmentDiscountName=row.commitment_name or row.commitment_id,
        CommitmentDiscountType=_commitment_type(commitment),
        CommitmentDiscountStatus=_STATUS_USED,
    )
    if isinstance(commitment, ReservedInstanceCommitment):
        # A reservation discounts a usage quantity, in normalized or capacity units.
        values["CommitmentDiscountQuantity"] = _quantize(row.normalized_usage_amount or _ZERO_COST)
        values["CommitmentDiscountUnit"] = _commitment_discount_unit(commitment)
    else:
        # A savings plan discounts spend, so its "quantity" is dollars spent.
        values["CommitmentDiscountQuantity"] = _quantize(row.effective_cost)
        values["CommitmentDiscountUnit"] = _UNIT_SPEND
    return values


def _unused_ri_row_values(
    tally: RIHourTally,
    commitment: ReservedInstanceCommitment,
    *,
    accounts: Mapping[str, ResolvedAccount],
) -> dict[str, Any]:
    """Render one hour of an unused reservation as a FOCUS "Unused" row.

    Args:
        tally: The hour's per-reservation utilization breakdown.
        commitment: The reservation the tally belongs to.
        accounts: Resolved scenario accounts.

    Returns:
        The row's FOCUS column values.
    """
    identity = _commitment_sku_identity(commitment)
    service = _commitment_service(commitment)
    region = _commitment_region(commitment)
    unused = tally.unused_normalized_units
    unit = _commitment_discount_unit(commitment)
    return {
        **_focus_identity_columns(
            account_id=tally.owner_account_id,
            region=region,
            availability_zone=commitment.availability_zone,
            service=service,
            resource_id=tally.commitment_arn,
            resource_name=commitment.name,
            resource_type=_commitment_resource_type(commitment),
            tags=tuple(sorted(commitment.tags.items())),
            accounts=accounts,
        ),
        **_sku_columns(identity, region=region, unit=unit, rate=_ZERO_COST),
        SERVICE_CODE: product_code_for_service(commitment.service),
        OPERATION: _reservation_operation(commitment),
        USAGE_TYPE: commitment_usage_type(commitment),
        "ChargeCategory": _CHARGE_CATEGORY_USAGE,
        "ChargeDescription": charge_description(
            service_name=service.name,
            meter=identity.sku_meter,
            region_name=focus_region_name(region) if region else "",
            resource_name=commitment.name,
        ),
        "ChargeFrequency": _FREQUENCY_USAGE_BASED,
        "ChargePeriodStart": tally.usage_start,
        "ChargePeriodEnd": tally.usage_end,
        "PricingCategory": _PRICING_CATEGORY_COMMITTED,
        "PricingUnit": unit,
        "PricingQuantity": _quantize(unused),
        "ListUnitPrice": _ZERO_COST,
        "PricingCurrencyListUnitPrice": _ZERO_COST,
        "ListCost": _ZERO_COST,
        "ContractedUnitPrice": _ZERO_COST,
        "PricingCurrencyContractedUnitPrice": _ZERO_COST,
        "ContractedCost": _ZERO_COST,
        "BilledCost": _ZERO_COST,
        "EffectiveCost": _quantize(tally.unused_recurring_fee + tally.unused_amortized_upfront_fee),
        "PricingCurrencyEffectiveCost": _quantize(
            tally.unused_recurring_fee + tally.unused_amortized_upfront_fee
        ),
        "CommitmentDiscountCategory": _DISCOUNT_CATEGORY_USAGE,
        "CommitmentDiscountId": tally.commitment_arn,
        "CommitmentDiscountName": commitment.name or commitment.commitment_id,
        "CommitmentDiscountType": _TYPE_RESERVED_INSTANCE,
        "CommitmentDiscountStatus": _STATUS_UNUSED,
        "CommitmentDiscountQuantity": _quantize(unused),
        "CommitmentDiscountUnit": unit,
    }


def _unused_sp_row_values(
    fee: CommitmentFeeRow,
    commitment: SavingsPlanCommitment,
    *,
    accounts: Mapping[str, ResolvedAccount],
) -> dict[str, Any]:
    """Render one hour of unused Savings Plan commitment as a FOCUS "Unused" row.

    Args:
        fee: The hour's ``SavingsPlanRecurringFee`` row, which carries the
            plan's hourly commitment and how much of it usage consumed.
        commitment: The plan the fee row belongs to.
        accounts: Resolved scenario accounts.

    Returns:
        The row's FOCUS column values.
    """
    identity = _commitment_sku_identity(commitment)
    service = _commitment_service(commitment)
    region = _commitment_region(commitment)
    unused = (fee.sp_total_commitment_to_date or _ZERO_COST) - (
        fee.sp_used_commitment or _ZERO_COST
    )
    return {
        **_focus_identity_columns(
            account_id=fee.account_id,
            region=SAVINGS_PLAN_GLOBAL_REGION,
            availability_zone=None,
            service=service,
            resource_id=fee.commitment_arn,
            resource_name=commitment.name,
            resource_type=_commitment_resource_type(commitment),
            tags=tuple(sorted(commitment.tags.items())),
            accounts=accounts,
        ),
        **_sku_columns(identity, region=region, unit=_UNIT_SPEND, rate=_ZERO_COST),
        SERVICE_CODE: fee.product_code,
        USAGE_TYPE: commitment_usage_type(fee),
        PLAN_AMOUNT: _quantize(unused),
        PLAN_HOURS: _ONE_HOUR,
        "ChargeCategory": _CHARGE_CATEGORY_USAGE,
        "ChargeDescription": charge_description(
            service_name=service.name,
            meter=identity.sku_meter,
            region_name=focus_region_name(region) if region else "",
            resource_name=commitment.name,
        ),
        "ChargeFrequency": _FREQUENCY_USAGE_BASED,
        "ChargePeriodStart": fee.usage_start,
        "ChargePeriodEnd": fee.usage_end,
        "PricingCategory": _PRICING_CATEGORY_COMMITTED,
        "PricingUnit": _UNIT_SPEND,
        "PricingQuantity": _quantize(unused),
        "ListUnitPrice": _ZERO_COST,
        "PricingCurrencyListUnitPrice": _ZERO_COST,
        "ListCost": _ZERO_COST,
        "ContractedUnitPrice": _ZERO_COST,
        "PricingCurrencyContractedUnitPrice": _ZERO_COST,
        "ContractedCost": _ZERO_COST,
        "BilledCost": _ZERO_COST,
        "EffectiveCost": _quantize(unused),
        "PricingCurrencyEffectiveCost": _quantize(unused),
        "CommitmentDiscountCategory": _DISCOUNT_CATEGORY_SPEND,
        "CommitmentDiscountId": fee.commitment_arn,
        "CommitmentDiscountName": commitment.name or commitment.commitment_id,
        "CommitmentDiscountType": _commitment_type(commitment),
        "CommitmentDiscountStatus": _STATUS_UNUSED,
        "CommitmentDiscountQuantity": _quantize(unused),
        "CommitmentDiscountUnit": _UNIT_SPEND,
    }


def _purchase_row_values(
    fee: CommitmentFeeRow,
    commitment: Commitment,
    *,
    charge_frequency: str,
    quantity: Decimal,
    accounts: Mapping[str, ResolvedAccount],
    x_operation: str | None = None,
) -> dict[str, Any]:
    """Render one commitment cash fee as a FOCUS "Purchase" row.

    FOCUS splits the two halves of a commitment's economics: the cash leaves on
    the purchase row (``BilledCost``) while the amortized value is recognized on
    the usage rows that consumed it (``EffectiveCost``). The purchase row's own
    ``EffectiveCost``, ``ListCost`` and ``ContractedCost`` are therefore zero,
    with unit prices to match so the per-row metric identities still hold.

    Args:
        fee: The ``Fee`` / ``RIFee`` / ``SavingsPlanUpfrontFee`` /
            ``SavingsPlanRecurringFee`` row carrying the cash amount.
        commitment: The commitment the fee belongs to.
        charge_frequency: ``"One-Time"`` or ``"Recurring"``.
        quantity: ``PricingQuantity``/``CommitmentDiscountQuantity``: the
            commitment quantity paid for (or per charge period, when recurring).
        accounts: Resolved scenario accounts.
        x_operation: The covered usage's AWS operation, for a reservation's
            monthly fee. AWS leaves it blank on every other commitment fee.

    Returns:
        The row's FOCUS column values.
    """
    identity = _commitment_sku_identity(commitment)
    service = _commitment_service(commitment)
    region = _commitment_region(commitment)
    unit = _commitment_discount_unit(commitment)
    is_hourly_plan_fee = fee.line_item_type == "SavingsPlanRecurringFee"
    return {
        **_focus_identity_columns(
            account_id=fee.account_id,
            region=SAVINGS_PLAN_GLOBAL_REGION if is_hourly_plan_fee else region,
            availability_zone=(
                commitment.availability_zone
                if isinstance(commitment, ReservedInstanceCommitment)
                else None
            ),
            service=service,
            resource_id=fee.commitment_arn,
            resource_name=commitment.name,
            resource_type=_commitment_resource_type(commitment),
            tags=tuple(sorted(commitment.tags.items())),
            accounts=accounts,
        ),
        **_sku_columns(identity, region=region, unit=unit, rate=_ZERO_COST),
        SERVICE_CODE: fee.product_code,
        USAGE_TYPE: commitment_usage_type(fee),
        OPERATION: x_operation,
        PLAN_AMOUNT: _quantize(fee.unblended_cost) if is_hourly_plan_fee else None,
        PLAN_HOURS: _ONE_HOUR if is_hourly_plan_fee else None,
        "ChargeCategory": _CHARGE_CATEGORY_PURCHASE,
        "ChargeDescription": charge_description(
            service_name=service.name,
            meter=identity.sku_meter,
            region_name=focus_region_name(region) if region else "",
            resource_name=commitment.name,
        ),
        "ChargeFrequency": charge_frequency,
        "ChargePeriodStart": fee.usage_start,
        "ChargePeriodEnd": fee.usage_end,
        "PricingCategory": _DEFAULT_PRICING_CATEGORY,
        "PricingUnit": unit,
        "PricingQuantity": _quantize(quantity),
        "ListUnitPrice": _ZERO_COST,
        "PricingCurrencyListUnitPrice": _ZERO_COST,
        "ListCost": _ZERO_COST,
        "ContractedUnitPrice": _ZERO_COST,
        "PricingCurrencyContractedUnitPrice": _ZERO_COST,
        "ContractedCost": _ZERO_COST,
        "BilledCost": _quantize(fee.unblended_cost),
        "EffectiveCost": _ZERO_COST,
        "PricingCurrencyEffectiveCost": _ZERO_COST,
        "CommitmentDiscountCategory": _commitment_discount_category(commitment),
        "CommitmentDiscountId": fee.commitment_arn,
        "CommitmentDiscountName": commitment.name or commitment.commitment_id,
        "CommitmentDiscountType": _commitment_type(commitment),
        "CommitmentDiscountQuantity": _quantize(quantity),
        "CommitmentDiscountUnit": unit,
    }


def _reserved_normalized_units(commitment: ReservedInstanceCommitment, hours: int) -> Decimal:
    """Return the normalized units a reservation provides over ``hours``."""
    factor = unit_normalization_factor(
        commitment.service,
        commitment.instance_type,
        multi_az=(commitment.deployment_option == "Multi-AZ"),
    )
    return Decimal(commitment.count) * factor * hours


def _window_rows(
    result: WindowAllocationResult,
    *,
    context: _CommitmentRenderContext,
    tags_by_interval: Mapping[int, tuple[tuple[str, str], ...]],
    accounts: Mapping[str, ResolvedAccount],
    resources: Mapping[int, Resource],
) -> list[dict[str, Any]]:
    """Turn one window's allocation into FOCUS rows, in a deterministic order.

    Order is: allocated usage rows in the allocator's own order, then every
    unused-commitment row, then the window's purchase rows. Savings Plan
    negation rows are skipped on purpose -- FOCUS expresses a commitment
    discount directly (``BilledCost = 0``, ``EffectiveCost`` from the plan)
    rather than as a covered line plus a cancelling one, so emitting them would
    double-count the discount. A scenario discount moves a row's own cost
    columns; it never adds or removes a row.

    Args:
        result: The window's :class:`~curgen.commitments.engine.WindowAllocationResult`.
        context: Per-run commitment rendering state.
        tags_by_interval: Tags in force for each interval.
        accounts: Resolved scenario accounts.
        resources: The resource behind each interval, for display names.

    Returns:
        The window's FOCUS column dicts, ready to be tabulated.
    """
    rows: list[dict[str, Any]] = []
    for allocated in result.allocated_rows:
        if allocated.line_item_type == "SavingsPlanNegation":
            continue
        rows.append(
            _discounted(
                _usage_row_values(
                    allocated,
                    context=context,
                    tags_by_interval=tags_by_interval,
                    accounts=accounts,
                    resources=resources,
                ),
                context.discount,
                service=_usage_discount_service(allocated, context),
            )
        )

    for tally in result.ri_tallies:
        unused_fee = tally.unused_recurring_fee + tally.unused_amortized_upfront_fee
        if tally.unused_normalized_units <= _ZERO_COST and unused_fee <= _ZERO_COST:
            continue
        commitment = context.commitments_by_id[tally.commitment_id]
        assert isinstance(commitment, ReservedInstanceCommitment)
        rows.append(
            _discounted(
                _unused_ri_row_values(tally, commitment, accounts=accounts),
                context.discount,
                service=_commitment_discount_service(commitment),
            )
        )

    for fee in result.sp_recurring_fee_rows:
        unused = (fee.sp_total_commitment_to_date or _ZERO_COST) - (
            fee.sp_used_commitment or _ZERO_COST
        )
        if unused <= _ZERO_COST:
            continue
        commitment = context.commitments_by_id[fee.commitment_id]
        assert isinstance(commitment, SavingsPlanCommitment)
        rows.append(
            _discounted(
                _unused_sp_row_values(fee, commitment, accounts=accounts),
                context.discount,
                service=_commitment_discount_service(commitment),
            )
        )

    for fee in result.sp_recurring_fee_rows:
        if fee.unblended_cost <= _ZERO_COST:
            continue
        commitment = context.commitments_by_id[fee.commitment_id]
        assert isinstance(commitment, SavingsPlanCommitment)
        rows.append(
            _discounted(
                _purchase_row_values(
                    fee,
                    commitment,
                    charge_frequency=_FREQUENCY_RECURRING,
                    quantity=fee.sp_total_commitment_to_date or _ZERO_COST,
                    accounts=accounts,
                ),
                context.discount,
                service=_commitment_discount_service(commitment),
            )
        )

    for fee in result.upfront_fee_rows:
        commitment = context.commitments_by_id[fee.commitment_id]
        # A reservation received in an exchange lasts only until the old one would
        # have ended.
        term_hours = (
            commitment.lease_hours
            if isinstance(commitment, ReservedInstanceCommitment)
            else CommitmentTerm(fee.lease_contract_length).hours
        )
        if isinstance(commitment, ReservedInstanceCommitment):
            quantity = _reserved_normalized_units(commitment, term_hours)
        else:
            quantity = (fee.sp_total_commitment_to_date or _ZERO_COST) * Decimal(term_hours)
        values = _discounted(
            _purchase_row_values(
                fee,
                commitment,
                charge_frequency=_FREQUENCY_ONE_TIME,
                quantity=quantity,
                accounts=accounts,
            ),
            context.discount,
            service=_commitment_discount_service(commitment),
        )
        if fee.line_item_type == "Fee":
            # An upfront reservation payment buys the rest of the term and bills
            # under its own invoice, as in CUR 2.0.
            values["ChargePeriodEnd"] = fee.commitment_start_time + timedelta(hours=term_hours)
            values["InvoiceId"] = invoice_id_for(
                context.seed, fee.usage_start, bill_type="Purchase"
            )
        rows.append(values)

    return rows


def _monthly_ri_purchase_rows(
    fee_rows: Sequence[CommitmentFeeRow],
    *,
    context: _CommitmentRenderContext,
    accounts: Mapping[str, ResolvedAccount],
    observed_operations: Mapping[str, str],
) -> list[dict[str, Any]]:
    """Render a billing period's monthly reservation fees as ``Purchase``/``Recurring`` rows.

    AWS bills an active reservation once per calendar month, so one row per
    reservation per period -- rather than one per hour -- is both the shape AWS
    emits and the smallest representation. Only reservations with cash due are
    emitted; an All Upfront reservation's ``RIFee`` carries no recurring fee, and
    its cash already left on the one-time ``Fee`` row.

    Args:
        fee_rows: The period's ``RIFee`` rows.
        context: Per-run commitment rendering state.
        accounts: Resolved scenario accounts.
        observed_operations: Commitment ARN to the AWS operation of the usage it
            covered this period, which CUR 2.0 puts on the fee row too.

    Returns:
        The FOCUS column dicts, one per fee with cash due.
    """
    rows: list[dict[str, Any]] = []
    for fee in fee_rows:
        if fee.unblended_cost <= _ZERO_COST:
            continue
        commitment = context.commitments_by_id[fee.commitment_id]
        assert isinstance(commitment, ReservedInstanceCommitment)
        rows.append(
            _discounted(
                _purchase_row_values(
                    fee,
                    commitment,
                    charge_frequency=_FREQUENCY_RECURRING,
                    quantity=fee.ri_total_reserved_normalized_units or _ZERO_COST,
                    accounts=accounts,
                    x_operation=observed_operations.get(fee.commitment_arn)
                    or _reservation_operation(commitment),
                ),
                context.discount,
                service=_commitment_discount_service(commitment),
            )
        )
    return rows


def _marketplace_row_values(
    charge: MarketplaceCharge, *, accounts: Mapping[str, ResolvedAccount], invoice_id: str
) -> dict[str, Any]:
    """Render one AWS Marketplace charge as a FOCUS row.

    The seller is the service provider; AWS issues the invoice. An hourly
    subscription's charge is ``Usage`` in the subscription's region; a monthly
    fee is a recurring account-level ``Purchase`` with no region. No commitment
    applies, so every cost metric starts as the charged amount;
    :func:`_discounted` moves it to the agreed rate when the scenario opts
    Marketplace into its discount.

    Args:
        charge: One hour of an hourly subscription, or one monthly fee.
        accounts: Resolved scenario accounts.
        invoice_id: The Marketplace invoice ID for this subscription and charge.

    Returns:
        The row's FOCUS column values.
    """
    subscription = charge.subscription
    hourly = subscription.pricing is MarketplacePricing.HOURLY
    meter = _METER_MARKETPLACE_USAGE if hourly else _METER_MARKETPLACE_SUBSCRIPTION
    unit = "Hours" if hourly else "Months"
    region = subscription.region if hourly else None
    service = FocusServiceInfo(
        subscription.product_name,
        _MARKETPLACE_SERVICE_CATEGORY,
        _MARKETPLACE_SERVICE_SUBCATEGORY,
    )
    attributes = {"product_code": subscription.product_code, "seller": subscription.seller}
    identity = _SkuIdentity(
        sku_id=_stable_sku_id(service.name, meter, attributes),
        sku_meter=meter,
        sku_details=_sku_price_details(meter, attributes),
    )
    amount = _quantize(charge.amount)
    quantity = _quantize(Decimal(1))
    values: dict[str, Any] = {
        **_focus_identity_columns(
            account_id=subscription.account_id,
            region=region,
            availability_zone=None,
            service=service,
            resource_id=None,
            resource_name=None,
            resource_type=None,
            tags=subscription.tags,
            accounts=accounts,
        ),
        **_sku_columns(identity, region=region, unit=unit, rate=amount),
        "HostProviderName": None,
        "ServiceProviderName": subscription.seller,
        SERVICE_CODE: subscription.product_code,
        OPERATION: aws_operation(subscription) or None,
        USAGE_TYPE: aws_usage_type(subscription) or None,
        "ChargeCategory": _CHARGE_CATEGORY_USAGE if hourly else _CHARGE_CATEGORY_PURCHASE,
        "ChargeDescription": charge_description(
            service_name=service.name,
            meter=meter,
            region_name=focus_region_name(region) if region else "",
        ),
        "ChargeFrequency": _FREQUENCY_USAGE_BASED if hourly else _FREQUENCY_RECURRING,
        "ChargePeriodStart": charge.start,
        "ChargePeriodEnd": charge.end,
        "InvoiceId": invoice_id,
        "PricingCategory": _DEFAULT_PRICING_CATEGORY,
        "PricingUnit": unit,
        "PricingQuantity": quantity,
        "ListUnitPrice": amount,
        "PricingCurrencyListUnitPrice": amount,
        "ListCost": amount,
        "ContractedUnitPrice": amount,
        "PricingCurrencyContractedUnitPrice": amount,
        "ContractedCost": amount,
        "BilledCost": amount,
        "EffectiveCost": amount,
        "PricingCurrencyEffectiveCost": amount,
    }
    if hourly:
        values["ConsumedQuantity"] = quantity
        values["ConsumedUnit"] = unit
    return values


def _adjustment_row_values(
    record: AdjustmentRecord,
    *,
    accounts: Mapping[str, ResolvedAccount],
    marketplace: Mapping[str, tuple[str, str]],
    invoice_id: str,
) -> dict[str, Any]:
    """Render one adjustment record as FOCUS columns.

    FOCUS expresses the three adjustments directly as charge categories:
    ``Credit``, ``Adjustment`` (a refund) and ``Tax``. The record's amount is
    every cost metric: nothing was consumed at a price, so the unit prices,
    quantities and SKU columns stay null, and ``ChargeFrequency`` is
    ``One-Time`` for all three. The charge period is the one CUR 2.0 writes.

    Args:
        record: The computed adjustment record.
        accounts: Resolved scenario accounts.
        marketplace: Marketplace product code -> ``(seller, product name)``, so
            a Marketplace row keeps the listing's identity.
        invoice_id: The invoice this row bills under.

    Returns:
        The row's FOCUS column values.
    """
    listing = marketplace.get(record.product_code)
    if listing is None:
        service = focus_service_info(record.product_code)
    else:
        _, product_name = listing
        service = FocusServiceInfo(
            product_name,
            _MARKETPLACE_SERVICE_CATEGORY,
            _MARKETPLACE_SERVICE_SUBCATEGORY,
        )
    amount = _quantize(record.amount)
    charge_start, charge_end = record.charge_period
    values: dict[str, Any] = {
        **_focus_identity_columns(
            account_id=record.account_id,
            region=None,
            availability_zone=None,
            service=service,
            resource_id=record.resource_id,
            resource_name=None,
            resource_type=None,
            tags=None,
            accounts=accounts,
        ),
        SERVICE_CODE: record.product_code,
        "ChargeCategory": _ADJUSTMENT_CHARGE_CATEGORY[record.category],
        "ChargeDescription": record.description,
        "ChargeFrequency": _FREQUENCY_ONE_TIME,
        "ChargePeriodStart": charge_start,
        "ChargePeriodEnd": charge_end,
        "InvoiceId": invoice_id,
        "BilledCost": amount,
        "EffectiveCost": amount,
        "ListCost": amount,
        "ContractedCost": amount,
        "PricingCurrencyEffectiveCost": amount,
    }
    if listing is not None:
        values["HostProviderName"] = None
        values["ServiceProviderName"] = listing[0]
    return values


def _support_row_values(
    charge: SupportCharge,
    policy: SupportPolicy,
    discount: DiscountPolicy | None,
    *,
    accounts: Mapping[str, ResolvedAccount],
    usage_start: datetime,
    usage_end: datetime,
) -> dict[str, Any]:
    """Render one billing period's AWS Support fee as FOCUS columns.

    AWS Support bills a monthly percentage of the period's gross AWS charges,
    so the row is ``Usage``/``Usage-Based`` at a standard rate with quantity
    ``1`` ``Months``. The gross plan fee is every cost metric before discount:
    :func:`_discounted` then moves the contracted, billed and effective figures
    to the net fee while list cost and list unit price stay at the gross fee.
    The row carries no resource or commitment identity and sits outside the
    credit, refund and tax bases, as in CUR 2.0.

    Args:
        charge: The period's computed support charge.
        policy: The resolved support policy, for account, product and service.
        discount: The scenario's resolved discount, or ``None``.
        accounts: Resolved scenario accounts.
        usage_start: Start of the charge period.
        usage_end: Exclusive end of the charge period.

    Returns:
        The row's FOCUS column values, with any discount applied.
    """
    product = focus_service_info(policy.product_code)
    # CUR writes the plan's product name as the line item description; use it
    # as the FOCUS service name too, since Enterprise On-Ramp shares its product
    # code with Enterprise.
    service = FocusServiceInfo(policy.product_name, product.category, product.subcategory)
    meter = _METER_SUPPORT
    attributes = {"product_code": policy.product_code, "plan": policy.plan.value}
    identity = _SkuIdentity(
        sku_id=_stable_sku_id(service.name, meter, attributes),
        sku_meter=meter,
        sku_details=_sku_price_details(meter, attributes),
    )
    amount = _quantize(charge.fee)
    quantity = _quantize(Decimal(1))
    unit = _SUPPORT_PRICING_UNIT
    values: dict[str, Any] = {
        **_focus_identity_columns(
            account_id=policy.billing_account,
            region=None,
            availability_zone=None,
            service=service,
            resource_id=None,
            resource_name=None,
            resource_type=None,
            tags=None,
            accounts=accounts,
        ),
        **_sku_columns(identity, region=None, unit=unit, rate=amount),
        SERVICE_CODE: policy.product_code,
        OPERATION: _SUPPORT_OPERATION,
        USAGE_TYPE: SUPPORT_USAGE_TYPE,
        "ChargeCategory": _DEFAULT_CHARGE_CATEGORY,
        "ChargeDescription": policy.line_item_description,
        "ChargeFrequency": _FREQUENCY_USAGE_BASED,
        "ChargePeriodStart": usage_start,
        "ChargePeriodEnd": usage_end,
        "PricingCategory": _DEFAULT_PRICING_CATEGORY,
        "PricingUnit": unit,
        "PricingQuantity": quantity,
        "ConsumedUnit": unit,
        "ConsumedQuantity": quantity,
        "ListUnitPrice": amount,
        "PricingCurrencyListUnitPrice": amount,
        "ListCost": amount,
        "ContractedUnitPrice": amount,
        "PricingCurrencyContractedUnitPrice": amount,
        "ContractedCost": amount,
        "BilledCost": amount,
        "EffectiveCost": amount,
        "PricingCurrencyEffectiveCost": amount,
    }
    return _discounted(values, discount, service=policy.discount_service_key)


def _discount_rate_expr(discount: DiscountPolicy | None) -> pl.Expr:
    """Return a per-row discount fraction keyed by a usage block's ``resource_type``.

    Args:
        discount: The scenario's resolved discount, or ``None``.

    Returns:
        An expression evaluating to the fraction off the public rate: ``0.0``
        for every row of a run with no discount, otherwise the service's
        override when the scenario declares one, else the default rate.
    """
    if discount is None:
        return pl.lit(0.0, dtype=pl.Float64)
    if discount.service_rates:
        rates = dict(discount.service_rates)
        ec2_rate = rates.get(pricing_service_for_resource_type(_CAPACITY_RESERVATION_TYPE))
        if ec2_rate is not None:
            rates[_CAPACITY_RESERVATION_TYPE] = ec2_rate
        return pl.col("resource_type").replace_strict(
            rates, default=discount.default_rate, return_dtype=pl.Float64
        )
    return pl.lit(discount.default_rate, dtype=pl.Float64)


def _record_frame_costs(
    frame: pl.DataFrame,
    accumulator: BaseCostAccumulator | None,
    period: tuple[datetime, datetime],
    discount: DiscountPolicy | None = None,
    *,
    support_costs: BaseCostAccumulator | None = None,
) -> None:
    """Fold one rendered window's charges into the adjustment and support buckets.

    These frames are the on-demand fast path's rows: every one is AWS usage, so
    the whole charge is credit-eligible and the billing entity is AWS. Rows are
    grouped before they reach Python, so the cost is one accumulator call per
    (account, product code, day).

    FOCUS bills a discount as reduced pricing inside the charge rather than as
    an offsetting row, so a declared discount is applied here, per row, at the
    same rate that prices the row itself: the base a credit or tax is computed
    from is the after-discount charge, identically to CUR 2.0's gross-plus-
    discount-row total. ``support_costs`` receives the opposite, the gross
    ``hourly_cost`` before any discount, because the AWS Support fee base is
    the period's spend before discounts.

    Args:
        frame: A block of rendered row columns (hourly or rolled up to a day).
        accumulator: The run's adjustment accumulator, or ``None`` when the
            scenario declares no adjustments.
        period: The block's billing period ``(start, exclusive end)``.
        discount: The scenario's resolved discount, or ``None``.
        support_costs: The run's gross-charge accumulator the support fee base
            reads, or ``None`` when no support plan is declared.
    """
    if frame.height == 0 or (accumulator is None and support_costs is None):
        return
    columns: dict[str, pl.Expr] = {}
    if accumulator is not None:
        columns["charge"] = pl.col("hourly_cost") * (1.0 - _discount_rate_expr(discount))
    if support_costs is not None:
        columns["support_charge"] = pl.col("hourly_cost")
    grouped_by = frame.with_columns(day=pl.col("usage_start").dt.date(), **columns).group_by(
        ["account_id", "product_code", "day"]
    )
    # Fixed-point: f64 group sums depend on reduction order once hourly
    # charges differ (see :mod:`curgen.exact_sum`).
    if accumulator is not None and support_costs is not None:
        grouped = grouped_by.agg(
            charge=exact_sum(pl.col("charge")),
            support_charge=exact_sum(pl.col("support_charge")),
        )
    elif accumulator is not None:
        grouped = grouped_by.agg(charge=exact_sum(pl.col("charge")))
    else:
        grouped = grouped_by.agg(support_charge=exact_sum(pl.col("support_charge")))
    for row in grouped.iter_rows(named=True):
        if accumulator is not None:
            accumulator.add(
                period_start=period[0],
                account_id=str(row["account_id"]),
                product_code=str(row["product_code"]),
                billing_entity=AWS_BILLING_ENTITY,
                usage_date=row["day"],
                amount=float(row["charge"]),
                eligible=float(row["charge"]),
            )
        if support_costs is not None:
            support_costs.add(
                period_start=period[0],
                account_id=str(row["account_id"]),
                product_code=str(row["product_code"]),
                billing_entity=AWS_BILLING_ENTITY,
                usage_date=row["day"],
                amount=float(row["support_charge"]),
                eligible=0,
            )


def _record_fee_rows(
    fees: Iterable[CommitmentFeeRow],
    accumulator: BaseCostAccumulator | None,
    context: _CommitmentRenderContext,
    *,
    support_costs: BaseCostAccumulator | None = None,
) -> None:
    """Fold period-end commitment fee rows into the adjustment and support buckets.

    Reservations bill their recurring cash once per calendar month, as a
    ``RIFee`` row emitted after the period's windows, so they never reach
    :func:`_record_allocation_costs`. The adjustment base is the after-discount
    fee, at the same rate the rendered ``RIFee`` ``Purchase`` row bills; the
    support base is the gross fee, because the AWS Support fee base is monthly
    spend before discounts.

    Args:
        fees: The period's ``RIFee`` rows from
            :meth:`~curgen.commitments.ri_allocator.PeriodRIAccumulator.finalize`.
        accumulator: The run's adjustment accumulator, or ``None`` when no
            adjustments are declared.
        context: Per-run commitment rendering state, for the discount policy and
            the ledger the fee's rate is resolved from.
        support_costs: The run's gross-charge accumulator the support fee base
            reads, or ``None`` when no support plan is declared.
    """
    for fee in fees:
        period_start = _ensure_utc(fee.usage_start).replace(
            day=1, hour=0, minute=0, second=0, microsecond=0
        )
        if accumulator is not None:
            commitment = context.commitments_by_id.get(fee.commitment_id)
            amount = _net_of_discount(
                fee.unblended_cost,
                context.discount,
                _commitment_discount_service(commitment) if commitment is not None else fee.service,
            )
            eligible = Decimal(0) if fee.line_item_type in _UPFRONT_FEE_LINE_ITEM_TYPES else amount
            accumulator.add(
                period_start=period_start,
                account_id=fee.account_id,
                product_code=fee.product_code,
                billing_entity=AWS_BILLING_ENTITY,
                usage_date=_ensure_utc(fee.usage_start).date(),
                amount=amount,
                eligible=eligible,
            )
        if support_costs is not None:
            support_costs.add(
                period_start=period_start,
                account_id=fee.account_id,
                product_code=fee.product_code,
                billing_entity=AWS_BILLING_ENTITY,
                usage_date=_ensure_utc(fee.usage_start).date(),
                amount=fee.unblended_cost,
                eligible=0,
            )


def _net_of_discount(
    amount: Decimal,
    discount: DiscountPolicy | None,
    service: str,
    *,
    marketplace: bool = False,
) -> Decimal:
    """Return ``amount`` after the scenario's discount for ``service``.

    Args:
        amount: The gross amount, at the public rate.
        discount: The scenario's resolved discount, or ``None``.
        service: The service key to resolve the rate with, exactly as the
            renderer resolves it for the matching row.
        marketplace: Whether the charge is an AWS Marketplace one, whose rate
            only ``discount.include_marketplace`` can set.

    Returns:
        The after-discount amount, or ``amount`` unchanged when no rate applies.
    """
    fraction = _discount_fraction(discount, service, marketplace=marketplace)
    if fraction <= _ZERO_COST:
        return amount
    return amount * (1 - fraction)


def _record_allocation_costs(
    result: WindowAllocationResult,
    accumulator: BaseCostAccumulator | None,
    period: tuple[datetime, datetime],
    context: _CommitmentRenderContext,
    *,
    support_costs: BaseCostAccumulator | None = None,
) -> None:
    """Fold one window's allocation into the adjustment and support buckets.

    The allocator's rows are the same records CUR 2.0 renders, so both
    renderers key identical base costs by (period, account, product code,
    entity, day). Upfront cash fees are billed but are never credit-eligible.

    Each row is netted at the rate its rendered row is discounted at, so a
    credit or tax applies to the after-discount charge. The ``SavingsPlan*``
    pair is exempt, exactly as in CUR 2.0: the covered-usage row and the
    negation cancelling it already reconcile to nothing, so discounting either
    would invent a charge. ``support_costs`` receives each row's gross
    ``unblended_cost`` instead, matching CUR 2.0's gross support fee base.

    Args:
        result: The window's :class:`~curgen.commitments.engine.WindowAllocationResult`.
        accumulator: The run's adjustment accumulator, or ``None`` when no
            adjustments are declared.
        period: The window's billing period ``(start, exclusive end)``.
        context: Per-run commitment rendering state, for the discount policy and
            the ledger each row's rate is resolved from.
        support_costs: The run's gross-charge accumulator the support fee base
            reads, or ``None`` when no support plan is declared.
    """
    if accumulator is None and support_costs is None:
        return
    buckets: dict[tuple[str, str, Any], list[Decimal]] = {}
    support_buckets: dict[tuple[str, str, Any], Decimal] = {}
    rows: list[AllocatedUsageRow | CommitmentFeeRow] = [
        *result.allocated_rows,
        *result.sp_recurring_fee_rows,
        *result.upfront_fee_rows,
    ]
    for row in rows:
        key = (row.account_id, row.product_code, _ensure_utc(row.usage_start).date())
        if accumulator is not None:
            amount = _net_of_discount(
                row.unblended_cost,
                None
                if row.line_item_type in _DISCOUNT_EXEMPT_LINE_ITEM_TYPES
                else context.discount,
                _allocation_discount_service(row, context),
            )
            bucket = buckets.setdefault(key, [Decimal(0), Decimal(0)])
            bucket[0] += amount
            if row.line_item_type not in _UPFRONT_FEE_LINE_ITEM_TYPES:
                bucket[1] += amount
            if isinstance(row, AllocatedUsageRow):
                accumulator.note_resource(row.account_id, row.product_code, row.resource_id)
        if support_costs is not None:
            support_buckets[key] = support_buckets.get(key, Decimal(0)) + row.unblended_cost
    for key in sorted(buckets):
        account_id, product_code, day = key
        charge, eligible = buckets[key]
        assert accumulator is not None
        accumulator.add(
            period_start=period[0],
            account_id=account_id,
            product_code=product_code,
            billing_entity=AWS_BILLING_ENTITY,
            usage_date=day,
            amount=charge,
            eligible=eligible,
        )
    for key in sorted(support_buckets):
        account_id, product_code, day = key
        assert support_costs is not None
        support_costs.add(
            period_start=period[0],
            account_id=account_id,
            product_code=product_code,
            billing_entity=AWS_BILLING_ENTITY,
            usage_date=day,
            amount=support_buckets[key],
            eligible=0,
        )


def _allocation_discount_service(
    row: AllocatedUsageRow | CommitmentFeeRow, context: _CommitmentRenderContext
) -> str:
    """Return the service key an allocator row's discount rate is resolved with.

    This is the same key the renderer uses for the row's cost columns (see
    :func:`_usage_discount_service`), so the base a credit or tax is computed
    from is the amount the FOCUS row actually bills.
    """
    if isinstance(row, AllocatedUsageRow):
        return _usage_discount_service(row, context)
    commitment = context.commitments_by_id.get(row.commitment_id)
    return _commitment_discount_service(commitment) if commitment is not None else row.service


def _billed_resources(frame: pl.DataFrame) -> set[tuple[str, str, str]]:
    """The ``(account, product code, resource)`` triples a run's intervals bill."""
    rows = (
        frame.filter(pl.col("resource_id") != "")
        .select("account_id", "product_code", "resource_id")
        .unique()
    )
    return {
        (str(account), str(product), str(resource))
        for account, product, resource in rows.iter_rows()
    }


def _build_commitment_focus_table(
    rows: Sequence[dict[str, Any]],
    *,
    billing_period: tuple[datetime, datetime],
    invoice_id: str,
    row_offset: int,
) -> pa.Table:
    """Tabulate FOCUS column dicts into one table with the full pinned schema.

    A row may carry its own ``InvoiceId`` (a refund, Marketplace or Marketplace
    tax row bills under its own invoice); otherwise it takes ``invoice_id``,
    the plain monthly AWS invoice. ``InvoiceDetailId`` is unique across the
    period's file and uses the row's own invoice ID.

    Args:
        rows: Rendered FOCUS column dicts for this block.
        billing_period: The calendar month's ``(start, exclusive end)``.
        invoice_id: Deterministic invoice ID for the plain monthly AWS bill.
        row_offset: Rows already emitted earlier in this period's file, so
            ``InvoiceDetailId`` keeps counting across blocks.

    Returns:
        A pyarrow table with the schema of :func:`_render_schema`.
    """
    schema = _render_schema()
    n = len(rows)
    period_start = _ensure_utc(billing_period[0])
    period_end = _ensure_utc(billing_period[1])
    data: dict[str, Any] = {}
    for field in schema:
        values = [row.get(field.name) for row in rows]
        data[field.name] = (
            values if any(value is not None for value in values) else pa.nulls(n, type=field.type)
        )
    data["BillingPeriodStart"] = [period_start] * n
    data["BillingPeriodEnd"] = [period_end] * n
    invoice_ids = [row.get("InvoiceId") or invoice_id for row in rows]
    data["InvoiceId"] = invoice_ids
    data["InvoiceDetailId"] = [
        f"{row_invoice}-{ordinal:08d}"
        for row_invoice, ordinal in zip(
            invoice_ids, range(row_offset + 1, row_offset + n + 1), strict=True
        )
    ]
    return pa.Table.from_pydict(data, schema=schema)


class FocusObserver(Observer):
    """Observer that renders the billing-interval ledger into FOCUS Parquet.

    Ledger-driven like :class:`~curgen.observers.cur2.CUR2Observer`: no
    per-event work, all rendering happens in :meth:`finalize` from the
    director's closed, billable intervals. Must never read ``usage_type`` or
    ``operation`` — see :func:`curgen.expansion.get_interval_focus_metadata`.

    One Parquet file is written per requested FOCUS spec version, all projected
    from the same expanded ledger, so adding a version adds files but never a
    second allocator or render pass.

    With ``output.split_cost_allocation`` on, each container host charge is
    replaced by its per-pod or per-task charges (see :mod:`curgen.focus_split`)
    as the period's tables stream past. Off, or with no container host in the
    run, that code never runs.

    Declared credits, refunds and tax are rendered as ``Credit``,
    ``Adjustment`` and ``Tax`` rows after each period's other rows, computed by
    the shared function in :mod:`curgen.adjustments` from the same base costs
    CUR 2.0 and ground truth feed it. A run with no declared adjustments never
    builds the accumulator, so its output is byte-identical to before.

    Attributes:
        output_dir: Directory where the FOCUS output will be written.
        world_state: Reference to the shared WorldState container.
        pricing_loader: Loader for AWS pricing data.
        interval_ledger: The interval ledger holding closed billing intervals.
        commitment_ledger: The director's Reserved Instances and Savings Plans.
        commitment_pricing: Optional provider of published commitment rates;
            built lazily at finalize only when the ledger is non-empty.
        versions: The FOCUS spec versions this observer writes, canonical order.
        granularity: ``"hourly"`` or ``"daily"`` rows in those files.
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
        versions: Sequence[str] | None = None,
        granularity: str | None = None,
        jobs: int | None = None,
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
            commitment_ledger: The director's commitment ledger. Defaults to an
                empty ledger so callers that only render on-demand usage are
                unaffected.
            commitment_pricing: Optional pre-built commitment pricing provider.
                When omitted, one is created lazily at finalize time, and only
                if the commitment ledger is non-empty, so a commitment-free run
                never touches the commitment pricing artifact.
            versions: FOCUS spec versions to write. ``None`` (the default)
                uses ``scenario.output.focus_versions``. Validated once here so
                a file is never written under an unsupported version.
            granularity: ``"hourly"`` or ``"daily"`` FOCUS rows. ``None`` (the
                default) uses ``scenario.output.focus_granularity``.
            jobs: Worker threads that render row chunks at finalize; ``None``
                picks a default (see :func:`curgen.parallel.resolve_jobs`).
                The output is identical for every value.

        Raises:
            ValueError: If ``versions`` is empty or names an unsupported
                version, or if ``granularity`` is not a supported value.
        """
        super().__init__(output_dir, world_state)
        self._jobs = resolve_jobs(jobs)
        self.pricing_loader = pricing_loader
        self.interval_ledger = interval_ledger
        self.commitment_ledger = commitment_ledger or CommitmentLedger()
        self._commitment_pricing = commitment_pricing
        requested = list(versions if versions is not None else scenario.output.focus_versions)
        self.versions: tuple[str, ...] = tuple(normalize_focus_versions(requested))
        requested_granularity = (
            granularity if granularity is not None else scenario.output.focus_granularity
        )
        if requested_granularity not in _FOCUS_GRANULARITIES:
            raise ValueError(
                f"Unknown FOCUS granularity {requested_granularity!r}; "
                f"supported: {', '.join(_FOCUS_GRANULARITIES)}"
            )
        self.granularity: str = requested_granularity
        #: Codec and level for this run's FOCUS data files, from
        #: ``output.focus.compression`` (zstd-7 by default).
        self._write_settings = settings_for_compression(scenario.output.focus.compression)
        self._seed = scenario.seed
        self._split_cost_allocation = scenario.output.split_cost_allocation
        sim_start = _ensure_utc(scenario.simulation.start_date)
        sim_end = sim_start + timedelta(hours=scenario.simulation.duration_hours)
        self._sim_start = sim_start
        self._sim_end = sim_end
        self._billing_periods = calendar_billing_periods(sim_start, sim_end)
        self._accounts: dict[str, ResolvedAccount] = resolve_accounts(scenario.simulation.accounts)
        # Kept for callers/tests that read the effective payer map directly;
        # derived from the resolver so both views cannot drift apart.
        self._payer_account_ids: dict[str, str] = {
            account_id: resolved.payer_id for account_id, resolved in self._accounts.items()
        }
        self._marketplace: tuple[MarketplaceSubscription, ...] = resolve_marketplace_subscriptions(
            scenario
        )
        #: Marketplace product code -> (seller, product name), so an adjustment
        #: row on a listing keeps that listing's service identity.
        self._marketplace_products: dict[str, tuple[str, str]] = {
            subscription.product_code: (subscription.seller, subscription.product_name)
            for subscription in self._marketplace
        }
        #: Declared credits, refunds and tax entries (see :mod:`curgen.adjustments`).
        self._adjustments = resolve_adjustments(scenario)
        #: Remaining credit balances, carried from period to period.
        self._adjustment_state = initial_state(self._adjustments)
        # Resolved once, exactly like the Marketplace subscriptions above, so
        # every charge of the run is discounted at the same rate and the policy
        # object is shared by the on-demand and commitment rendering paths.
        self._discount: DiscountPolicy | None = resolve_discount(scenario)
        #: The scenario's AWS Support plan, or ``None``. When set, each billing
        #: period gains one plan-fee Usage row; a scenario without a ``support``
        #: block (or with ``plan: none``) resolves to ``None`` and its output is
        #: byte-identical to before.
        self._support: SupportPolicy | None = resolve_support(scenario)

    def invoice_id(self, period_start: datetime) -> str:
        """Deterministic invoice ID for the plain monthly AWS bill.

        Args:
            period_start: Start of the billing period (first of the month).

        Returns:
            The period's stable 10-digit invoice ID.
        """
        return invoice_id_for(self._seed, period_start)

    def _marketplace_invoice_id(
        self, period_start: datetime, subscription: MarketplaceSubscription
    ) -> str:
        """Invoice ID for a Marketplace charge, matching CUR 2.0's row.

        Monthly fees bill under the ``Purchase`` invoice for the seller; hourly
        usage bills under the default ``Anniversary`` Marketplace invoice.
        """
        return invoice_id_for(
            self._seed,
            period_start,
            bill_type="Purchase" if subscription.pricing is MarketplacePricing.MONTHLY else None,
            billing_entity=MARKETPLACE_BILLING_ENTITY,
            seller=subscription.seller,
        )

    def _adjustment_invoice_id(self, period_start: datetime, record: AdjustmentRecord) -> str:
        """Invoice ID for an adjustment row, matching CUR 2.0's row."""
        if record.category is AdjustmentCategory.REFUND:
            return invoice_id_for(self._seed, period_start, bill_type="Refund")
        if record.billing_entity == MARKETPLACE_BILLING_ENTITY:
            listing = self._marketplace_products.get(record.product_code)
            seller = listing[0] if listing is not None else None
            return invoice_id_for(
                self._seed,
                period_start,
                billing_entity=MARKETPLACE_BILLING_ENTITY,
                seller=seller,
            )
        return self.invoice_id(period_start)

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
        """Render all closed billable intervals, one file per version per period.

        Expands the ledger's closed intervals into hourly rows and decorates
        them with bill/charge/service columns. The hourly granularity (the
        default) writes every one-hour row as it is; the daily granularity rolls
        each one-hour charge period up to its UTC day first, independently of
        whether CUR 2.0 aggregated anything. Either way, each calendar month's
        rows go to ``focus/data/BILLING_PERIOD=YYYY-MM/`` plus a manifest under
        ``focus/metadata/BILLING_PERIOD=YYYY-MM/``. A row belongs to the month
        its charge starts in. Every month the run touches gets a file, empty
        or not, and every requested spec version gets its own file and
        manifest from the same rendered chunk. The caveat README is written
        once alongside the partitions and names the versions written.

        An empty commitment ledger takes the on-demand-only fast path, which is
        byte-for-byte what this renderer emitted before commitments existed:
        no pricing provider, no allocator, and the seven
        ``CommitmentDiscount*`` columns null on every row. A non-empty ledger
        routes each period through :meth:`_commitment_period_tables` instead.
        """
        intervals = apply_usage_tiers(
            [i for i in self.interval_ledger.closed_intervals if i.is_billable],
            self.pricing_loader,
        )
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
        # Keyed by interval because a reused name gives two resources one ID.
        world_resources = self.world_state.resources
        resources_by_interval = {
            idx: world_resources[interval.world_id]
            for idx, interval in enumerate(intervals)
            if interval.world_id in world_resources
        }

        # One accumulator for the whole run when the scenario declares
        # adjustments: credits carry across periods, and a refund naming a
        # resource is validated against every period before anything is
        # written. A run without adjustments keeps the untouched fast path.
        accumulator: BaseCostAccumulator | None = (
            None if self._adjustments.is_empty else BaseCostAccumulator()
        )
        #: Gross AWS charges, one accumulator for the whole run. Built only when
        #: a support plan is declared: the fee is a monthly figure, so every
        #: period's base has to be summed until that period is complete.
        support_costs: BaseCostAccumulator | None = (
            None if self._support is None else BaseCostAccumulator()
        )
        allocator = self._build_split_allocator(intervals, anchored)
        if allocator is not None:
            width = min(width, _SPLIT_WINDOW_WIDTH)
        if accumulator is not None:
            validate_refund_resources(self._adjustments, _billed_resources(anchored))

        if self.commitment_ledger.is_empty:
            line_items = _render_line_items(
                anchored,
                tags_by_interval=tags_by_interval,
                accounts=self._accounts,
                resources=resources_by_interval,
                discount=self._discount,
            )
            anchored = anchored.with_row_index(_ITEM_INDEX)
            for period in self._billing_periods:
                if self.granularity == "daily":
                    tables: Iterable[_RenderedTable] = self._daily_usage_tables(
                        period,
                        anchored,
                        width,
                        line_items=line_items,
                        accumulator=accumulator,
                        support_costs=support_costs,
                        allocator=allocator,
                    )
                else:
                    windows = iter_hourly_windows(
                        anchored,
                        period[0],
                        period[1],
                        width,
                        row_columns=[*_ROW_COLUMNS, _ITEM_INDEX],
                        sort_key=_HOURLY_SORT_KEY,
                    )
                    if accumulator is not None or support_costs is not None:
                        windows = self._accumulating_windows(
                            windows, accumulator, period, support_costs=support_costs
                        )
                    rendered = _iter_focus_tables(
                        rechunk(windows, _RENDER_CHUNK_ROWS),
                        line_items=line_items,
                        billing_period=period,
                        invoice_id=self.invoice_id(period[0]),
                        row_offset=0,
                        jobs=self._jobs,
                    )
                    tables = self._hourly_usage_tables(rendered, allocator)
                self._write_period(
                    period,
                    self._period_tables(
                        period,
                        tables,
                        accumulator=accumulator,
                        support_costs=support_costs,
                        renumber=allocator is not None,
                    ),
                )

            write_focus_thinness_readme(
                self.output_dir / _FOCUS_OUTPUT_DIRNAME,
                self.versions,
                has_marketplace=bool(self._marketplace),
                has_adjustments=not self._adjustments.is_empty,
                has_discount=self._discount is not None,
                discounts_marketplace=bool(self._discount and self._discount.include_marketplace),
                has_split_charges=allocator is not None,
                has_support=self._support is not None,
            )
            return

        context = self._build_commitment_context(intervals)
        commitment_width = width if anchored.height else max(width, _COMMITMENT_IDLE_WINDOW)
        for period in self._billing_periods:
            tables = self._commitment_period_tables(
                period,
                commitment_width,
                context,
                tags_by_interval=tags_by_interval,
                resources=resources_by_interval,
                accumulator=accumulator,
                support_costs=support_costs,
                allocator=allocator,
            )
            self._write_period(
                period,
                self._period_tables(
                    period,
                    tables,
                    accumulator=accumulator,
                    support_costs=support_costs,
                    renumber=allocator is not None,
                ),
            )

        write_focus_thinness_readme(
            self.output_dir / _FOCUS_OUTPUT_DIRNAME,
            self.versions,
            has_commitments=True,
            has_marketplace=bool(self._marketplace),
            has_adjustments=not self._adjustments.is_empty,
            has_discount=self._discount is not None,
            discounts_marketplace=bool(self._discount and self._discount.include_marketplace),
            has_split_charges=allocator is not None,
            has_support=self._support is not None,
        )

    def _build_split_allocator(
        self, intervals: Sequence[BillingInterval], anchored: pl.DataFrame
    ) -> FocusSplitAllocator | None:
        """Build the run's split cost allocator, if there is anything to split.

        An EC2 instance is a host only while it bills: CUR 2.0 finds its hosts in
        the rendered rows, so an interval that renders none must not take tasks
        here either. EC2-launch ECS services bill nothing themselves and are kept.

        Args:
            intervals: The billable intervals, in ``interval_idx`` order.
            anchored: Those intervals' line items that bill at least one hour.

        Returns:
            The allocator, or ``None`` when ``output.split_cost_allocation`` is off,
            the run has no container host, or only FOCUS 1.2 is written, which has
            no columns to express a split.
        """
        if not self._split_cost_allocation or self.versions == (AWS_FOCUS_VERSION,):
            return None
        billed = set(anchored["interval_idx"].to_list())
        context = build_split_context(
            [
                interval
                for idx, interval in enumerate(intervals)
                if interval.resource_type != "ec2" or idx in billed
            ],
            self._sim_start,
        )
        if not context.has_hosts:
            return None
        return FocusSplitAllocator(
            context,
            self._seed,
            additive_columns=sorted(_ADDITIVE_COLUMNS),
            daily=self.granularity == "daily",
            max_rows=_RENDER_CHUNK_ROWS,
        )

    def _period_tables(
        self,
        period: tuple[datetime, datetime],
        tables: Iterable[_RenderedTable],
        *,
        accumulator: BaseCostAccumulator | None = None,
        support_costs: BaseCostAccumulator | None = None,
        renumber: bool = False,
    ) -> Iterator[_RenderedTable]:
        """Finish a period's table stream for the configured granularity.

        The hourly renderer already assigns ``InvoiceDetailId`` as it builds
        each block, so its stream passes through untouched. A daily stream has
        been rolled up (which merges and reorders rows), so its IDs are
        reassigned here, in one pass, in row order. So are those of a run with
        split host charges, whose allocated rows are extra rows.

        Adjustment rows and the AWS Support fee are appended after the period's
        usage, commitment and Marketplace rows. They are already one row per
        period (or per refund hour), so a rollup leaves them unchanged; they
        are renumbered with everything else when the granularity is daily.

        Args:
            period: The billing period's ``(start, exclusive end)``.
            tables: The period's rendered tables, without Marketplace,
                adjustment or Support rows.
            accumulator: The run's adjustment accumulator, when the scenario
                declares adjustments.
            support_costs: The run's gross-charge accumulator, when the
                scenario declares a support plan.
            renumber: Whether to reassign the IDs at hourly granularity too.

        Returns:
            The stream :meth:`_write_period` should write.
        """
        with_marketplace = self._with_marketplace_rows(
            period,
            tables,
            daily=self.granularity == "daily",
        )
        stream: Iterable[_RenderedTable] = with_marketplace
        if accumulator is not None or support_costs is not None:
            stream = self._with_period_tail(period, with_marketplace, accumulator, support_costs)
        if self.granularity != "daily" and not renumber:
            return iter(stream)
        return _renumber_invoice_details(stream, self.invoice_id(period[0]))

    def _accumulating_windows(
        self,
        windows: Iterable[pl.DataFrame],
        accumulator: BaseCostAccumulator | None,
        period: tuple[datetime, datetime],
        *,
        support_costs: BaseCostAccumulator | None = None,
    ) -> Iterator[pl.DataFrame]:
        """Pass period windows through while folding their charges into the buckets."""
        for frame in windows:
            _record_frame_costs(
                frame, accumulator, period, self._discount, support_costs=support_costs
            )
            yield frame

    def _with_period_tail(
        self,
        period: tuple[datetime, datetime],
        tables: Iterable[_RenderedTable],
        accumulator: BaseCostAccumulator | None,
        support_costs: BaseCostAccumulator | None,
    ) -> Iterator[_RenderedTable]:
        """Yield a period's tables, then its adjustments and Support fee row.

        The period's Marketplace charges are folded into both accumulators here
        too, because those rows never pass through the usage frames. Once every
        row of the period has been streamed, the shared adjustment calculation
        runs and its records are rendered, followed by the shared AWS Support
        fee calculation when a plan is declared. The Support row's
        ``InvoiceDetailId`` continues from the rows already emitted in the
        period, and its charge period is the whole calendar month, as in
        CUR 2.0.

        Args:
            period: The billing period's ``(start, exclusive end)``.
            tables: The period's rendered tables (Marketplace rows included).
            accumulator: The run's adjustment accumulator, or ``None``.
            support_costs: The run's gross-charge accumulator, or ``None``.

        Yields:
            ``tables``, then one adjustment table when the period has records,
            then one Support table when a plan is declared.
        """
        start = max(_ensure_utc(period[0]), self._sim_start)
        end = min(_ensure_utc(period[1]), self._sim_end)
        if accumulator is not None or support_costs is not None:
            for marketplace_charge in marketplace_charges(self._marketplace, start, end):
                if accumulator is not None:
                    accumulator.add(
                        period_start=period[0],
                        account_id=marketplace_charge.subscription.account_id,
                        product_code=marketplace_charge.subscription.product_code,
                        billing_entity=MARKETPLACE_BILLING_ENTITY,
                        usage_date=marketplace_charge.start.date(),
                        # Marketplace is only discounted when the scenario opts
                        # in, and these rows are rendered the same way, so the
                        # tax base is the after-discount fee. They are never
                        # credit-eligible.
                        amount=_net_of_discount(
                            marketplace_charge.amount,
                            self._discount,
                            MARKETPLACE_SERVICE,
                            marketplace=True,
                        ),
                    )
                if support_costs is not None:
                    support_costs.add(
                        period_start=period[0],
                        account_id=marketplace_charge.subscription.account_id,
                        product_code=marketplace_charge.subscription.product_code,
                        billing_entity=MARKETPLACE_BILLING_ENTITY,
                        usage_date=marketplace_charge.start.date(),
                        amount=marketplace_charge.amount,
                        eligible=0,
                    )
        written = 0
        for table in tables:
            written += table.numbered_rows
            yield table
        period_records: Sequence[AdjustmentRecord] = []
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
                rows = [
                    _adjustment_row_values(
                        record,
                        accounts=self._accounts,
                        marketplace=self._marketplace_products,
                        invoice_id=self._adjustment_invoice_id(period[0], record),
                    )
                    for record in period_records
                ]
                adjustment_table = _build_commitment_focus_table(
                    rows,
                    billing_period=period,
                    invoice_id=self.invoice_id(period[0]),
                    row_offset=written,
                )
                written += adjustment_table.num_rows
                yield _RenderedTable(adjustment_table, self.versions)
        if support_costs is not None:
            assert self._support is not None
            credit_total = (
                credit_total_for_period(period_records, self._support)
                if period_records
                else Decimal(0)
            )
            support_charge = compute_period_support(
                self._support,
                costs=support_costs.costs,
                period_start=period[0],
                credit_total=credit_total,
            )
            support_row = _support_row_values(
                support_charge,
                self._support,
                self._discount,
                accounts=self._accounts,
                usage_start=_ensure_utc(period[0]),
                usage_end=_ensure_utc(period[1]),
            )
            yield _RenderedTable(
                _build_commitment_focus_table(
                    [support_row],
                    billing_period=period,
                    invoice_id=self.invoice_id(period[0]),
                    row_offset=written,
                ),
                self.versions,
            )

    def _hourly_usage_tables(
        self, tables: Iterable[pa.Table], allocator: FocusSplitAllocator | None
    ) -> Iterator[_RenderedTable]:
        """Pass hourly usage tables on, split for the versions that show splits."""
        for table in tables:
            yield from _rendered_tables(table, self.versions, daily=False, allocator=allocator)

    def _daily_usage_tables(
        self,
        period: tuple[datetime, datetime],
        anchored: pl.DataFrame,
        width: timedelta,
        *,
        line_items: pa.Table,
        accumulator: BaseCostAccumulator | None = None,
        support_costs: BaseCostAccumulator | None = None,
        allocator: FocusSplitAllocator | None = None,
    ) -> Iterator[_RenderedTable]:
        """Render one period's on-demand usage as one rolled-up table per day window.

        Each day-aligned window is expanded, rendered and then rolled up before
        the next one is built, so at most one window of hourly rows is resident
        at a time -- the same bound the hourly path keeps per chunk. A declared
        discount is applied to each hour as it is rendered, so the rollup sums
        the already-net values and a daily row is never re-priced.

        Args:
            period: The billing period's ``(start, exclusive end)``.
            anchored: Anchored intervals from :func:`curgen.hourly.anchored_intervals`.
            width: Preferred window width.
            line_items: The run's :func:`_render_line_items` table.
            accumulator: The run's adjustment accumulator, if any.
            support_costs: The run's gross-charge accumulator, if any.
            allocator: The run's split cost allocator, if any.

        Yields:
            One rolled-up table per non-empty day-aligned window, or several when
            split host charges make it large.
        """
        invoice_id = self.invoice_id(period[0])
        for window_start, window_end in iter_day_aligned_windows(period[0], period[1], width):
            windows = iter_hourly_windows(
                anchored,
                window_start,
                window_end,
                width,
                row_columns=[*_ROW_COLUMNS, _ITEM_INDEX],
                sort_key=_HOURLY_SORT_KEY,
            )
            if accumulator is not None or support_costs is not None:
                windows = self._accumulating_windows(
                    windows, accumulator, period, support_costs=support_costs
                )
            chunk = _concat_tables(
                _iter_focus_tables(
                    rechunk(windows, _RENDER_CHUNK_ROWS),
                    line_items=line_items,
                    billing_period=period,
                    invoice_id=invoice_id,
                    row_offset=0,
                    jobs=self._jobs,
                )
            )
            if chunk is not None:
                yield from _rendered_tables(chunk, self.versions, daily=True, allocator=allocator)

    def _with_marketplace_rows(
        self,
        period: tuple[datetime, datetime],
        tables: Iterable[_RenderedTable],
        *,
        daily: bool = False,
    ) -> Iterator[_RenderedTable]:
        """Yield a period's tables, then its AWS Marketplace rows as more tables.

        Marketplace charges never pass through commitment allocation, so they
        are rendered after the period's usage and commitment rows, numbered
        on from them. A run without subscriptions passes ``tables`` through.
        With daily granularity they are rendered a day-aligned window at a time
        and rolled up like any other hourly charge, so a monthly fee still
        passes through and an hourly subscription becomes one row per day.

        Args:
            period: The billing period's ``(start, exclusive end)``.
            tables: The period's other tables, in row order.
            daily: Whether to roll the Marketplace rows up to one row per day.

        Yields:
            The period's tables, then the Marketplace tables if they have rows.
        """
        row_offset = 0
        for table in tables:
            row_offset += table.numbered_rows
            yield table
        if not self._marketplace:
            return
        start = max(_ensure_utc(period[0]), self._sim_start)
        end = min(_ensure_utc(period[1]), self._sim_end)
        if daily:
            for window_start, window_end in iter_day_aligned_windows(
                start, end, _COMMITMENT_IDLE_WINDOW
            ):
                rows = [
                    _discounted(
                        _marketplace_row_values(
                            charge,
                            accounts=self._accounts,
                            invoice_id=self._marketplace_invoice_id(period[0], charge.subscription),
                        ),
                        self._discount,
                        service=MARKETPLACE_SERVICE,
                        marketplace=True,
                    )
                    for charge in marketplace_charges(self._marketplace, window_start, window_end)
                ]
                if rows:
                    yield from _rendered_tables(
                        _build_commitment_focus_table(
                            rows,
                            billing_period=period,
                            invoice_id=self.invoice_id(period[0]),
                            row_offset=0,
                        ),
                        self.versions,
                        daily=True,
                    )
            return
        rows = [
            _discounted(
                _marketplace_row_values(
                    charge,
                    accounts=self._accounts,
                    invoice_id=self._marketplace_invoice_id(period[0], charge.subscription),
                ),
                self._discount,
                service=MARKETPLACE_SERVICE,
                marketplace=True,
            )
            for charge in marketplace_charges(self._marketplace, start, end)
        ]
        if rows:
            yield _RenderedTable(
                _build_commitment_focus_table(
                    rows,
                    billing_period=period,
                    invoice_id=self.invoice_id(period[0]),
                    row_offset=row_offset,
                ),
                self.versions,
            )

    def _build_commitment_context(
        self, intervals: Sequence[BillingInterval]
    ) -> _CommitmentRenderContext:
        """Build the state the commitment rendering path needs for every window.

        Args:
            intervals: The closed, billable intervals being rendered.

        Returns:
            The per-run commitment rendering context.
        """
        items = [
            resolved
            for resolved in build_interval_line_items(intervals, self.pricing_loader)
            if not _repeats_reserved_capacity(resolved.interval, resolved.item)
        ]
        return _CommitmentRenderContext(
            pricing_provider=self._commitment_pricing or CommitmentPricingProvider(),
            ri_od_rates=resolve_ri_on_demand_rates(self.commitment_ledger, self.pricing_loader),
            commitments_by_id={
                commitment.commitment_id: commitment
                for commitment in self.commitment_ledger.commitments
            },
            sku_index=_build_sku_index(items, self.pricing_loader),
            line_items=items,
            capacity_reservations={
                idx: reservation
                for idx, interval in enumerate(intervals)
                if (reservation := capacity_reservation_arn(interval)) is not None
            },
            discount=self._discount,
            seed=self._seed,
        )

    def _commitment_period_tables(
        self,
        period: tuple[datetime, datetime],
        width: timedelta,
        context: _CommitmentRenderContext,
        *,
        tags_by_interval: Mapping[int, tuple[tuple[str, str], ...]],
        resources: Mapping[int, Resource],
        accumulator: BaseCostAccumulator | None = None,
        support_costs: BaseCostAccumulator | None = None,
        allocator: FocusSplitAllocator | None = None,
    ) -> Iterator[_RenderedTable]:
        """Allocate one billing period's hours and yield its FOCUS tables.

        Steps the period in consecutive windows and runs the same
        :func:`curgen.commitments.engine.allocate_window` CUR 2.0 runs, so both
        renderers consume one allocation. A window with active commitments but
        no usage is still allocated: an idle month must still emit its savings
        plan fees and unused-reservation rows. The period's monthly reservation
        fees follow the last window.

        The daily granularity steps day-aligned windows and rolls each window's
        rows up before yielding them, so a UTC day is never split across two
        tables and a rolled row always covers one whole day's charges. The
        monthly reservation fees are longer than a day, so they pass through.

        Args:
            period: The billing period's ``(start, exclusive end)``.
            width: Allocation window width.
            context: Per-run commitment rendering state.
            tags_by_interval: Tags in force for each interval.
            resources: The resource behind each interval, for display names.
            accumulator: The run's adjustment accumulator, if any.
            support_costs: The run's gross-charge accumulator, if any.
            allocator: The run's split cost allocator, if any.

        Yields:
            One table per non-empty window (rolled up when daily), then the
            period's monthly reservation fee rows.
        """
        start = max(period[0], self._sim_start)
        end = min(period[1], self._sim_end)
        if start >= end:
            return

        daily = self.granularity == "daily"
        ri_accumulator = PeriodRIAccumulator(period_start=start, period_end=end)
        invoice_id = self.invoice_id(period[0])
        row_offset = 0
        observed_operations: dict[str, str] = {}
        windows: Iterator[tuple[datetime, datetime]] = (
            iter_day_aligned_windows(start, end, width)
            if daily
            else _iter_hourly_period_windows(start, end, width)
        )
        for window_start, window_end in windows:
            hourly_rows = build_window_usage_rows(
                context.line_items,
                self.pricing_loader,
                window_start=window_start,
                window_end=window_end,
            )
            result = allocate_window(
                hourly_rows,
                self.commitment_ledger,
                window_start=window_start,
                window_end=window_end,
                payer_account_ids=self._payer_account_ids,
                pricing_provider=context.pricing_provider,
                ri_accumulator=ri_accumulator,
                ri_od_rates=context.ri_od_rates,
            )
            if accumulator is not None or support_costs is not None:
                _record_allocation_costs(
                    result, accumulator, period, context, support_costs=support_costs
                )
            for allocated in result.allocated_rows:
                if allocated.line_item_type == "DiscountedUsage" and allocated.commitment_arn:
                    operation_name = aws_operation(allocated)
                    if operation_name:
                        observed_operations.setdefault(allocated.commitment_arn, operation_name)
            rows = _window_rows(
                result,
                context=context,
                tags_by_interval=tags_by_interval,
                accounts=self._accounts,
                resources=resources,
            )
            if rows:
                table = _build_commitment_focus_table(
                    rows,
                    billing_period=period,
                    invoice_id=invoice_id,
                    row_offset=row_offset,
                )
                row_offset += table.num_rows
                yield from _rendered_tables(table, self.versions, daily=daily, allocator=allocator)

        fees = ri_accumulator.finalize()
        if accumulator is not None or support_costs is not None:
            _record_fee_rows(fees, accumulator, context, support_costs=support_costs)
        monthly_rows = _monthly_ri_purchase_rows(
            fees,
            context=context,
            accounts=self._accounts,
            observed_operations=observed_operations,
        )
        if monthly_rows:
            yield _RenderedTable(
                _build_commitment_focus_table(
                    monthly_rows,
                    billing_period=period,
                    invoice_id=invoice_id,
                    row_offset=row_offset,
                ),
                self.versions,
            )

    def _write_period(
        self, period: tuple[datetime, datetime], tables: Iterable[_RenderedTable]
    ) -> None:
        """Write one billing period's data files and manifests, one per version.

        Routes through :func:`curgen.parquet_writer.write_batches_many` so the
        pinned schemas (including their timestamp types) are written exactly,
        the write settings built from ``output.focus.compression`` apply, and
        every version is fed from the same pass over ``tables``. ``tables`` is
        consumed lazily, so at most one rendered chunk plus one pending row
        group per version is resident at a time.

        Args:
            period: The billing period's ``(start, exclusive end)``.
            tables: Rendered tables and the versions each belongs to, in row
                order. May be empty, in which case schema-only files and
                zero-row manifests are written for every version, exactly as
                CUR 2.0 does.
        """
        focus_dir = self.output_dir / _FOCUS_OUTPUT_DIRNAME
        partition = billing_period_partition(period[0])
        written = _write_period_tables(
            focus_dir,
            partition,
            tables,
            self.versions,
            self._write_settings,
            discount_key=self._discount.map_key if self._discount is not None else None,
        )

        for version in self.versions:
            data_path, row_count = written[version]
            manifest = {
                "exportName": _EXPORT_NAME,
                "billingPeriod": {
                    "start": period[0].strftime(ISO_FORMAT),
                    "end": period[1].strftime(ISO_FORMAT),
                },
                "dataFiles": [data_path.relative_to(focus_dir).as_posix()],
                "rowCount": row_count,
                "columns": [
                    {"name": field.name, "type": str(field.type)} for field in focus_schema(version)
                ],
            }
            manifest_path = focus_dir / "metadata" / partition / manifest_filename(version)
            manifest_path.parent.mkdir(parents=True, exist_ok=True)
            manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")
