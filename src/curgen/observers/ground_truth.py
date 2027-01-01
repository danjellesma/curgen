"""Ground Truth Observer for CURGen simulation.

This observer generates the "answer key" data that contains known cost deltas
for validating cost-change-detection logic. It records both individual state
changes and hourly checkpoints with expected cost calculations.

A scenario that declares credits, refunds or tax also gets ``billing_adjustment``
records, computed at finalize by the same function CUR 2.0 and FOCUS use. The
hourly checkpoints keep their meaning throughout: their totals are charges
before adjustments, and the adjustment records carry the rest.

A scenario that declares an AWS Support plan gets one ``support_charge`` record
per billing period, the answer key for the plan fee CUR 2.0 renders. Its
checkpoints, like the adjustment ones, exclude the support charge so the record
and the plan minimum are not double counted.

Every resource billed for RDS or EKS Extended Support gets one
``extended_support`` record per billing period, summarising the surcharge lines
of the bill. Unlike the support charge, those lines are part of the checkpoint
totals and state change deltas, so the record restates them.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from json.encoder import encode_basestring_ascii
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple, TextIO

import polars as pl

if TYPE_CHECKING:
    from curgen.commitments.engine import HourAllocationResult, HourCommitmentSummary
    from curgen.commitments.models import Commitment

from curgen import s3_storage
from curgen.adjustments import (
    AWS_BILLING_ENTITY,
    EMPTY_ADJUSTMENTS,
    SIX_PLACES,
    AdjustmentRecord,
    BaseCostAccumulator,
    ResolvedAdjustments,
    compute_adjustments,
    initial_state,
    validate_refund_resources,
)
from curgen.billing_interval import (
    BillingInterval,
    IntervalLedger,
    extract_billing_key,
    is_billable,
)
from curgen.billing_periods import calendar_billing_periods
from curgen.commitments.adapter import (
    instance_type_from_usage_type,
    resolve_ri_on_demand_rates,
    ri_scope_attributes,
)
from curgen.commitments.engine import allocate_hour
from curgen.commitments.models import (
    CommitmentLedger,
    ReservedInstanceCommitment,
    SavingsPlanCommitment,
)
from curgen.commitments.pricing import CommitmentPricingProvider
from curgen.commitments.records import HourlyUsageRow
from curgen.commitments.ri_allocator import product_code_for_service
from curgen.commitments.sp_allocator import SAVINGS_PLAN_FEE_SERVICE
from curgen.contract_truth import (
    ContractTruthTracker,
    billing_periods_for_run,
    build_contract_truth_document,
    has_contract_feature,
)
from curgen.discounts import DISCOUNT_EXEMPT_LINE_ITEM_TYPES, DiscountPolicy
from curgen.expansion import (
    filter_rds_items_for_state,
    get_interval_cur_metadata,
    get_interval_line_items,
    is_extended_support_item,
)
from curgen.hourly import anchored_intervals
from curgen.lifetimes import split_lifetime_id
from curgen.marketplace import (
    MARKETPLACE_BILLING_ENTITY,
    MARKETPLACE_SERVICE,
    MarketplacePricing,
    MarketplaceSubscription,
    marketplace_charges,
)
from curgen.models import (
    AURORA_IO_OPTIMIZED,
    APIGatewayResource,
    AthenaCapacityReservationResource,
    AthenaWorkgroupResource,
    AuroraClusterResource,
    AuroraClusterState,
    AuroraInstanceResource,
    BedrockResource,
    CapacityReservationResource,
    CloudFrontDistributionResource,
    CloudWatchAlarmResource,
    CloudWatchDashboardResource,
    CloudWatchLogsResource,
    CloudWatchMetricGroupResource,
    DataTransferResource,
    DynamoDBResource,
    EBSResource,
    EBSSnapshotResource,
    EC2Resource,
    ECSServiceResource,
    ECSTaskResource,
    EKSClusterResource,
    EKSNodeGroupResource,
    ElastiCacheResource,
    ELBResource,
    GlueCatalogResource,
    GlueCrawlerResource,
    GlueJobResource,
    KMSKeyResource,
    LambdaResource,
    NATGatewayResource,
    OpenSearchResource,
    PublicIPv4AddressResource,
    RDSResource,
    RedshiftResource,
    Resource,
    ResourceState,
    S3BucketResource,
    SageMakerResource,
    SecretsManagerResource,
    SNSTopicResource,
    SQSQueueResource,
    TransitGatewayAttachmentResource,
    VPCEndpointResource,
)
from curgen.observers.base import DemandChangeDetail, Observer
from curgen.pricing import LineItem, PricingLoader, sum_line_items
from curgen.scenario import SimulationConfig
from curgen.service_names import (
    pricing_service_for_resource_type,
    product_code_for_resource_type,
    service_for_resource_type,
)
from curgen.support import (
    SupportCharge,
    SupportPolicy,
    compute_period_support,
    credit_total_for_period,
)
from curgen.tagging import TaggingProjector
from curgen.timestamps import format_utc
from curgen.usage_tiers import (
    TIERED_SERVICES,
    TierMeter,
    TierMix,
    apply_tier_mixes,
    pool_usage,
    sum_pool_usage,
)
from curgen.world import WorldState
from curgen.zones import resolve_availability_zone

#: Reused encoder for JSONL records. ``json.dumps`` builds a fresh
#: ``JSONEncoder`` on every call; the records are fresh acyclic dicts, so a
#: shared encoder with ``check_circular=False`` emits the same bytes faster.
_JSON_ENCODER = json.JSONEncoder(default=str, check_circular=False)


def _json_float(value: float) -> str:
    """Format a float exactly as ``json.JSONEncoder(allow_nan=True)`` does.

    ``repr`` matches the encoder's finite-value path; the three non-finite
    spellings differ, and costs or factors should never be non-finite but the
    output has to match the generic encoder if one ever is.

    Args:
        value: The float to format.

    Returns:
        The JSON literal text for ``value``.
    """
    text = repr(value)
    if text == "nan":
        return "NaN"
    if text == "inf":
        return "Infinity"
    if text == "-inf":
        return "-Infinity"
    return text


#: Character count at which buffered JSONL lines are written in one call. A
#: demand-varied run writes tens of thousands of small records; batching them by
#: about a megabyte keeps peak memory flat while removing the per-record write
#: call. The joined text is byte-for-byte what the per-line writes produced.
_WRITE_BUFFER_CHARS = 1 << 20

#: Entries the per-billing-key demand cost cache may hold before it is cleared.
#: The cache only saves recomputation, so clearing is always safe and keeps a
#: long run's memory bounded.
_DEMAND_COST_CACHE_LIMIT = 16384

#: Entries the direct demand-record writer may cache before its chunk map is
#: cleared. Only pre-encoded static JSON text is cached, so clearing is safe.
_DEMAND_RECORD_CACHE_LIMIT = 8192

#: Resource types whose demand ``state_change`` records add no type-specific
#: fields beyond Lambda's, so the direct writer matches the generic encoder.
#: Deliberately a closed allowlist: a new service or one whose record grows
#: extra fields stays on the generic path until added here with a test.
_DIRECT_DEMAND_RECORD_TYPES: frozenset[type[Resource]] = frozenset(
    {
        APIGatewayResource,
        AthenaWorkgroupResource,
        BedrockResource,
        CloudFrontDistributionResource,
        CloudWatchLogsResource,
        ECSServiceResource,
        EKSNodeGroupResource,
        GlueCatalogResource,
        KMSKeyResource,
        LambdaResource,
        NATGatewayResource,
        S3BucketResource,
        SecretsManagerResource,
        SNSTopicResource,
        SQSQueueResource,
    }
)

#: AWS product codes whose usage is zonal; their hourly rows carry an
#: Availability Zone. Mirrors the set CUR 2.0 uses, so ground truth's
#: commitment allocation sees exactly the rows the bill does.
_ZONAL_PRODUCT_CODES = frozenset(
    {"AmazonEC2", "AmazonRDS", "AmazonElastiCache", "AmazonES", "AmazonRedshift"}
)


#: Commitment row types that are upfront cash purchases: billed, but never
#: credit-eligible, unlike usage and recurring-fee rows.
_UPFRONT_FEE_LINE_ITEM_TYPES = frozenset({"Fee", "SavingsPlanUpfrontFee"})

#: Scripted actions whose cost effect is not a resource state change.
_COMMITMENT_ACTIONS = frozenset(
    {
        "exchange_reservation",
        "expire_commitment",
        "purchase_reserved_instance",
        "purchase_savings_plan",
    }
)


_HOUR = timedelta(hours=1)


class _SurchargeSpan(NamedTuple):
    """One Extended Support line item over one billing interval."""

    start_time: datetime
    end_time: datetime
    line: int


_SURCHARGE_SPAN_DTYPE: dict[str, Any] = {
    "start_time": pl.Datetime("us", "UTC"),
    "end_time": pl.Datetime("us", "UTC"),
    "line": pl.Int64,
}


def _has_extended_support(interval: BillingInterval) -> bool:
    """Whether an interval's billing key turns Extended Support on.

    RDS keys carry the flag at slot 11 and EKS cluster keys at slot 4 (see
    :func:`~curgen.billing_interval.extract_billing_key`).
    """
    slot = {"rds": 11, "eks_cluster": 4}.get(interval.resource_type)
    return slot is not None and interval.is_billable and bool(interval.key[slot])


@dataclass
class _AnomalyObservation:
    """Runtime attribution collected for one declared anomaly."""

    fired: bool = False
    first_change_at: datetime | None = None
    cost_delta_per_hour: float = 0.0
    one_time_cost: float = 0.0
    ended_at: datetime | None = None
    resource_ids: set[str] = field(default_factory=set)
    # resource_id -> (resource_type, account_id), captured while it exists.
    resource_meta: dict[str, tuple[str, str]] = field(default_factory=dict)
    # resource_id -> billed hourly cost the resource should return to.
    raised: dict[str, float] = field(default_factory=dict)


def _optional_float(value: Decimal | None) -> float | None:
    """Return ``value`` as a float, preserving ``None``.

    Summary percentages are ``None`` when the hour had no reservation, plan or
    on-demand cost to divide by; the checkpoint keeps that distinction rather
    than reporting a misleading zero.

    Args:
        value: The percentage to convert, or ``None``.

    Returns:
        The value as a float, or ``None``.
    """
    return None if value is None else float(value)


class GroundTruthObserver(Observer):
    """Observer that records ground truth data for cost validation.

    The GroundTruthObserver is the "Answer Key" that tracks every state change
    with its associated cost delta, and generates hourly checkpoints summarizing
    the expected total cost of running resources.

    Attributes:
        output_dir: Directory where output files will be written.
        world_state: Reference to the shared WorldState container.
        pricing_loader: Pricing data loader for cost calculations.
        previous_hour_cost: Total cost from the previous hour checkpoint.
        changes_this_hour: Count of state changes since last hour boundary.
        current_file_date: Date of the currently open output file.
        current_file: Handle to the currently open JSONL file.
        commitment_ledger: The director's Reserved Instances and Savings Plans.
        payer_account_ids: Account-to-payer map used for commitment sharing.

    With an empty commitment ledger a checkpoint reports the plain on-demand
    total. With commitments it reports the engine's accounting summary --
    on-demand, amortized and billed totals plus utilization and coverage --
    for the hour it closes.
    """

    def __init__(
        self,
        output_dir: Path,
        world_state: WorldState,
        pricing_loader: PricingLoader,
        commitment_ledger: CommitmentLedger | None = None,
        *,
        payer_account_ids: Mapping[str, str] | None = None,
        commitment_pricing: CommitmentPricingProvider | None = None,
        marketplace_subscriptions: Sequence[MarketplaceSubscription] = (),
        adjustments: ResolvedAdjustments = EMPTY_ADJUSTMENTS,
        simulation: SimulationConfig | None = None,
        discount: DiscountPolicy | None = None,
        support: SupportPolicy | None = None,
        tagging_policy: TaggingProjector | None = None,
    ) -> None:
        """Initialize the GroundTruthObserver.

        Args:
            output_dir: Directory where output files will be written.
            world_state: Reference to the shared WorldState container.
            pricing_loader: Pricing data loader for cost calculations.
            commitment_ledger: The director's commitment ledger. Defaults to an
                empty ledger so callers that only track on-demand usage are
                unaffected.
            payer_account_ids: Map from account id to payer account id, used
                for cross-account commitment sharing. Defaults to no mapping,
                which means every account pays for itself.
            commitment_pricing: Optional provider of published commitment
                rates. Built lazily on first use only when the ledger is
                non-empty, so a scenario without commitments never touches
                the commitment pricing artifact.
            marketplace_subscriptions: The scenario's resolved AWS
                Marketplace subscriptions (see
                :func:`curgen.marketplace.resolve_marketplace_subscriptions`).
                Hourly fees count towards each checkpoint's total; starts,
                cancellations and monthly fees are recorded as events.
            adjustments: The scenario's resolved credits, refunds and tax
                entries (see :func:`curgen.adjustments.resolve_adjustments`).
                When any are declared the observer also writes
                ``billing_adjustment`` records, computed from the same base
                costs CUR 2.0 and FOCUS use, so all three reconcile.
            simulation: The run's simulation configuration, which supplies the
                billing periods the adjustments are bucketed by. Required when
                ``adjustments`` is non-empty.
            discount: The scenario's resolved EDP or private-pricing discount
                (see :func:`curgen.discounts.resolve_discount`), or ``None``.
                The hourly checkpoints are unchanged by it -- they report the
                public-rate charges, as they always have -- but the base a
                credit or tax is computed from is the after-discount charge, so
                ground truth's adjustment records match CUR 2.0 and FOCUS.
            support: The scenario's resolved AWS Support policy (see
                :func:`curgen.support.resolve_support`), or ``None``. When set,
                the observer collects the period's gross AWS charges and writes
                one ``support_charge`` record per billing period, the answer key
                for the plan fee CUR 2.0 renders.
            tagging_policy: The scenario's resolved tagging projector (see
                :func:`curgen.tagging.resolve_tagging_policy`), or ``None``. When
                set, finalize also writes ``ground_truth/tag_truth.json`` with each
                resource's canonical tags and its projected-bill description.

        Raises:
            ValueError: If ``adjustments`` declares entries or ``support`` is
                set but ``simulation`` is not given, since the periods could not
                be resolved.
        """
        super().__init__(output_dir, world_state)
        self.pricing_loader = pricing_loader
        self.commitment_ledger = commitment_ledger or CommitmentLedger()
        self.previous_hour_cost: float = 0.0
        self.changes_this_hour: int = 0
        self.current_file_date: str | None = None
        self._current_file_day: date | None = None
        #: The timestamp the open file was last confirmed for. One hour tick writes
        #: dozens of records at the same instant under hourly demand variation, so a
        #: repeat short-circuits the date computation.
        self._last_file_timestamp: datetime | None = None
        self.current_file: TextIO | None = None
        self._file_lock = threading.Lock()
        self._write_buffer: list[str] = []
        self._write_buffer_chars = 0
        self._anomaly_definitions: Sequence[object] = []
        self._interval_ledger: IntervalLedger | None = None
        self._resource_origin: Mapping[str, int | None] | None = None
        self._anomaly_event_stats: Mapping[int, Mapping[str, int]] | None = None
        self._anomaly_states: dict[int, _AnomalyObservation] = {}
        # resource_id -> cost at its pre-event demand baseline attributes, captured
        # just before a scripted anomaly rebases a demand-variable resource.
        self._pending_anomaly_baseline: dict[str, float] = {}
        self._payer_account_ids = dict(payer_account_ids or {})
        self._commitment_pricing = commitment_pricing
        # commitment_id -> public on-demand rate of the reserved instance, so
        # RI allocation can compare against the same rate CUR 2.0 uses.
        self._ri_od_rates: dict[str, Decimal] = {}
        #: The rates above are resolved in one pass; this guards the one-time
        #: delegation to :func:`resolve_ri_on_demand_rates`.
        self._ri_od_rates_resolved = False
        # commitment_id -> already reported an expiration event, so a scripted
        # expiry and the boundary scan cannot emit the same event twice.
        self._emitted_expirations: set[str] = set()
        # resource_id -> the hourly cost this resource was last known to bill.
        # This is ground truth's own running model of the bill, kept
        # independently of the interval ledger CUR 2.0 renders from. See
        # `_billed_cost_delta` for why per-event deltas cannot be derived from
        # the state transition alone.
        self._billed_cost: dict[str, float] = {}
        # Monthly volume tiers. The meter counts the payer's usage hour by hour, exactly as
        # the renderers do over the closed ledger, and the mixes are the ones it returned
        # for the latest hour. See `_advance_usage_tiers`.
        self._tier_meter = TierMeter()
        self._tier_mixes: dict[str, TierMix] = {}
        self._tier_month: tuple[int, int] | None = None
        # Anomalies need two more things. Hourly costs priced at the first tier, by resource,
        # tell whether a resource is back to what it cost before: its billed cost may not
        # return, because the tier can have moved meanwhile. And a tier change in the first hour billed after
        # an anomaly's own change is part of what the anomaly cost, so those resources are
        # kept until the hour is billed.
        self._settlement_costs: dict[str, float] = {}
        self._unbilled_anomaly_changes: set[str] = set()
        # resource id -> new_state of its latest state_change record. Some services
        # announce an intermediate state (UPDATING, STOPPING) without storing it on the
        # resource, so the next event's old_state would skip it.
        self._last_recorded_state: dict[str, ResourceState] = {}
        # resource_id -> {demand attribute: (baseline, last demand-written value)}.
        # A resource enters only when the demand process first re-prices it (or
        # changes one of its attributes again), so a run with demand disabled or
        # an EC2-only world never fills this map and costs nothing.
        self._demand_attribute_state: dict[str, dict[str, tuple[float, float]]] = {}
        # resource_id -> hourly list cost priced at the demand baseline attributes.
        # Baselines move only when a scripted event or storage re-base moves them, so
        # re-pricing them on every demand change would repeat identical work. Each entry
        # holds the baselines it was priced at, so a moved baseline is a cache miss; a
        # scripted event drops the entry because it can change other priced attributes.
        self._demand_baseline_cost: dict[str, tuple[Mapping[str, float], float]] = {}
        # Billing key (+ pooled tier mix for tiered services) -> hourly list cost
        # for demand-varied resources. Identical parameter sets recur across
        # resources and hours; the cache is cleared wholesale at
        # `_DEMAND_COST_CACHE_LIMIT` entries to stay bounded.
        self._demand_cost_cache: dict[tuple[Any, ...], float] = {}
        # (resource id, state, resource type) -> pre-encoded static JSON chunks for
        # the direct demand-record writer (middle up to cost_delta, Lambda prefix
        # up to invocations, Lambda label before avg_duration). Cleared at
        # _DEMAND_RECORD_CACHE_LIMIT entries.
        self._demand_record_chunks: dict[tuple[str, ResourceState, str], tuple[str, str, str]] = {}
        # resource_id -> current hourly list cost minus the cost priced at the
        # demand baseline attributes. Updated only when a demand change, scripted
        # state/attribute change or termination touches the resource; the hourly
        # checkpoint sums these cached values instead of re-pricing every
        # resource every hour.
        self._demand_variation: dict[str, float] = {}
        self._marketplace = tuple(marketplace_subscriptions)
        self._adjustments = adjustments
        #: The scenario's resolved discount, or ``None``. It never changes a
        #: checkpoint's total; it nets each charge into the base the
        #: adjustment calculation reads.
        self._discount = discount
        #: The scenario's resolved AWS Support plan, or ``None``. Its own gross
        #: accumulator is separate from the adjustment one, whose amounts are
        #: net of the discount.
        self._support = support
        #: The scenario's resolved tagging projector, or ``None``. Controls only
        #: ``ground_truth/tag_truth.json``; the JSONL event stream is unchanged.
        self._tagging_policy = tagging_policy
        #: Per-billing-period commitment metrics folded from each hour's
        #: allocation, for ``ground_truth/contract_truth.json``.
        self._contract_tracker = ContractTruthTracker()
        if (not adjustments.is_empty or support is not None) and simulation is None:
            raise ValueError(
                "GroundTruthObserver needs the simulation configuration to bill credits, "
                "refunds, tax or AWS Support: the billing rows are bucketed by billing period."
            )
        #: Charges collected per (period, account, product code, entity, day),
        #: only when the scenario declares adjustments. ``None`` keeps the
        #: plain on-demand fast path untouched.
        self._base_costs: BaseCostAccumulator | None = (
            None if adjustments.is_empty else BaseCostAccumulator()
        )
        #: Gross AWS charges per (period, account, product code, entity, day),
        #: only when the scenario declares a support plan. It excludes the
        #: scenario discount because the fee base is charged on gross spend.
        self._support_costs: BaseCostAccumulator | None = (
            None if support is None else BaseCostAccumulator()
        )
        #: Remaining credit balances, carried from period to period.
        self._adjustment_state = initial_state(adjustments)
        self._sim_start: datetime | None = None
        self._sim_end: datetime | None = None
        self._billing_periods: list[tuple[datetime, datetime]] = []
        #: ``(period start, commitment id)`` -> ``[first billed hour, recurring cash]``.
        #: Reservations bill their recurring fee once per period, as a CUR 2.0
        #: ``RIFee`` row, so ground truth has to fold the hourly tallies the
        #: same way before the tax base is computed.
        self._ri_recurring_fees: dict[tuple[datetime, str], list[Any]] = {}
        #: The ledger's commitments keyed by ID, resolved on first use so a run
        #: without commitments pays nothing for it.
        self._commitments_by_id_cache: dict[str, Commitment] | None = None
        if simulation is not None:
            self._sim_start = self._ensure_utc(simulation.start_date)
            self._sim_end = self._sim_start + timedelta(hours=simulation.duration_hours)
            self._billing_periods = calendar_billing_periods(self._sim_start, self._sim_end)
        # Hour start -> the Marketplace events that happen on that boundary,
        # in emission order: starts, then monthly charges, then cancellations.
        self._marketplace_schedule: dict[datetime, list[tuple[str, MarketplaceSubscription]]] = {}
        for subscription in self._marketplace:
            if subscription.start_time >= subscription.end_time:
                continue
            self._marketplace_schedule.setdefault(subscription.start_time, []).append(
                ("start", subscription)
            )
        for subscription in self._marketplace:
            if subscription.pricing is MarketplacePricing.MONTHLY:
                for charge in subscription.charges():
                    self._marketplace_schedule.setdefault(charge.start, []).append(
                        ("charge", subscription)
                    )
        for subscription in self._marketplace:
            if subscription.start_time < subscription.end_time:
                self._marketplace_schedule.setdefault(subscription.end_time, []).append(
                    ("cancel", subscription)
                )

    def _get_output_path(self, timestamp: datetime) -> Path:
        """Get the output file path for a given timestamp.

        Args:
            timestamp: The timestamp to generate the path for.

        Returns:
            Path to the JSONL output file.
        """
        date_str = timestamp.strftime("%Y-%m-%d")
        ground_truth_dir = self.output_dir / "ground_truth"
        ground_truth_dir.mkdir(parents=True, exist_ok=True)
        return ground_truth_dir / f"ground_truth_{date_str}.jsonl"

    def _ensure_file_for_date(self, timestamp: datetime) -> None:
        """Ensure the output file is open for the given date.

        Opens a new file if the date has changed or no file is open.
        Thread-safe: writes are serialized by a lock.

        Args:
            timestamp: The timestamp determining which file to use.
        """
        with self._file_lock:
            if self._last_file_timestamp == timestamp:
                return
            day = timestamp.date()
            if self._current_file_day == day:
                self._last_file_timestamp = timestamp
                return
            date_str = timestamp.strftime("%Y-%m-%d")
            if self.current_file_date != date_str:
                # Close existing file if open
                self._flush_records_locked()
                if self.current_file is not None:
                    self.current_file.close()

                # Open new file for this date
                output_path = self._get_output_path(timestamp)
                self.current_file = output_path.open("a", encoding="utf-8")
                self.current_file_date = date_str
            self._current_file_day = day
            self._last_file_timestamp = timestamp

    def _flush_records_locked(self) -> None:
        """Write buffered JSONL lines to the open file.

        Caller must hold :attr:`_file_lock`.
        """
        if self._write_buffer:
            if self.current_file is not None:
                self.current_file.write("".join(self._write_buffer))
            self._write_buffer.clear()
            self._write_buffer_chars = 0

    def _write_record(self, record: dict[str, object]) -> None:
        """Write a record to the current output file.

        Thread-safe: writes are serialized by a lock.
        Records are batched into memory until a chunk is full, the day rolls
        over or the observer finalizes, then written as one string.

        Args:
            record: The record to write as a JSON line.
        """
        # One-shot encode uses the C encoder, matching ``json.dumps``/``json.dump``
        # byte for byte while reusing the module-level encoder instance.
        self._write_encoded_line(_JSON_ENCODER.encode(record) + "\n")

    def _write_encoded_line(self, line: str) -> None:
        """Buffer one already-encoded JSONL line.

        Thread-safe: writes are serialized by a lock. Buffered lines are
        written as one string once about a megabyte has accumulated.

        Args:
            line: The JSON line, including its trailing newline.
        """
        with self._file_lock:
            if self.current_file is not None:
                self._write_buffer.append(line)
                self._write_buffer_chars += len(line)
                if self._write_buffer_chars >= _WRITE_BUFFER_CHARS:
                    self._flush_records_locked()

    def _settlement_cost(self, resource: Resource) -> float:
        """Return a resource's billed hourly cost as if usage tiers did not exist."""
        if not self._tier_mixes or resource.resource_type not in TIERED_SERVICES:
            return self._billed_cost.get(resource.id, 0.0)
        if not is_billable(resource=resource):
            return 0.0
        return sum_line_items(self._first_tier_items(resource))

    def _get_hourly_cost(self, resource: Resource, *, use_lambda_cache: bool = False) -> float:
        """Get the hourly cost for a resource.

        Args:
            resource: The resource to get the cost for.
            use_lambda_cache: Whether to use the memoized exact Lambda price path.
                Demand re-pricing repeats the same function shapes many times while
                hourly checkpoints re-price every resource; only the former opts in.

        Returns:
            The hourly cost in USD. Returns 0.0 for unsupported resource types.
        """
        if isinstance(resource, DataTransferResource):
            return sum_line_items(
                self.pricing_loader.price_data_transfer(
                    gb_per_hour=resource.gb_per_hour,
                    region=resource.region,
                    from_region=resource.from_region_code,
                    to_region=resource.to_region_code,
                )
            )
        if isinstance(resource, EC2Resource):
            if resource.purchase_option == "spot":
                if resource.spot_price_multiplier is None:
                    return 0.0
                return sum_line_items(
                    self.pricing_loader.price_ec2(
                        service="ec2",
                        region=resource.region,
                        instance_type=resource.instance_type,
                        operating_system=resource.operating_system,
                        tenancy=resource.tenancy,
                        purchase_option="spot",
                        spot_price_multiplier=resource.spot_price_multiplier,
                        availability_zone=resolve_availability_zone(
                            resource.aws_id, resource.region, resource.availability_zone
                        ),
                    )
                )
            return sum_line_items(
                self.pricing_loader.price_ec2(
                    service="ec2",
                    region=resource.region,
                    instance_type=resource.instance_type,
                    operating_system=resource.operating_system,
                    tenancy=resource.tenancy,
                )
            )
        if isinstance(resource, CapacityReservationResource):
            return sum_line_items(
                self.pricing_loader.price_capacity_reservation(
                    region=resource.region,
                    instance_type=resource.instance_type,
                    operating_system=resource.operating_system,
                    instance_count=resource.instance_count,
                    used_count=resource.used_count,
                )
            )
        if isinstance(resource, ELBResource):
            return sum_line_items(
                self.pricing_loader.price_elb(
                    lb_type=resource.lb_type,
                    lcu_hours=resource.lcu_hours,
                    region=resource.region,
                )
            )
        if isinstance(resource, EBSResource):
            return sum_line_items(
                self.pricing_loader.price_ebs(
                    volume_type=resource.volume_type,
                    size_gb=resource.size_gb,
                    iops=resource.iops,
                    throughput=resource.throughput,
                    region=resource.region,
                )
            )
        if isinstance(resource, EBSSnapshotResource):
            return sum_line_items(
                self.pricing_loader.price_ebs_snapshot(
                    standard_gb=resource.standard_tier_gb,
                    archive_gb=resource.archive_tier_gb,
                    retrieval_gb=resource.pending_retrieval_gb,
                    early_delete_gb_hours=resource.pending_early_delete_gb_hours,
                    region=resource.region,
                )
            )
        if isinstance(resource, LambdaResource):
            if use_lambda_cache:
                return self.pricing_loader.get_lambda_hourly_price_cached(
                    memory_mb=resource.memory_mb,
                    region=resource.region,
                    estimated_invocations_per_hour=resource.invocations_per_hour,
                    avg_duration_ms=resource.avg_duration_ms,
                )
            return sum_line_items(
                self.pricing_loader.price_lambda(
                    memory_mb=resource.memory_mb,
                    region=resource.region,
                    estimated_invocations_per_hour=resource.invocations_per_hour,
                    avg_duration_ms=resource.avg_duration_ms,
                )
            )
        if isinstance(resource, DynamoDBResource):
            return sum_line_items(
                self.pricing_loader.price_dynamodb(
                    billing_mode=resource.billing_mode.value,
                    read_capacity_units=resource.read_capacity_units,
                    write_capacity_units=resource.write_capacity_units,
                    storage_gb=resource.storage_gb,
                    region=resource.region,
                    table_class=resource.table_class.value,
                )
            )
        if isinstance(resource, RDSResource):
            return sum_line_items(
                filter_rds_items_for_state(
                    self.pricing_loader.price_rds(
                        engine=resource.engine,
                        db_instance_class=resource.db_instance_class,
                        allocated_storage=resource.allocated_storage,
                        storage_type=resource.storage_type,
                        iops=resource.iops,
                        multi_az=resource.multi_az,
                        region=resource.region,
                        extended_support=resource.extended_support,
                        extended_support_tier=resource.extended_support_tier,
                        engine_version=resource.engine_version,
                    ),
                    resource.rds_state,
                )
            )
        if isinstance(resource, AuroraClusterResource):
            return sum_line_items(
                self.pricing_loader.price_aurora_cluster(
                    engine=resource.engine,
                    storage_gb=resource.storage_gb,
                    monthly_io_requests=resource.monthly_io_requests,
                    backup_storage_gb=resource.backup_storage_gb,
                    io_optimized=resource.storage_type == AURORA_IO_OPTIMIZED,
                    region=resource.region,
                    serving=resource.aurora_state is AuroraClusterState.AVAILABLE,
                )
            )
        if isinstance(resource, AuroraInstanceResource):
            return sum_line_items(
                self.pricing_loader.price_aurora_instance(
                    engine=resource.engine,
                    db_instance_class=resource.db_instance_class,
                    average_acu=resource.average_acu,
                    io_optimized=resource.storage_type == AURORA_IO_OPTIMIZED,
                    region=resource.region,
                )
            )
        if isinstance(resource, EKSClusterResource):
            return sum_line_items(
                self.pricing_loader.price_eks_cluster(
                    region=resource.region,
                    extended_support=resource.extended_support,
                )
            )
        if isinstance(resource, EKSNodeGroupResource):
            return sum_line_items(
                self.pricing_loader.price_eks_nodegroup(
                    instance_types=resource.instance_types,
                    desired_size=resource.desired_size,
                    region=resource.region,
                )
            )
        if isinstance(resource, ECSServiceResource):
            cpu = resource.tags.get("_cpu", "256")
            memory = resource.tags.get("_memory", "512")
            return sum_line_items(
                self.pricing_loader.price_ecs_service(
                    cpu=cpu,
                    memory=memory,
                    desired_count=resource.running_count,
                    launch_type=resource.launch_type.value,
                    region=resource.region,
                )
            )
        if isinstance(resource, ECSTaskResource):
            return sum_line_items(
                self.pricing_loader.price_ecs_fargate(
                    cpu=resource.cpu,
                    memory=resource.memory,
                    region=resource.region,
                    spot=resource.launch_type.value == "FARGATE_SPOT",
                )
            )
        if isinstance(resource, ElastiCacheResource):
            return sum_line_items(
                self.pricing_loader.price_elasticache(
                    node_type=resource.node_type,
                    engine=resource.engine,
                    num_nodes=resource.num_cache_nodes,
                    region=resource.region,
                )
            )
        if isinstance(resource, OpenSearchResource):
            return sum_line_items(
                self.pricing_loader.price_opensearch(
                    instance_type=resource.instance_type,
                    instance_count=resource.instance_count,
                    ebs_volume_size=resource.ebs_volume_size,
                    region=resource.region,
                    ebs_volume_type=resource.ebs_volume_type,
                    dedicated_master_enabled=resource.dedicated_master_enabled,
                    dedicated_master_type=resource.dedicated_master_type,
                    dedicated_master_count=resource.dedicated_master_count,
                )
            )
        if isinstance(resource, RedshiftResource):
            return sum_line_items(
                self.pricing_loader.price_redshift(
                    node_type=resource.node_type,
                    number_of_nodes=resource.number_of_nodes,
                    region=resource.region,
                )
            )
        if isinstance(resource, SQSQueueResource):
            return sum_line_items(
                self.pricing_loader.price_sqs(
                    fifo_queue=resource.fifo_queue,
                    monthly_requests=resource.monthly_requests,
                    region=resource.region,
                )
            )
        if isinstance(resource, SNSTopicResource):
            return sum_line_items(
                self.pricing_loader.price_sns(
                    monthly_notifications=resource.monthly_notifications,
                    region=resource.region,
                    fifo_topic=resource.fifo_topic,
                )
            )
        if resource.resource_type in TIERED_SERVICES:
            return sum_line_items(
                apply_tier_mixes(self._first_tier_items(resource), self._tier_mixes)
            )
        if isinstance(resource, NATGatewayResource):
            return sum_line_items(
                self.pricing_loader.price_natgateway(
                    data_processed_gb=resource.data_processed_gb,
                    region=resource.region,
                )
            )
        if isinstance(resource, PublicIPv4AddressResource):
            return sum_line_items(
                self.pricing_loader.price_public_ipv4(
                    address_status=resource.address_status, region=resource.region
                )
            )
        if isinstance(resource, TransitGatewayAttachmentResource):
            return sum_line_items(
                self.pricing_loader.price_transit_gateway_attachment(
                    gb_per_hour=resource.gb_per_hour, region=resource.region
                )
            )
        if isinstance(resource, CloudWatchLogsResource):
            stored_gb = resource.stored_bytes / (1024**3)
            ingested_gb_per_month = resource.ingested_bytes_per_month / (1024**3)
            return sum_line_items(
                self.pricing_loader.price_cloudwatchlogs(
                    stored_gb=stored_gb,
                    ingested_gb_per_month=ingested_gb_per_month,
                    region=resource.region,
                )
            )
        if isinstance(resource, CloudWatchAlarmResource):
            return sum_line_items(
                self.pricing_loader.price_cloudwatch_alarm(
                    alarm_type=resource.alarm_type,
                    metric_count=resource.metric_count,
                    region=resource.region,
                )
            )
        if isinstance(resource, CloudWatchDashboardResource):
            return sum_line_items(
                self.pricing_loader.price_cloudwatch_dashboard(metric_count=resource.metric_count)
            )
        if isinstance(resource, SecretsManagerResource):
            return sum_line_items(
                self.pricing_loader.price_secretsmanager(
                    monthly_api_calls=resource.monthly_api_calls,
                    region=resource.region,
                )
            )
        if isinstance(resource, KMSKeyResource):
            return sum_line_items(
                self.pricing_loader.price_kms(
                    key_spec=resource.key_spec,
                    monthly_requests=resource.monthly_requests,
                    key_manager=resource.key_manager,
                    region=resource.region,
                )
            )
        if isinstance(resource, BedrockResource):
            return sum_line_items(
                self.pricing_loader.price_bedrock(
                    provider=resource.provider,
                    model=resource.model_id,
                    tier=resource.tier,
                    input_tokens_per_hour=resource.hourly_input_tokens,
                    output_tokens_per_hour=resource.hourly_output_tokens,
                    cache_read_tokens_per_hour=resource.hourly_cache_read_tokens,
                    cache_write_tokens_per_hour=resource.hourly_cache_write_tokens,
                    region=resource.region,
                )
            )
        if isinstance(resource, SageMakerResource):
            return sum_line_items(
                self.pricing_loader.price_sagemaker(
                    instance_type=resource.instance_type,
                    use=resource.use,
                    instance_count=resource.instance_count,
                    region=resource.region,
                )
            )
        if isinstance(resource, AthenaWorkgroupResource):
            return sum_line_items(
                self.pricing_loader.price_athena_workgroup(
                    monthly_tb_scanned=resource.monthly_tb_scanned,
                    region=resource.region,
                )
            )
        if isinstance(resource, AthenaCapacityReservationResource):
            return sum_line_items(
                self.pricing_loader.price_athena_capacity_reservation(
                    dpus=resource.dpus,
                    region=resource.region,
                )
            )
        if isinstance(resource, GlueJobResource):
            return sum_line_items(
                self.pricing_loader.price_glue_job(
                    execution_class=resource.active_run_class.value,
                    dpu_minutes=resource.billed_dpu_minutes,
                    region=resource.region,
                )
            )
        if isinstance(resource, GlueCrawlerResource):
            return sum_line_items(
                self.pricing_loader.price_glue_crawler(
                    dpu_minutes=resource.billed_dpu_minutes,
                    region=resource.region,
                )
            )
        if isinstance(resource, GlueCatalogResource):
            return sum_line_items(
                self.pricing_loader.price_glue_catalog(
                    stored_objects=resource.stored_objects,
                    monthly_requests=resource.monthly_requests,
                    region=resource.region,
                )
            )
        return 0.0

    def _first_tier_items(self, resource: Resource) -> list[LineItem]:
        """Price a resource of a :data:`TIERED_SERVICES` type before volume tiers apply."""
        if isinstance(resource, S3BucketResource):
            usage = s3_storage.usage_from_key(extract_billing_key(resource))
            return self.pricing_loader.price_s3(**usage._asdict(), region=resource.region)
        if isinstance(resource, CloudFrontDistributionResource):
            return self.pricing_loader.price_cloudfront(
                monthly_requests=resource.monthly_requests,
                data_transfer_gb=resource.data_transfer_gb,
                region=resource.region,
            )
        if isinstance(resource, APIGatewayResource):
            return self.pricing_loader.price_apigateway(
                api_type=resource.api_type,
                monthly_requests=resource.monthly_requests,
                region=resource.region,
            )
        if isinstance(resource, VPCEndpointResource):
            return self.pricing_loader.price_vpc_endpoint(
                availability_zone_count=resource.availability_zone_count,
                gb_per_hour=resource.gb_per_hour,
                region=resource.region,
            )
        if isinstance(resource, CloudWatchMetricGroupResource):
            return self.pricing_loader.price_cloudwatch_metrics(
                metric_count=resource.metric_count,
                monthly_requests=resource.monthly_requests,
                monthly_metrics_requested=resource.monthly_metrics_requested,
                region=resource.region,
            )
        return []

    def _advance_usage_tiers(self, timestamp: datetime) -> None:
        """Bill the coming hour's usage against the monthly volume tiers.

        Runs at the hour boundary, once the hour's events have settled what every resource
        uses. A pool that changes tier changes the hourly cost of every resource drawing on
        it without any of them changing state, so each gets a ``usage_tier`` record. That
        keeps the ``cost_delta`` stream adding up to the hourly checkpoints.

        Args:
            timestamp: The start of the hour.
        """
        hour = self._ensure_utc(timestamp)
        month = (hour.year, hour.month)
        usages = {}
        for resource in self.world_state.get_all_resources():
            if resource.resource_type not in TIERED_SERVICES or not is_billable(resource=resource):
                continue
            usage = pool_usage(self._first_tier_items(resource))
            if usage:
                usages[resource.id] = (resource, usage)
        total = sum_pool_usage(usage for _, usage in usages.values())
        before = self._tier_mixes
        mixes = self._tier_meter.advance(hour, total)
        if month == self._tier_month:
            # A pool nobody uses this hour stays at the tier the month has reached.
            mixes |= {pool: mix for pool, mix in before.items() if pool not in total}
        self._tier_month = month
        self._tier_mixes = mixes
        first_billed = self._unbilled_anomaly_changes
        self._unbilled_anomaly_changes = set()
        changed = {pool for pool in before | mixes if before.get(pool) != mixes.get(pool)}
        if not changed:
            return
        for resource, usage in usages.values():
            if changed.isdisjoint(usage):
                continue
            self._refresh_demand_variation(resource)
            cost_before = self._billed_cost.get(resource.id, 0.0)
            self._record_state_change(
                resource, resource.state, resource.state, timestamp, cause="usage_tier"
            )
            origin = (self._resource_origin or {}).get(resource.id)
            if resource.id in first_billed and origin is not None:
                observation = self._observation_for(origin)
                observation.cost_delta_per_hour += self._billed_cost[resource.id] - cost_before

    def _usage_tier_detail(self, resource: Resource) -> list[dict[str, object]]:
        """Describe the tiers a resource's metered usage is billed at in the current hour."""
        detail: list[dict[str, object]] = []
        for item in self._first_tier_items(resource):
            if not item.tiers or item.quantity <= 0:
                continue
            for tier, units, total in self._tier_mixes.get(item.usage_type) or ((0, 1, 1),):
                detail.append(
                    {
                        "usage_type": item.usage_type,
                        "tier": tier + 1,
                        "share": units / total,
                        "rate": float(item.rate if tier == 0 else item.tiers[tier - 1].rate),
                    }
                )
        return detail

    def _billed_cost_delta(
        self, resource: Resource, *, known_cost_now: float | None = None
    ) -> float:
        """Return this resource's change in billed hourly cost, and record it.

        The delta is ``cost_now - cost_before``, where ``cost_now`` is the
        resource's hourly cost if :func:`is_billable` accepts it and ``0.0``
        otherwise, and ``cost_before`` is what this observer last recorded for
        the resource. Recording the post-change value is what makes the next
        event's delta correct.

        Why this is not derived from ``(old_state, new_state)``: the previous
        implementation decided billability from the base ``ResourceState``
        alone. Every service's base billable state is ``RUNNING`` or
        ``ACTIVE``, so that set was never wrong about *which* base state bills
        -- it was blind to the *sub-state* dimension that 18 of 20 services
        also require. Three consequences, all real in shipped scenarios:

        - ``modify_volume`` changes the price but not billability, so the delta
          was a flat ``0.0`` where cost genuinely moved. ``ec2_ebs_lifecycle``
          annotates one such event "Expected cost increase".
        - ``scale_eks_nodegroup``, ``update_opensearch_domain`` and
          ``modify_elasticache_cluster`` pass a *synthetic* ``UPDATING`` new
          state the resource never actually took, producing a spurious
          ``-cost``, while the completing transition passed ``(ACTIVE,
          ACTIVE)`` and so produced no matching ``+cost``. A scale cycle
          permanently lost that cost.
        - Billability could flip with no base-state change at all.

        Cost-difference form also handles re-pricing correctly, which a
        billability-flip form cannot: a volume resized 250 -> 500 GiB bills the
        difference, not the new total.

        Args:
            resource: The resource that changed, already mutated. The director
                calls ``_notify_state_change`` after the world update, so
                ``is_billable(resource=resource)`` reflects the new state.
            known_cost_now: The resource's already-computed hourly billed cost (0.0
                when non-billable), when the caller has priced it. A demand change
                has just priced the resource for its ``demand`` payload, and the
                shared interval-line-item path yields exactly the same cost as
                :meth:`_get_hourly_cost` for every demand-variable service, so
                re-pricing it here would repeat the work. ``None`` computes it.

        Returns:
            The change in hourly billed cost: positive when cost starts or
            rises, negative when it stops or falls.
        """
        if known_cost_now is None:
            cost_now = self._get_hourly_cost(resource) if is_billable(resource=resource) else 0.0
        else:
            cost_now = known_cost_now
        cost_before = self._billed_cost.get(resource.id, 0.0)
        self._billed_cost[resource.id] = cost_now
        return cost_now - cost_before

    def prime_baseline_costs(self) -> None:
        """Seed :attr:`_billed_cost` from the resources already in the world.

        Baseline resources are created under ``_suppress_notifications``, so
        they produce no ``on_state_change`` and the observer never sees them.
        Without seeding, the first event touching a baseline resource would
        read ``cost_before`` as ``0.0`` and report its entire hourly cost as a
        fresh delta -- a stop would net to zero instead of ``-cost``.

        The director calls this right after baseline initialization, alongside
        the equivalent priming of ``previous_hour_cost``.
        """
        for resource in self.world_state.get_all_resources():
            self._billed_cost[resource.id] = (
                self._get_hourly_cost(resource) if is_billable(resource=resource) else 0.0
            )
            self._settlement_costs[resource.id] = self._settlement_cost(resource)
            self._demand_variation.pop(resource.id, None)
            self._demand_baseline_cost.pop(resource.id, None)

    def _interval_tier_mixes(self, resource: Resource) -> tuple[tuple[str, TierMix], ...]:
        """Return the current hour's tier mixes for an interval of ``resource``."""
        if resource.resource_type not in TIERED_SERVICES:
            return ()
        return tuple(self._tier_mixes.items())

    def _interval_hourly_cost(
        self,
        resource: Resource,
        baseline_attributes: Mapping[str, float] | None = None,
        *,
        tiered: bool = True,
    ) -> float:
        """Price one hour of a resource through the shared interval-line-item path.

        Used for the demand ground-truth fields only. Both CUR 2.0 and the
        commitment allocator price an interval's line items with
        :func:`get_interval_line_items`; pricing the baseline copy the same way
        keeps the reported ``baseline_hourly_cost`` and the variation cache on
        the same arithmetic as the bill they explain. A baseline copy is made
        with :meth:`pydantic.BaseModel.model_copy`, so the live resource is
        never mutated.

        Args:
            resource: The resource to price.
            baseline_attributes: Demand attributes to override with their baseline
                values, or ``None`` to price the resource as it stands.
            tiered: Whether to apply the current usage tiers, or price at the first tier.

        Returns:
            The resource's unblended, pre-commitment, pre-discount list cost for
            one hour.
        """
        target: Resource = resource
        if baseline_attributes:
            updates: dict[str, object] = {}
            for name, value in baseline_attributes.items():
                if not hasattr(resource, name):
                    continue
                current = getattr(resource, name)
                if isinstance(current, int) and not isinstance(current, bool):
                    updates[name] = int(round(value))
                else:
                    updates[name] = float(value)
            target = resource.model_copy(update=updates)
        hour_start = self.world_state.current_time
        interval = BillingInterval(
            resource_id=target.aws_id,
            resource_type=target.resource_type,
            account_id=target.account_id,
            region=target.region,
            start_time=hour_start,
            end_time=hour_start + timedelta(hours=1),
            key=extract_billing_key(target),
            is_billable=True,
            availability_zone=target.availability_zone,
            tier_mixes=self._interval_tier_mixes(target) if tiered else (),
        )
        return sum_line_items(get_interval_line_items(interval, self.pricing_loader))

    def _demand_hourly_costs(
        self,
        resource: Resource,
        baselines: Mapping[str, float],
        *,
        known_billable: bool = False,
    ) -> tuple[float, float]:
        """Return ``(baseline_hourly_cost, hourly_cost)`` for a resource.

        A non-billable resource contributes nothing to the checkpoint total at
        either attribute set, so both costs are ``0.0``. The baseline side is
        cached per resource across demand changes until a scripted event
        invalidates it; the current side prices the live resource directly.

        Args:
            resource: The live resource.
            baselines: Baseline values for every demand-owned attribute on it.
            known_billable: Whether the caller has already established that the
                resource is billable. The demand process only notifies for billable
                resources whose metered attributes stayed billable, so its demand
                hook can skip the repeated billability dispatch; other callers
                (scripted event refreshes) leave this ``False``.

        Returns:
            The list cost at baseline attributes and at current attributes.
        """
        if not known_billable and not is_billable(resource=resource):
            return 0.0, 0.0
        cached = self._demand_baseline_cost.get(resource.id)
        if cached is not None and cached[0] == baselines:
            baseline_cost = cached[1]
        else:
            baseline_cost = self._interval_hourly_cost(resource, baselines)
            self._demand_baseline_cost[resource.id] = (baselines, baseline_cost)
        # Pricing the live resource directly yields the same list cost as the
        # interval-line-item path (both call the same price_* method with the same
        # arguments) without rebuilding a billing key and line-item list. Lambda is
        # the majority of demand changes and its memoized price takes the same
        # four attributes directly, skipping the type dispatch.
        if isinstance(resource, LambdaResource):
            hourly_cost = self.pricing_loader.get_lambda_hourly_price_cached(
                memory_mb=resource.memory_mb,
                region=resource.region,
                estimated_invocations_per_hour=resource.invocations_per_hour,
                avg_duration_ms=resource.avg_duration_ms,
            )
        else:
            # Identical parameter sets recur across resources and hours (the
            # same rounded demand values), so caching the list price by the
            # billing key avoids repeating the line-item copy and Decimal sum.
            # Tiered services also depend on the current pooled tier mix, so
            # that mix is part of their cache key.
            if resource.resource_type in TIERED_SERVICES:
                mixes_key = tuple(sorted(self._tier_mixes.items()))
                cost_key: tuple[Any, ...] = (
                    resource.resource_type,
                    extract_billing_key(resource),
                    mixes_key,
                )
            else:
                cost_key = (resource.resource_type, extract_billing_key(resource))
            cache = self._demand_cost_cache
            cached_hourly = cache.get(cost_key)
            if cached_hourly is None:
                cached_hourly = self._get_hourly_cost(resource, use_lambda_cache=True)
                if len(cache) >= _DEMAND_COST_CACHE_LIMIT:
                    cache.clear()
                cache[cost_key] = cached_hourly
            hourly_cost = cached_hourly
        return baseline_cost, hourly_cost

    def _refresh_demand_variation(self, resource: Resource) -> None:
        """Rebase scripted attribute changes and refresh this resource's variation.

        Called from the observer hooks that can alter a resource's cost without
        a demand notification: a scripted state change or ``update_*``, a tag
        change carrying an S3 storage update, and termination. Only resources
        the demand process has already re-priced have baselines to compare
        against; everything else stays out of the cache.

        A scripted update writes the same metered attributes the demand process
        does. The demand process adopts that value as its new baseline on the
        next block, so ground truth adopts it here immediately: any attribute
        whose current value differs from the last value the demand process wrote
        becomes the new baseline. That keeps the variation cache equal to the
        gap between the current bill and the no-demand bill after every event.

        Args:
            resource: The resource whose state or attributes just changed.
        """
        attributes = self._demand_attribute_state.get(resource.id)
        if attributes is None:
            return
        self._demand_baseline_cost.pop(resource.id, None)
        for name, pair in attributes.items():
            current = float(getattr(resource, name))
            if current != pair[1]:
                attributes[name] = (current, current)
        baselines = {name: values[0] for name, values in attributes.items()}
        baseline_cost, hourly_cost = self._demand_hourly_costs(resource, baselines)
        self._demand_variation[resource.id] = hourly_cost - baseline_cost

    def on_demand_rebase(self, resource: Resource, attribute_names: Sequence[str]) -> None:
        """Adopt explicitly supplied scripted attribute values as new demand baselines.

        Called by the director right after an ``update_*`` handler writes a demand-owned
        attribute, before the handler's own notification. Comparing current values with the
        last demand-written value misses a write equal to that value, so the hook names the
        attributes the caller supplied instead. Only attributes already tracked for this
        resource are updated; no event record is emitted here.

        Args:
            resource: The resource whose metered attributes were written.
            attribute_names: The demand-owned attributes the update explicitly supplied.
        """
        attributes = self._demand_attribute_state.get(resource.id)
        if attributes is None:
            return
        if self._resource_origin is not None:
            origin = self._resource_origin.get(resource.id)
            if origin is not None:
                observation = self._observation_for(origin)
                if resource.id not in observation.raised:
                    baselines = {name: values[0] for name, values in attributes.items()}
                    self._pending_anomaly_baseline[resource.id] = self._interval_hourly_cost(
                        resource, baselines, tiered=False
                    )
        changed = False
        for name in attribute_names:
            if name not in attributes:
                continue
            current = float(getattr(resource, name))
            if attributes[name] != (current, current):
                attributes[name] = (current, current)
                changed = True
        if not changed:
            return
        self._demand_baseline_cost.pop(resource.id, None)
        baselines = {name: values[0] for name, values in attributes.items()}
        baseline_cost, hourly_cost = self._demand_hourly_costs(resource, baselines)
        self._demand_variation[resource.id] = hourly_cost - baseline_cost

    def _demand_variation_total(self) -> float:
        """Sum the cached demand variation of every billable resource.

        Reads only the per-resource cache populated by demand changes and
        scripted events, never re-pricing the world each hour. Returns exactly
        ``0.0`` while the cache is empty (demand disabled, or nothing varied).

        Returns:
            The hour's total demand-driven difference between current and
            baseline list cost.
        """
        total = 0.0
        for resource_id, variation in self._demand_variation.items():
            if variation == 0.0:
                continue
            resource = self.world_state.resources.get(resource_id)
            if resource is not None and is_billable(resource=resource):
                total += variation
        return total

    def prime_previous_hour_cost(self, timestamp: datetime) -> None:
        """Seed ``previous_hour_cost`` from the commitment-aware hour-0 summary.

        Only used when the ledger holds at least one commitment: the
        checkpoints that follow report amortized commitment cost, so the hour-0
        baseline must come from the same accounting model or the first delta
        would compare two different notions of "cost". The window is the one
        the first checkpoint will summarize -- ``[timestamp, timestamp + 1h)``
        -- matching CUR 2.0's interval-driven billing of that hour.

        Args:
            timestamp: The simulation start time (possibly naive; normalized
                to UTC here).
        """
        hour_start = self._ensure_utc(timestamp)
        summary = self._commitment_aware_summary(hour_start, hour_start + timedelta(hours=1))
        self.previous_hour_cost = float(summary.total_amortized_cost)

    def _commitment_aware_summary(
        self, hour_start: datetime, hour_end: datetime
    ) -> HourCommitmentSummary:
        """Summarize one UTC hour of usage allocated through the commitment ledger.

        Args:
            hour_start: Start of the hour (UTC).
            hour_end: End of the hour (UTC), normally ``hour_start + 1h``.

        Returns:
            The engine's :class:`~curgen.commitments.engine.HourCommitmentSummary`
            for the hour.
        """
        return self._commitment_aware_allocation(hour_start, hour_end).summary

    def _commitment_aware_allocation(
        self, hour_start: datetime, hour_end: datetime
    ) -> HourAllocationResult:
        """Allocate one UTC hour of usage through the commitment ledger.

        The full result is returned, not only its summary, because the
        adjustment calculation needs the hour's per-line-item charged amounts,
        the same records CUR 2.0 renders.

        Args:
            hour_start: Start of the hour (UTC).
            hour_end: End of the hour (UTC), normally ``hour_start + 1h``.

        Returns:
            The engine's :class:`~curgen.commitments.engine.HourAllocationResult`.
        """
        rows = self._hourly_usage_rows(hour_start, hour_end)
        if self._commitment_pricing is None:
            self._commitment_pricing = CommitmentPricingProvider()
        return allocate_hour(
            rows,
            self.commitment_ledger,
            hour_start=hour_start,
            hour_end=hour_end,
            payer_account_ids=self._payer_account_ids,
            pricing_provider=self._commitment_pricing,
            ri_od_rates=self._ri_on_demand_rates(),
        )

    def _ri_on_demand_rates(self) -> dict[str, Decimal]:
        """Return the per-RI public on-demand rates used for RI allocation.

        Every RI service the allocator matches needs the on-demand rate of the
        reserved shape -- not just EC2 -- so this delegates to the shared
        resolver the CUR 2.0 renderer uses, and caches the result for the rest
        of the run.

        Returns:
            A map from ``commitment_id`` to the RI's hourly on-demand rate.
        """
        if not self._ri_od_rates_resolved:
            self._ri_od_rates = resolve_ri_on_demand_rates(
                self.commitment_ledger, self.pricing_loader
            )
            self._ri_od_rates_resolved = True
        return self._ri_od_rates

    def _hourly_usage_rows(self, hour_start: datetime, hour_end: datetime) -> list[HourlyUsageRow]:
        """Build one commitment-allocation row per billable line item of an hour.

        This mirrors CUR 2.0's interval expansion: billability is delegated to
        the interval ledger's predicate, and each interval's descriptive
        metadata and priced line items are resolved by the shared expansion
        helpers, so ground truth allocates commitments over the same usage the
        bill contains rather than a parallel approximation of it.

        Args:
            hour_start: Start of the hour (UTC).
            hour_end: End of the hour (UTC), normally ``hour_start + 1h``.

        Returns:
            The hour's uncovered usage rows.
        """
        rows: list[HourlyUsageRow] = []
        intervals = [
            BillingInterval(
                resource_id=resource.aws_id,
                resource_type=resource.resource_type,
                account_id=resource.account_id,
                region=resource.region,
                start_time=hour_start,
                end_time=hour_end,
                key=extract_billing_key(resource),
                is_billable=True,
                availability_zone=resource.availability_zone,
                tier_mixes=self._interval_tier_mixes(resource),
            )
            for resource in self.world_state.get_all_resources()
            if is_billable(resource=resource)
        ]
        intervals.extend(self._one_time_intervals(hour_start).values())
        for interval in intervals:
            meta = get_interval_cur_metadata(interval, self.pricing_loader, include_pricing=False)
            region = interval.region
            availability_zone = (
                resolve_availability_zone(interval.resource_id, region, interval.availability_zone)
                if meta.product_code in _ZONAL_PRODUCT_CODES and region
                else None
            )
            # EC2 billing keys carry the platform at slots 4 and 5 (WP-16); every
            # other service keeps the neutral defaults the allocator ignores.
            service = pricing_service_for_resource_type(interval.resource_type)
            is_ec2 = service == "ec2"
            operating_system = str(interval.key[4]) if is_ec2 and len(interval.key) > 4 else "Linux"
            tenancy = str(interval.key[5]) if is_ec2 and len(interval.key) > 5 else "Shared"
            engine, multi_az = ri_scope_attributes(interval)
            for item in get_interval_line_items(interval, self.pricing_loader):
                rows.append(
                    HourlyUsageRow(
                        usage_start=hour_start,
                        usage_end=hour_end,
                        resource_id=interval.billed_resource_id,
                        account_id=interval.account_id,
                        region=region,
                        availability_zone=availability_zone,
                        service=service,
                        product_code=meta.product_code,
                        usage_type=item.usage_type,
                        operation=item.operation,
                        quantity=Decimal(str(item.quantity)),
                        od_rate=Decimal(str(item.rate)),
                        pricing_unit=item.unit,
                        instance_type=instance_type_from_usage_type(
                            service, item.usage_type, meta.instance_type
                        ),
                        operating_system=operating_system,
                        tenancy=tenancy,
                        engine=engine,
                        multi_az=multi_az,
                        is_spot=(item.product_attributes.get("spot") == "True")
                        or ("Spot" in item.usage_type),
                        interval_idx=-1,
                        public_on_demand_rate=Decimal(str(item.on_demand_rate)),
                    )
                )
        return rows

    def _period_start_for(self, value: datetime) -> datetime:
        """Start of the calendar billing period containing ``value``."""
        moment = self._ensure_utc(value)
        return moment.replace(day=1, hour=0, minute=0, second=0, microsecond=0)

    def _accumulate_resources(
        self,
        hour_start: datetime,
        hour_end: datetime,
        allocation: HourAllocationResult | None = None,
    ) -> None:
        """Fold one hour's charges into the adjustment and support buckets.

        Commitment-free runs price the hour from the same line items the bill
        decomposes into; a commitment-aware run reuses the allocation the
        checkpoint already computed, so ground truth keys exactly the amounts
        CUR 2.0 renders. Does nothing unless the scenario declares adjustments
        or a support plan.

        Every amount folded into the adjustment accumulator is net of the
        scenario's discount, at the rate the matching rendered row carries, so a
        credit or tax applies to the after-discount charge in all three outputs.
        The support accumulator gets the opposite: the *gross* charge, because
        the AWS Support fee base is monthly spend before discounts. The hourly
        checkpoints themselves are unaffected by either: they keep reporting the
        public-rate charges.

        Args:
            hour_start: Start of the hour (UTC).
            hour_end: End of the hour (UTC).
            allocation: The hour's allocation, when the ledger is non-empty.
        """
        adjustment_costs = self._base_costs
        support_costs = self._support_costs
        if adjustment_costs is None and support_costs is None:
            return
        if allocation is None:
            for row in self._hourly_usage_rows(hour_start, hour_end):
                period_start = self._period_start_for(row.usage_start)
                usage_date = self._ensure_utc(row.usage_start).date()
                if adjustment_costs is not None:
                    amount = self._discounted_amount(row.quantity * row.od_rate, row.service)
                    adjustment_costs.add(
                        period_start=period_start,
                        account_id=row.account_id,
                        product_code=row.product_code,
                        billing_entity=AWS_BILLING_ENTITY,
                        usage_date=usage_date,
                        amount=amount,
                        eligible=amount,
                        resource_id=row.resource_id,
                    )
                if support_costs is not None:
                    support_costs.add(
                        period_start=period_start,
                        account_id=row.account_id,
                        product_code=row.product_code,
                        billing_entity=AWS_BILLING_ENTITY,
                        usage_date=usage_date,
                        amount=row.quantity * row.od_rate,
                        eligible=0,
                    )
            return
        for allocated in allocation.allocated_rows:
            period_start = self._period_start_for(allocated.usage_start)
            usage_date = self._ensure_utc(allocated.usage_start).date()
            if adjustment_costs is not None:
                amount = self._discounted_amount(
                    allocated.unblended_cost,
                    self._allocation_fee_service(allocated.commitment_id, allocated.service)
                    if allocated.line_item_type != "Usage"
                    else allocated.service,
                    line_item_type=allocated.line_item_type,
                )
                adjustment_costs.add(
                    period_start=period_start,
                    account_id=allocated.account_id,
                    product_code=allocated.product_code,
                    billing_entity=AWS_BILLING_ENTITY,
                    usage_date=usage_date,
                    amount=amount,
                    eligible=amount,
                    resource_id=allocated.resource_id,
                )
            if support_costs is not None:
                support_costs.add(
                    period_start=period_start,
                    account_id=allocated.account_id,
                    product_code=allocated.product_code,
                    billing_entity=AWS_BILLING_ENTITY,
                    usage_date=usage_date,
                    amount=allocated.unblended_cost,
                    eligible=0,
                )
        for tally in allocation.ri_tallies:
            key = (self._period_start_for(tally.usage_start), tally.commitment_id)
            entry = self._ri_recurring_fees.get(key)
            if entry is None:
                self._ri_recurring_fees[key] = [
                    self._ensure_utc(tally.usage_start),
                    tally.total_recurring_fee,
                ]
            else:
                entry[1] += tally.total_recurring_fee
        for fee in (*allocation.sp_recurring_fee_rows, *allocation.upfront_fee_rows):
            period_start = self._period_start_for(fee.usage_start)
            usage_date = self._ensure_utc(fee.usage_start).date()
            if adjustment_costs is not None:
                amount = self._discounted_amount(
                    fee.unblended_cost,
                    self._allocation_fee_service(fee.commitment_id, fee.service),
                )
                eligible = (
                    Decimal(0) if fee.line_item_type in _UPFRONT_FEE_LINE_ITEM_TYPES else amount
                )
                adjustment_costs.add(
                    period_start=period_start,
                    account_id=fee.account_id,
                    product_code=fee.product_code,
                    billing_entity=AWS_BILLING_ENTITY,
                    usage_date=usage_date,
                    amount=amount,
                    eligible=eligible,
                )
            if support_costs is not None:
                support_costs.add(
                    period_start=period_start,
                    account_id=fee.account_id,
                    product_code=fee.product_code,
                    billing_entity=AWS_BILLING_ENTITY,
                    usage_date=usage_date,
                    amount=fee.unblended_cost,
                    eligible=0,
                )

    def _discounted_amount(
        self,
        amount: Decimal,
        service: str,
        *,
        marketplace: bool = False,
        line_item_type: str | None = None,
    ) -> Decimal:
        """Return one charge net of the scenario's discount.

        The rate is resolved from the charge's ``service`` exactly as the CUR
        2.0 and FOCUS renderers resolve it, so the base ground truth feeds
        :func:`curgen.adjustments.compute_adjustments` is the amount those
        renderers bill.

        Args:
            amount: The public-rate amount.
            service: The charge's ``service`` value (its ``resource_type``, a
                commitment fee's service, or the Marketplace sentinel).
            marketplace: Whether the charge is an AWS Marketplace one, whose
                rate only ``discount.include_marketplace`` can set.
            line_item_type: The charge's line-item type, when it has one; the
                ``SavingsPlan*`` pair is never discounted (see
                :data:`curgen.discounts.DISCOUNT_EXEMPT_LINE_ITEM_TYPES`).

        Returns:
            The after-discount amount, or ``amount`` unchanged when no rate
            applies or the scenario declares no discount.
        """
        discount = self._discount
        if discount is None or line_item_type in DISCOUNT_EXEMPT_LINE_ITEM_TYPES:
            return amount
        fraction = Decimal(str(discount.rate_for(service, marketplace=marketplace)))
        if fraction <= 0:
            return amount
        return amount * (1 - fraction)

    def _allocation_fee_service(self, commitment_id: str | None, fallback: str) -> str:
        """Return the service key a commitment's own charges are discounted under.

        A reservation prices one service, so its fee takes that service's rate.
        A savings plan spans services, so its fee takes
        :data:`~curgen.commitments.sp_allocator.SAVINGS_PLAN_FEE_SERVICE`, which
        matches no per-service override and therefore the default rate -- the
        same key CUR 2.0 and FOCUS use for a plan's fee rows.

        Args:
            commitment_id: The commitment the charge was attributed to.
            fallback: The service the row itself carries, for a commitment the
                ledger does not hold.

        Returns:
            The service key to resolve the discount rate with.
        """
        commitment = self._commitments_by_id().get(commitment_id or "")
        if commitment is None:
            return fallback
        if isinstance(commitment, SavingsPlanCommitment):
            return SAVINGS_PLAN_FEE_SERVICE
        return commitment.service

    def _commitments_by_id(self) -> dict[str, Commitment]:
        """Return the ledger's commitments keyed by ID."""
        if self._commitments_by_id_cache is None:
            self._commitments_by_id_cache = {
                commitment.commitment_id: commitment
                for commitment in self.commitment_ledger.commitments
            }
        return self._commitments_by_id_cache

    @staticmethod
    def _ensure_utc(timestamp: datetime) -> datetime:
        """Return ``timestamp`` as an aware UTC datetime.

        Commitment start/end times are always aware UTC, while the director's
        simulation clock may be naive; every comparison between the two has to
        normalize first.

        Args:
            timestamp: The timestamp to normalize. Naive values are read as UTC.

        Returns:
            An equivalent timezone-aware UTC datetime.
        """
        if timestamp.tzinfo is None:
            return timestamp.replace(tzinfo=UTC)
        return timestamp.astimezone(UTC)

    def _calculate_total_expected_cost(self) -> float:
        """Calculate the total expected hourly cost for all billable resources.

        Billability is delegated to :func:`curgen.billing_interval.is_billable`,
        the same predicate the interval ledger uses to decide what CUR bills.
        A base-state check of ``RUNNING``/``ACTIVE`` is not sufficient: several
        services carry a sub-state that leaves the billable range while the
        base state stays put. A disabled CloudFront distribution is the clear
        case -- ``disable_cloudfront_distribution`` moves ``cloudfront_state``
        off ``DEPLOYED`` and clears ``enabled``, but never touches
        ``resource.state``, so a base-state check keeps billing it forever
        after CUR has correctly stopped.

        Sharing one predicate with the ledger is the point: ground truth is
        this project's answer key, and an answer key derived from a second,
        parallel notion of "billable" can drift from the bill it is supposed
        to verify.

        Returns:
            The sum of hourly costs for every resource ``is_billable()``
            accepts.
        """
        return sum(
            self._get_hourly_cost(resource)
            for resource in self.world_state.get_all_resources()
            if is_billable(resource=resource)
        )

    def on_state_change(
        self,
        resource: Resource,
        old_state: ResourceState,
        new_state: ResourceState,
        timestamp: datetime,
    ) -> None:
        """Handle a resource state change event.

        Records the state change with cost delta to the JSONL output. The
        ``cause`` comes from the world state's per-resource record, which the
        director sets from the active cause when the change was made:
        ``"scripted_event"``, ``"stochastic_event"`` or ``"automatic_restart"``
        (with delayed transitions inheriting the cause that started them).

        Args:
            resource: The resource that changed state.
            old_state: The previous state of the resource.
            new_state: The new state of the resource.
            timestamp: The simulation time when the change occurred.
        """
        self._refresh_demand_variation(resource)
        self._record_state_change(
            resource,
            old_state,
            new_state,
            timestamp,
            cause=self.world_state.change_cause(resource.id),
        )

    def on_spot_price_change(self, resource: Resource, timestamp: datetime) -> None:
        """Record a daily Spot re-pricing as a ``state_change`` with cause ``spot_price``.

        The resource's state did not change; only its hourly rate moved. The
        record keeps the delta stream reconcilable with the hourly checkpoints
        and is never treated as an anomaly effect.

        Args:
            resource: The Spot EC2 instance whose rate multiplier changed.
            timestamp: The UTC day boundary timestamp.
        """
        self._record_state_change(
            resource,
            resource.state,
            resource.state,
            timestamp,
            cause="spot_price",
        )

    def on_capacity_reservation_change(
        self, resource: Resource, timestamp: datetime, trigger: Resource
    ) -> None:
        """Record reserved capacity gained or given up, with cause ``capacity_reservation``.

        The cost of unused capacity falls by what the instance filling it costs, so an
        anomaly that started the instance is credited with both.

        Args:
            resource: The reservation or instance that changed.
            timestamp: The simulation time of the change.
            trigger: The instance or reservation whose change caused it.
        """
        self._record_state_change(
            resource,
            resource.state,
            resource.state,
            timestamp,
            cause="capacity_reservation",
            origin_id=trigger.id,
        )

    def on_demand_change(
        self,
        resource: Resource,
        timestamp: datetime,
        detail: DemandChangeDetail | None = None,
    ) -> None:
        """Handle a demand-driven re-pricing of a resource's metered attributes.

        The resource's state did not change, but its hourly cost did, so this records a
        ``state_change`` with the state repeated on both sides and ``cause`` ``"demand"``.
        Recording it is what keeps the answer key reconcilable:
        ``tests/test_ground_truth_reconciliation.py`` asserts that per-event ``cost_delta``
        values integrate exactly to the hourly checkpoints, and a re-pricing that split the
        interval ledger without an event here would leave a silent step in the series.

        The delta still comes from :meth:`_billed_cost_delta` over the mutated resource rather
        than from the demand process's own arithmetic: the observer's job is to report the
        cost, not to know how the quantity got there, and a service whose price has a tier or a
        free allowance would not price linearly with the multiplier.

        When ``detail`` is given, the record also carries a ``demand`` object: the applied
        multiplier, each attribute's baseline and value, and the resource's hourly list cost at
        baseline attributes versus current attributes. The same baseline/current gap refreshes
        the per-resource variation cache the hourly checkpoint sums.

        Args:
            resource: The resource whose metered attributes were repriced.
            timestamp: The simulation time of the demand block boundary.
            detail: The multiplier and per-attribute baseline/value pairs behind the
                re-pricing, or ``None`` for a caller that does not have them.
        """
        demand_payload: dict[str, object] | None = None
        known_cost_now: float | None = None
        if detail is not None:
            # The JSON encoder's per-record setup costs more than a hand-built line
            # for the common shapes. Only the allowlisted record shapes take the
            # direct path; anomaly runs and every other service keep the generic
            # encoder.
            direct = not self._anomaly_event_stats and type(resource) in _DIRECT_DEMAND_RECORD_TYPES
            attributes: dict[str, tuple[float, float]] = {}
            baselines: dict[str, float] = {}
            payload_attributes: dict[str, dict[str, float]] = {}
            for name, (baseline, value) in detail.attributes.items():
                baseline_f = float(baseline)
                value_f = float(value)
                attributes[name] = (baseline_f, value_f)
                baselines[name] = baseline_f
                if not direct:
                    payload_attributes[name] = {"baseline": baseline_f, "value": value_f}
            self._demand_attribute_state[resource.id] = attributes
            baseline_cost, hourly_cost = self._demand_hourly_costs(
                resource, baselines, known_billable=True
            )
            self._demand_variation[resource.id] = hourly_cost - baseline_cost
            known_cost_now = hourly_cost
            if direct:
                self._record_demand_change_direct(
                    resource,
                    timestamp,
                    float(detail.factor),
                    attributes,
                    baseline_cost,
                    hourly_cost,
                )
                return
            demand_payload = {
                "factor": float(detail.factor),
                "attributes": payload_attributes,
                "baseline_hourly_cost": baseline_cost,
                "hourly_cost": hourly_cost,
            }
        self._record_state_change(
            resource,
            resource.state,
            resource.state,
            timestamp,
            cause="demand",
            demand=demand_payload,
            known_cost_now=known_cost_now,
        )

    def _record_demand_change_direct(
        self,
        resource: Resource,
        timestamp: datetime,
        factor: float,
        attributes: Mapping[str, tuple[float, float]],
        baseline_cost: float,
        hourly_cost: float,
    ) -> None:
        """Append a demand ``state_change`` line without a record dict or encoder.

        Byte-for-byte the line :meth:`_record_state_change` writes for the same
        change, for a resource whose record adds no type-specific fields beyond
        Lambda's and Bedrock's and in a run with no anomalies (so no settlement snapshot is
        read). Demand changes are the bulk of ground truth in a business-cadence
        run, and building the nested payload dicts then encoding one small record
        at a time was a large share of its cost.

        Args:
            resource: The re-priced resource.
            timestamp: When the demand change happened.
            factor: The multiplier applied (``DemandChangeDetail.factor``).
            attributes: ``{attribute: (baseline, value)}`` in record order.
            baseline_cost: Hourly list cost at the baseline attributes.
            hourly_cost: Hourly list cost at the current attributes.
        """
        if self._last_file_timestamp != timestamp or self.current_file is None:
            self._ensure_file_for_date(timestamp)
        cost_before = self._billed_cost.get(resource.id, 0.0)
        self._billed_cost[resource.id] = hourly_cost
        cost_delta = hourly_cost - cost_before
        if not self._tier_mixes or resource.resource_type not in TIERED_SERVICES:
            # Matches _settlement_cost's fast path without the extra call.
            self._settlement_costs[resource.id] = hourly_cost
        else:
            self._settlement_costs[resource.id] = self._settlement_cost(resource)
        state = self._last_recorded_state.get(resource.id, resource.state)
        self._last_recorded_state[resource.id] = state
        cache_key = (resource.id, state, resource.resource_type)
        chunks = self._demand_record_chunks.get(cache_key)
        if chunks is None:
            state_text = encode_basestring_ascii(state.value)
            middle = (
                ', "event_type": "state_change", "resource_id": '
                + encode_basestring_ascii(resource.aws_id)
                + ', "resource_type": '
                + encode_basestring_ascii(resource.resource_type)
                + ', "previous_state": '
                + state_text
                + ', "new_state": '
                + state_text
                + ', "cost_delta": '
            )
            if isinstance(resource, LambdaResource):
                lambda_head = (
                    ', "function_name": '
                    + encode_basestring_ascii(resource.function_name)
                    + ', "runtime": '
                    + encode_basestring_ascii(resource.runtime)
                    + ', "memory_mb": '
                    + str(resource.memory_mb)
                    + ', "invocations_per_hour": '
                )
                lambda_tail = ', "avg_duration_ms": '
            else:
                lambda_head = ""
                lambda_tail = ""
            chunks = (middle, lambda_head, lambda_tail)
            cache = self._demand_record_chunks
            if len(cache) >= _DEMAND_RECORD_CACHE_LIMIT:
                cache.clear()
            cache[cache_key] = chunks
        middle, lambda_head, lambda_tail = chunks
        fmt = _json_float
        if isinstance(resource, LambdaResource):
            service_fields = (
                f"{lambda_head}{resource.invocations_per_hour}"
                f"{lambda_tail}{resource.avg_duration_ms}"
            )
        elif isinstance(resource, BedrockResource) and resource.iam_principal is not None:
            service_fields = f', "iam_principal": {encode_basestring_ascii(resource.iam_principal)}'
        else:
            service_fields = ""
        if len(attributes) == 1:
            ((attribute_name, (baseline, value)),) = attributes.items()
            rendered_attributes = (
                f'"{attribute_name}": {{"baseline": {fmt(baseline)}, "value": {fmt(value)}}}'
            )
        else:
            rendered_attributes = ", ".join(
                f'"{name}": {{"baseline": {fmt(baseline)}, "value": {fmt(value)}}}'
                for name, (baseline, value) in attributes.items()
            )
        line = (
            f'{{"timestamp": "{format_utc(timestamp)}"{middle}{fmt(cost_delta)}'
            f', "cause": "demand"{service_fields}, "demand": {{"factor": {fmt(factor)}'
            f', "attributes": {{{rendered_attributes}}}'
            f', "baseline_hourly_cost": {fmt(baseline_cost)}'
            f', "hourly_cost": {fmt(hourly_cost)}}}}}\n'
        )
        self._write_encoded_line(line)
        self.changes_this_hour += 1

    def _record_state_change(
        self,
        resource: Resource,
        old_state: ResourceState,
        new_state: ResourceState,
        timestamp: datetime,
        *,
        cause: str,
        demand: Mapping[str, object] | None = None,
        known_cost_now: float | None = None,
        origin_id: str | None = None,
    ) -> None:
        """Write one ``state_change`` record for ``resource``.

        ``previous_state`` is always the ``new_state`` of the resource's preceding
        record, so replaying the stream never meets a gap. ``old_state`` is used only
        for the first record. Re-pricing records change no state, so they repeat the
        last recorded one on both sides.

        Args:
            resource: The resource the event is about. Its current attributes are what the
                cost delta is computed from.
            old_state: The state before the event, for a resource with no earlier record.
            new_state: The state after the event.
            timestamp: The simulation time when the event occurred.
            cause: Why this record exists: ``"scripted_event"`` for a scripted lifecycle
                transition, ``"stochastic_event"`` for stochastic churn,
                ``"automatic_restart"`` for an RDS seven-day automatic restart, ``"demand"``
                for a demand-driven re-pricing, ``"spot_price"`` for a daily Spot re-pricing,
                ``"usage_tier"`` when the month's usage reaches another volume tier,
                ``"capacity_reservation"`` when an instance enters or leaves an EC2
                capacity reservation, ``"schedule"`` when a scheduled AWS Glue run starts,
                ends or reaches its last, partly used hour.
            demand: The ``demand`` object for a demand re-pricing, or ``None`` for other
                causes.
            known_cost_now: The resource's already-computed hourly billed cost, when the
                caller has priced it; see :meth:`_billed_cost_delta`.
            origin_id: The resource whose change caused this one, when an anomaly behind
                that change also owns this record's cost. ``None`` for ``resource``.
        """
        self._ensure_file_for_date(timestamp)

        settled_before = self._settlement_costs.get(resource.id, 0.0)
        cost_delta = self._billed_cost_delta(resource, known_cost_now=known_cost_now)
        self._settlement_costs[resource.id] = self._settlement_cost(resource)
        old_state = self._last_recorded_state.get(resource.id, old_state)
        if cause in ("demand", "spot_price", "usage_tier", "capacity_reservation", "schedule"):
            new_state = old_state
        if cause not in ("demand", "spot_price", "usage_tier"):
            self._track_anomaly_state_change(
                resource,
                timestamp,
                cost_delta,
                settled_before,
                origin_id=origin_id,
                scheduled=cause == "schedule",
            )
        self._last_recorded_state[resource.id] = new_state

        record: dict[str, object] = {
            "timestamp": format_utc(timestamp),
            "event_type": "state_change",
            "resource_id": resource.aws_id,
            "resource_type": resource.resource_type,
            "previous_state": old_state.value,
            "new_state": new_state.value,
            "cost_delta": cost_delta,
            "cause": cause,
        }

        # Add instance_type for EC2 resources
        if isinstance(resource, EC2Resource):
            record["instance_type"] = resource.instance_type
            if resource.purchase_option == "spot":
                record["purchase_option"] = "spot"
                if resource.interrupted:
                    record["interrupted"] = True
            if resource.capacity_reservation_arn is not None:
                record["capacity_reservation_arn"] = resource.capacity_reservation_arn

        if isinstance(resource, CapacityReservationResource):
            record["instance_type"] = resource.instance_type
            record["instance_count"] = resource.instance_count
            record["used_count"] = resource.used_count

        # Add lb_type for ELB resources
        if isinstance(resource, ELBResource):
            record["lb_type"] = resource.lb_type
            record["scheme"] = resource.scheme

        # Add volume_type for EBS resources
        if isinstance(resource, EBSResource):
            record["volume_type"] = resource.volume_type
            record["size_gb"] = resource.size_gb

        if isinstance(resource, EBSSnapshotResource):
            record["source_volume_id"] = resource.source_volume_id
            record["source_volume_deleted"] = resource.source_volume_deleted
            record["storage_tier"] = resource.storage_tier.value
            record["standard_tier_gb"] = resource.standard_tier_gb
            record["archive_tier_gb"] = resource.archive_tier_gb
            # Billed once, in the hour that starts at or after this record.
            if resource.pending_retrieval_gb:
                record["retrieved_gb"] = resource.pending_retrieval_gb
            if resource.pending_early_delete_gb_hours:
                record["early_delete_gb_hours"] = resource.pending_early_delete_gb_hours

        # Add Lambda-specific fields
        if isinstance(resource, LambdaResource):
            record["function_name"] = resource.function_name
            record["runtime"] = resource.runtime
            record["memory_mb"] = resource.memory_mb
            record["invocations_per_hour"] = resource.invocations_per_hour
            record["avg_duration_ms"] = resource.avg_duration_ms

        # Add DynamoDB-specific fields
        if isinstance(resource, DynamoDBResource):
            record["table_name"] = resource.table_name
            record["billing_mode"] = resource.billing_mode.value
            record["table_class"] = resource.table_class.value
            record["read_capacity_units"] = resource.read_capacity_units
            record["write_capacity_units"] = resource.write_capacity_units

        # Add RDS-specific fields
        if isinstance(resource, RDSResource):
            record["db_instance_identifier"] = resource.db_instance_identifier
            record["db_instance_class"] = resource.db_instance_class
            record["engine"] = resource.engine
            record["multi_az"] = resource.multi_az

        if isinstance(resource, PublicIPv4AddressResource):
            record["address_status"] = resource.address_status

        if isinstance(resource, VPCEndpointResource):
            record["endpoint_service"] = resource.endpoint_service
            record["availability_zone_count"] = resource.availability_zone_count
            record["gb_per_hour"] = resource.gb_per_hour

        if isinstance(resource, TransitGatewayAttachmentResource):
            record["transit_gateway_id"] = resource.transit_gateway_id
            record["gb_per_hour"] = resource.gb_per_hour

        # Add Aurora-specific fields
        if isinstance(resource, AuroraClusterResource):
            record["db_cluster_identifier"] = resource.db_cluster_identifier
            record["engine"] = resource.engine
            record["storage_type"] = resource.storage_type
            record["storage_gb"] = resource.storage_gb
            record["monthly_io_requests"] = resource.monthly_io_requests
            record["backup_storage_gb"] = resource.backup_storage_gb
        if isinstance(resource, AuroraInstanceResource):
            record["db_cluster_identifier"] = resource.db_cluster_identifier
            record["db_instance_identifier"] = resource.db_instance_identifier
            record["db_instance_class"] = resource.db_instance_class
            record["engine"] = resource.engine
            record["instance_role"] = resource.instance_role
            record["storage_type"] = resource.storage_type
            if resource.average_acu is not None:
                record["average_acu"] = resource.average_acu

        # The bill names no resource for metrics and requests, so the record carries the
        # account and region their rows are found by.
        if isinstance(resource, CloudWatchMetricGroupResource):
            record["account_id"] = resource.account_id
            record["region"] = resource.region
            record["metric_namespace"] = resource.metric_namespace
            record["metric_count"] = resource.metric_count
            record["monthly_requests"] = resource.monthly_requests
            record["monthly_metrics_requested"] = resource.monthly_metrics_requested

        if isinstance(resource, CloudWatchAlarmResource):
            record["alarm_name"] = resource.alarm_name
            record["alarm_type"] = resource.alarm_type
            record["metric_count"] = resource.metric_count

        if isinstance(resource, CloudWatchDashboardResource):
            record["dashboard_name"] = resource.dashboard_name
            record["metric_count"] = resource.metric_count

        # A new caller changes no cost, so without this its record would explain nothing.
        if isinstance(resource, BedrockResource) and resource.iam_principal is not None:
            record["iam_principal"] = resource.iam_principal

        # Inter-region transfer: the free inbound side has no cost_delta to infer its
        # volume from, so the record states the GB. Unlike the CUR's product columns,
        # from/to here are always the direction the data moves.
        if isinstance(resource, DataTransferResource):
            transfer_type = resource.transfer_type
            if transfer_type is not None:
                record["transfer_type"] = transfer_type
                record["from_region_code"] = resource.from_region_code
                record["to_region_code"] = resource.to_region_code
                record["gb_per_hour"] = resource.gb_per_hour

        if demand is not None:
            record["demand"] = demand
        if cause == "usage_tier":
            record["usage_tiers"] = self._usage_tier_detail(resource)

        self._write_record(record)
        self.changes_this_hour += 1

    def on_hour_boundary(
        self,
        hour: int,
        timestamp: datetime,
    ) -> None:
        """Handle an hour boundary event.

        Records an hourly checkpoint with aggregate cost metrics.

        With no commitments the checkpoint is the plain on-demand total, as it
        has always been. With commitments it reports the commitment-aware
        accounting summary for the hour the checkpoint closes -- the same
        window CUR 2.0 bills from its interval ledger -- and first emits any
        commitment whose term ran out inside that hour.

        Args:
            hour: The hour of day (0-23) that just completed.
            timestamp: The simulation time at the hour boundary.
        """
        self._ensure_file_for_date(timestamp)
        marketplace_cost = self._record_marketplace_events(timestamp)
        self._advance_usage_tiers(timestamp)
        hour_start = self._ensure_utc(timestamp)
        hour_end = hour_start + timedelta(hours=1)
        demand_variation_cost = self._demand_variation_total()
        one_time_cost = self._record_one_time_charges(timestamp)

        if self.commitment_ledger.is_empty:
            self._accumulate_resources(hour_start, hour_end)
            plain_cost = self._calculate_total_expected_cost() + one_time_cost
            self._contract_tracker.record_plain_hour(hour_start, hour_end, plain_cost)
            total_expected_cost = plain_cost + marketplace_cost
            cost_delta_from_previous = total_expected_cost - self.previous_hour_cost
            active_resources = len(self.world_state.get_active_resources())

            record: dict[str, object] = {
                "timestamp": format_utc(timestamp),
                "event_type": "hourly_checkpoint",
                "hour": hour,
                "active_resources": active_resources,
                "total_expected_cost": total_expected_cost,
                "cost_delta_from_previous_hour": cost_delta_from_previous,
                "changes_this_hour": self.changes_this_hour,
            }
            if self._marketplace:
                record["marketplace_cost"] = marketplace_cost
            if one_time_cost:
                record["one_time_cost"] = one_time_cost
            record["demand_variation_cost"] = demand_variation_cost

            self._write_record(record)

            # Update tracking for next hour
            self.previous_hour_cost = total_expected_cost
            self.changes_this_hour = 0
            return

        # A commitment whose term ended inside the hour just closed expires
        # naturally. Report it once, before the checkpoint that already bills
        # the hour without it; scripted expiries are deduped by commitment id.
        for commitment in self.commitment_ledger.commitments:
            if commitment.commitment_id in self._emitted_expirations:
                continue
            end_time = self._ensure_utc(commitment.end_time)
            if hour_start - timedelta(hours=1) < end_time <= hour_start:
                self.on_commitment_event("commitment_expiration", commitment, timestamp)

        allocation = self._commitment_aware_allocation(hour_start, hour_end)
        summary = allocation.summary
        self._contract_tracker.record_allocation(allocation)
        self._accumulate_resources(hour_start, hour_end, allocation=allocation)
        # Marketplace charges never touch a commitment, so they add to every
        # total alike and leave the savings, utilization and coverage alone.
        total_expected_cost = float(summary.total_amortized_cost) + marketplace_cost
        cost_delta_from_previous = total_expected_cost - self.previous_hour_cost
        active_resources = len(self.world_state.get_active_resources())

        record = {
            "timestamp": format_utc(timestamp),
            "event_type": "hourly_checkpoint",
            "hour": hour,
            "active_resources": active_resources,
            "total_expected_cost": total_expected_cost,
            "cost_delta_from_previous_hour": cost_delta_from_previous,
            "changes_this_hour": self.changes_this_hour,
            "total_on_demand_cost": float(summary.total_on_demand_cost) + marketplace_cost,
            "total_amortized_cost": total_expected_cost,
            "total_billed_cost": float(summary.total_billed_cost) + marketplace_cost,
            "commitment_savings": float(summary.commitment_savings),
            "ri_utilization_pct": _optional_float(summary.ri_utilization_pct),
            "sp_utilization_pct": _optional_float(summary.sp_utilization_pct),
            "ri_coverage_pct": _optional_float(summary.ri_coverage_pct),
            "sp_coverage_pct": _optional_float(summary.sp_coverage_pct),
        }
        if self._marketplace:
            record["marketplace_cost"] = marketplace_cost
        if one_time_cost:
            record["one_time_cost"] = one_time_cost
        record["demand_variation_cost"] = demand_variation_cost

        self._write_record(record)

        # Update tracking for next hour
        self.previous_hour_cost = total_expected_cost
        self.changes_this_hour = 0

    def _one_time_intervals(self, hour: datetime) -> dict[str, BillingInterval]:
        """Return the charges billed once in the hour starting at ``hour``, by resource."""
        if self._interval_ledger is None:
            return {}
        return self._interval_ledger.one_time_intervals(hour)

    def _record_one_time_charges(self, timestamp: datetime) -> float:
        """Record what resources are billed for once in the coming hour; return its cost.

        Each is a ``one_time_charge`` event. It is not a change in the hourly run rate, so it
        has an ``amount`` and no ``cost_delta``. An anomaly whose event caused the charge has
        it added to its observed one-time cost.

        Args:
            timestamp: The start of the hour.

        Returns:
            The cost of the hour's one-time charges.
        """
        charges = self._one_time_intervals(self._ensure_utc(timestamp))
        total = Decimal(0)
        for resource_id, interval in sorted(charges.items()):
            items = get_interval_line_items(interval, self.pricing_loader)
            kinds = [charge.kind for charge in s3_storage.charges_from_key(interval.key)]
            for kind, item in zip(kinds, items, strict=True):
                self._write_record(
                    {
                        "timestamp": format_utc(timestamp),
                        "event_type": "one_time_charge",
                        "resource_id": interval.resource_id,
                        "resource_type": interval.resource_type,
                        "account_id": interval.account_id,
                        "charge_type": kind,
                        "usage_type": item.usage_type,
                        "operation": item.operation,
                        "quantity": float(item.quantity),
                        "unit": item.unit,
                        "rate": float(item.rate),
                        "amount": float(item.cost),
                        "cause": self.world_state.change_cause(resource_id),
                    }
                )
                self.changes_this_hour += 1
            cost = sum((item.cost for item in items), Decimal(0))
            total += cost
            origin = (self._resource_origin or {}).get(resource_id)
            if origin is not None and cost:
                observation = self._observation_for(origin)
                observation.one_time_cost += float(cost)
                observation.fired = True
                observation.resource_ids.add(resource_id)
                observation.resource_meta[resource_id] = (
                    interval.resource_type,
                    interval.account_id,
                )
                moment = self._ensure_utc(timestamp)
                if observation.first_change_at is None:
                    observation.first_change_at = moment
        return float(total)

    def _record_marketplace_events(self, timestamp: datetime) -> float:
        """Record the Marketplace events on this hour boundary; return the hour's run rate.

        A subscription that starts or is cancelled is a ``state_change`` whose
        ``cost_delta`` is its hourly fee (zero for a monthly subscription), so
        the answer key's per-event deltas keep integrating to the checkpoint
        totals. A monthly fee is a ``marketplace_charge`` event: a one-off
        charge, not a change in the hourly run rate.

        Args:
            timestamp: The hour boundary.

        Returns:
            The hourly Marketplace cost of the hour starting at ``timestamp``.
        """
        if not self._marketplace:
            return 0.0
        hour_start = self._ensure_utc(timestamp)
        for kind, subscription in self._marketplace_schedule.get(hour_start, ()):
            hourly_fee = (
                float(subscription.fee)
                if subscription.pricing is MarketplacePricing.HOURLY
                else 0.0
            )
            record: dict[str, object] = {
                "timestamp": format_utc(timestamp),
                "event_type": "marketplace_charge" if kind == "charge" else "state_change",
                "resource_id": subscription.agreement_id,
                "resource_type": "marketplace_subscription",
            }
            if kind == "charge":
                record["line_item_type"] = "Fee"
                record["amount"] = float(subscription.fee)
            else:
                started = kind == "start"
                record["previous_state"] = "pending" if started else "active"
                record["new_state"] = "active" if started else "cancelled"
                record["cost_delta"] = hourly_fee if started else -hourly_fee
            record.update(
                {
                    "cause": "marketplace_subscription",
                    "subscription_name": subscription.name,
                    "billing_entity": MARKETPLACE_BILLING_ENTITY,
                    "product_code": subscription.product_code,
                    "product_name": subscription.product_name,
                    "seller": subscription.seller,
                    "account_id": subscription.account_id,
                    "region": subscription.region,
                    "pricing": subscription.pricing.value,
                    "fee": float(subscription.fee),
                }
            )
            self._write_record(record)
            self.changes_this_hour += 1
        return sum(
            float(subscription.hourly_cost(hour_start)) for subscription in self._marketplace
        )

    def on_commitment_event(
        self,
        event_type: str,
        commitment: Commitment,
        timestamp: datetime,
    ) -> None:
        """Handle a commitment lifecycle event.

        Records purchases and expirations as their own JSONL events, so the
        answer key explains a step in the hourly cost series rather than only
        showing the resulting total. Expirations are deduplicated by
        commitment id: a scripted ``expire_commitment`` and the boundary scan
        that notices the same shortened ``end_time`` report one event, not two.
        An exchange is one event about the reservation it returned; the ones it
        gave up do not expire.

        Args:
            event_type: ``"commitment_purchase"``, ``"commitment_exchange"`` or
                ``"commitment_expiration"``.
            commitment: The commitment that changed.
            timestamp: The simulation time when the event occurred.
        """
        if event_type == "commitment_expiration":
            if commitment.commitment_id in self._emitted_expirations:
                return
            self._emitted_expirations.add(commitment.commitment_id)
        elif isinstance(commitment, ReservedInstanceCommitment) and commitment.exchange:
            self._emitted_expirations.update(commitment.exchange.source_commitment_ids)
        # The ledger changed, so what was looked up from it is out of date.
        self._ri_od_rates_resolved = False
        self._commitments_by_id_cache = None

        self._ensure_file_for_date(timestamp)

        record = self._commitment_event_record(event_type, commitment, timestamp)
        self._write_record(record)
        self.changes_this_hour += 1

    @staticmethod
    def _commitment_event_record(
        event_type: str, commitment: Commitment, timestamp: datetime
    ) -> dict[str, object]:
        """Build the JSONL record for one commitment lifecycle event.

        Args:
            event_type: ``"commitment_purchase"``, ``"commitment_exchange"`` or
                ``"commitment_expiration"``.
            commitment: The commitment that changed.
            timestamp: The simulation time when the event occurred.

        Returns:
            The record to write, with kind-specific fields for RIs and plans.
        """
        is_ri = isinstance(commitment, ReservedInstanceCommitment)
        record: dict[str, object] = {
            "timestamp": format_utc(timestamp),
            "event_type": event_type,
            "commitment_id": commitment.commitment_id,
            "commitment_arn": commitment.arn,
            "commitment_family": "reserved_instance" if is_ri else "savings_plan",
            "commitment_name": commitment.name,
            "owner_account_id": commitment.owner_account_id,
            "term": commitment.term.value,
            "payment_option": commitment.payment_option.value,
            "start_time": format_utc(commitment.start_time),
            "end_time": format_utc(commitment.end_time),
            "cause": "scripted_event",
        }

        if isinstance(commitment, ReservedInstanceCommitment):
            record["service"] = commitment.service
            record["region"] = commitment.region
            record["instance_type"] = commitment.instance_type
            record["count"] = commitment.count
            record["scope"] = commitment.scope.value
            record["offering_class"] = commitment.offering_class.value
            if event_type == "commitment_exchange" and commitment.exchange is not None:
                exchange = commitment.exchange
                record["source_commitment_ids"] = list(exchange.source_commitment_ids)
                record["source_value"] = float(exchange.source_value)
                record["target_value"] = float(exchange.target_value)
                record["true_up"] = float(exchange.true_up)
        else:
            record["offering_type"] = commitment.offering_type.value
            record["hourly_commitment"] = str(commitment.hourly_commitment)
            record["region"] = commitment.region
            record["instance_type_family"] = commitment.instance_type_family

        return record

    def on_tag_change(
        self,
        resource: Resource,
        old_tags: dict[str, str],
        new_tags: dict[str, str],
        timestamp: datetime,
    ) -> None:
        """Handle a resource tag change event.

        Records the tag change for cost attribution tracking purposes. The
        ``cause`` comes from the world state's per-resource record, matching
        :meth:`on_state_change`.

        Args:
            resource: The resource whose tags changed.
            old_tags: The previous tags of the resource.
            new_tags: The new tags of the resource.
            timestamp: The simulation time when the change occurred.
        """
        self._refresh_demand_variation(resource)
        self._ensure_file_for_date(timestamp)

        if self._resource_origin is not None:
            origin = self._resource_origin.get(resource.id)
            if origin is not None:
                observation = self._observation_for(origin)
                observation.resource_ids.add(resource.id)
                observation.resource_meta[resource.id] = (
                    resource.resource_type,
                    resource.account_id,
                )

        # Calculate tag changes
        added_tags: dict[str, str] = {}
        modified_tags: dict[str, str] = {}
        removed_tags: list[str] = []

        for key, value in new_tags.items():
            if key not in old_tags:
                added_tags[key] = value
            elif old_tags[key] != value:
                modified_tags[key] = value

        for key in old_tags:
            if key not in new_tags:
                removed_tags.append(key)

        record: dict[str, object] = {
            "timestamp": format_utc(timestamp),
            "event_type": "tag_change",
            "resource_id": resource.aws_id,
            "resource_type": resource.resource_type,
            "added_tags": added_tags,
            "modified_tags": modified_tags,
            "removed_tags": removed_tags,
            "cost_delta": 0.0,  # Tag changes don't affect cost directly
            "cause": self.world_state.change_cause(resource.id),
        }

        # Add instance_type for EC2 resources
        if isinstance(resource, EC2Resource):
            record["instance_type"] = resource.instance_type
            if resource.purchase_option == "spot":
                record["purchase_option"] = "spot"

        self._write_record(record)
        self.changes_this_hour += 1

    def set_anomaly_definitions(self, anomalies: Sequence[object]) -> None:
        """Set anomaly definitions for metadata output.

        Call this after loading a scenario that contains anomaly definitions.
        The metadata will be written to ground_truth/anomalies.json during
        finalize().

        Args:
            anomalies: List of AnomalyDefinition instances.
        """
        self._anomaly_definitions = anomalies

    def bind_anomaly_tracking(
        self,
        resource_origin: Mapping[str, int | None],
        event_stats: Mapping[int, Mapping[str, int]],
    ) -> None:
        """Bind the director's live anomaly attribution maps.

        The director calls this before running so state-change and tag-change
        callbacks can attribute costs to the anomaly event that caused them.

        Args:
            resource_origin: Live ``resource_id -> anomaly index`` map (or
                ``None`` for ordinary scripted events and stochastic resources).
            event_stats: Live per-anomaly event counters keyed by anomaly index.
        """
        self._resource_origin = resource_origin
        self._anomaly_event_stats = event_stats

    def bind_billing_ledger(
        self,
        interval_ledger: IntervalLedger,
        simulation_start: datetime,
    ) -> None:
        """Keep the director's ledger for ``extended_support`` and ``one_time_charge`` records.

        Args:
            interval_ledger: The ledger every bill renderer expands.
            simulation_start: The first instant of the simulation window.
        """
        self._interval_ledger = interval_ledger
        self._sim_start = self._ensure_utc(simulation_start)

    def _observation_for(self, anomaly_index: int) -> _AnomalyObservation:
        """Return the mutable observation state for one anomaly index."""
        observation = self._anomaly_states.get(anomaly_index)
        if observation is None:
            observation = _AnomalyObservation()
            self._anomaly_states[anomaly_index] = observation
        return observation

    def _track_anomaly_state_change(
        self,
        resource: Resource,
        timestamp: datetime,
        cost_delta: float,
        settled_before: float,
        origin_id: str | None = None,
        scheduled: bool = False,
    ) -> None:
        """Attribute a non-demand state change and refresh settlement tracking.

        A scheduled run (``scheduled``) costs money only while it lasts, so an anomaly on a
        job is measured by the first rise it causes. Counting each later start and end too
        would bring the total back to zero. Once a later event has taken the job over, its
        ordinary runs no longer reopen an anomaly that has ended.
        """
        if self._resource_origin is None:
            return
        origin = self._resource_origin.get(origin_id or resource.id)
        if scheduled and origin is not None:
            raised = self._observation_for(origin).raised
            counts = cost_delta > 0 and resource.id not in raised
        else:
            counts = True
        if origin is not None and counts:
            observation = self._observation_for(origin)
            observation.resource_ids.add(resource.id)
            observation.resource_meta[resource.id] = (
                resource.resource_type,
                resource.account_id,
            )
            observation.cost_delta_per_hour += cost_delta
            if cost_delta != 0:
                self._unbilled_anomaly_changes.add(resource.id)
                observation.fired = True
                moment = self._ensure_utc(timestamp)
                if observation.first_change_at is None or moment < observation.first_change_at:
                    observation.first_change_at = moment
                if cost_delta > 0 and resource.id not in observation.raised:
                    override = self._pending_anomaly_baseline.pop(resource.id, None)
                    if override is not None:
                        observation.raised[resource.id] = override
                    else:
                        observation.raised[resource.id] = settled_before
        for index, observation in self._anomaly_states.items():
            if scheduled and index != origin and observation.ended_at is not None:
                continue
            if resource.id in observation.raised:
                self._refresh_anomaly_ended(observation, timestamp)

    def _refresh_anomaly_ended(
        self,
        observation: _AnomalyObservation,
        timestamp: datetime,
    ) -> None:
        """Recompute whether all resources an anomaly raised are settled."""
        if not observation.fired or not observation.raised:
            observation.ended_at = None
            return
        resources = self.world_state.resources
        all_settled = True
        for resource_id, baseline_cost in observation.raised.items():
            resource = resources.get(resource_id)
            if resource is None or resource.state == ResourceState.TERMINATED:
                continue
            current_cost = self._settlement_costs.get(resource_id)
            if current_cost is None or abs(current_cost - baseline_cost) > 1e-9:
                all_settled = False
                break
        if all_settled:
            if observation.ended_at is None:
                observation.ended_at = self._ensure_utc(timestamp)
        else:
            observation.ended_at = None

    def _observed_entry(self, index: int, anomaly: object) -> dict[str, object]:
        """Build the ``observed`` object for one anomaly definition."""
        events = getattr(anomaly, "events", None) or []
        actions = [getattr(action, "action", None) for action in events]

        if self._anomaly_event_stats is not None:
            stats = self._anomaly_event_stats.get(index)
            events_scheduled = 0 if stats is None else int(stats.get("events_scheduled", 0))
            events_executed = 0 if stats is None else int(stats.get("events_executed", 0))
            zero_match_events = 0 if stats is None else int(stats.get("zero_match_events", 0))
            refused_actions = 0 if stats is None else int(stats.get("refused_actions", 0))
        else:
            events_scheduled = len(events)
            events_executed = 0
            zero_match_events = 0
            refused_actions = 0

        observation = self._anomaly_states.get(index)
        fired = observation is not None and observation.fired
        if fired:
            status = "fired"
        elif not events or all(action in _COMMITMENT_ACTIONS for action in actions):
            status = "unattributed"
        else:
            status = "not_fired"

        if fired and observation is not None:
            first_change_at: str | None = (
                None
                if observation.first_change_at is None
                else format_utc(observation.first_change_at)
            )
            ended_at: str | None = (
                None if observation.ended_at is None else format_utc(observation.ended_at)
            )
            cost_delta_per_hour: float | None = observation.cost_delta_per_hour
            resource_ids = sorted(observation.resource_ids)
            slices = [
                observation.resource_meta[resource_id]
                for resource_id in resource_ids
                if resource_id in observation.resource_meta
            ]
        else:
            first_change_at = None
            ended_at = None
            cost_delta_per_hour = None
            resource_ids = sorted(observation.resource_ids) if observation is not None else []
            slices = (
                [
                    observation.resource_meta[resource_id]
                    for resource_id in resource_ids
                    if resource_id in observation.resource_meta
                ]
                if observation is not None
                else []
            )

        one_time = (
            {"one_time_cost": observation.one_time_cost}
            if observation is not None and observation.one_time_cost
            else {}
        )
        return {
            "status": status,
            "events_scheduled": events_scheduled,
            "events_executed": events_executed,
            "zero_match_events": zero_match_events,
            "refused_actions": refused_actions,
            "first_change_at": first_change_at,
            "cost_delta_per_hour": cost_delta_per_hour,
            **one_time,
            "ended_at": ended_at,
            "resource_ids": sorted(
                {split_lifetime_id(resource_id)[0] for resource_id in resource_ids}
            ),
            "product_codes": sorted(
                {product_code_for_resource_type(resource_type) for resource_type, _ in slices}
            ),
            "services": sorted(
                {service_for_resource_type(resource_type) for resource_type, _ in slices}
            ),
            "account_ids": sorted({account_id for _, account_id in slices}),
        }

    def write_anomaly_metadata(self, anomalies: Sequence[object]) -> None:
        """Write anomaly definitions to ground_truth/anomalies.json.

        This metadata is used by the agent evaluation harness to
        score detection accuracy.

        Args:
            anomalies: List of AnomalyDefinition instances with name, day,
                hour, description, severity, and optional expected_detection.
        """
        anomalies_path = self.output_dir / "ground_truth" / "anomalies.json"
        anomalies_path.parent.mkdir(parents=True, exist_ok=True)

        metadata = []
        for index, anomaly in enumerate(anomalies):
            entry: dict[str, object] = {
                "name": getattr(anomaly, "name", ""),
                "day": getattr(anomaly, "day", 0),
                "hour": getattr(anomaly, "hour", 0),
                "sim_hour": (getattr(anomaly, "day", 0) * 24) + getattr(anomaly, "hour", 0),
                "description": getattr(anomaly, "description", ""),
                "severity": getattr(anomaly, "severity", ""),
            }
            expected = getattr(anomaly, "expected_detection", None)
            if expected is not None:
                entry["expected_detection"] = {
                    "cost_delta_per_hour": expected.cost_delta_per_hour,
                    "explanation": expected.explanation,
                    "affected_service": expected.affected_service,
                    "affected_team": expected.affected_team,
                }
            entry["observed"] = self._observed_entry(index, anomaly)
            metadata.append(entry)

        anomalies_path.write_text(json.dumps(metadata, indent=2))

    def write_tag_truth(self) -> None:
        """Write the tagging ground truth to ``ground_truth/tag_truth.json``.

        Records the scenario's policy echo and, per resource sorted by resource ID,
        the canonical tags, required-tag allocation truth, projected-tag changes and
        activation boundaries. Does nothing when no tagging policy was supplied.
        """
        if self._tagging_policy is None:
            return
        path = self.output_dir / "ground_truth" / "tag_truth.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        document = self._tagging_policy.tag_truth_document(self.world_state.get_all_resources())
        path.write_text(json.dumps(document, indent=2))

    def write_contract_truth(self) -> None:
        """Write the contract ground truth to ``ground_truth/contract_truth.json``.

        Records the resolved discount, commitments, credits, refunds, tax, support
        and Marketplace subscriptions, plus each billing period's CUR invoice
        totals and commitment utilisation and coverage. Does nothing when the run
        has no contract feature.
        """
        commitments = self.commitment_ledger.commitments
        if not has_contract_feature(
            discount=self._discount,
            adjustments=self._adjustments,
            support=self._support,
            marketplace=self._marketplace,
            commitments=commitments,
        ):
            return
        run_start = self._sim_start or self._contract_tracker.observed_start
        run_end = self._sim_end or self._contract_tracker.observed_end
        periods = billing_periods_for_run(self._contract_tracker, self._billing_periods)
        ri_od_rates = (
            resolve_ri_on_demand_rates(self.commitment_ledger, self.pricing_loader)
            if commitments
            else {}
        )
        document = build_contract_truth_document(
            output_dir=self.output_dir,
            discount=self._discount,
            commitments=commitments,
            commitment_pricing=self._commitment_pricing,
            ri_od_rates=ri_od_rates,
            adjustments=self._adjustments,
            support=self._support,
            marketplace=self._marketplace,
            periods=periods,
            run_start=run_start,
            run_end=run_end,
            tracker=self._contract_tracker,
        )
        path = self.output_dir / "ground_truth" / "contract_truth.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(document, indent=2))

    def _adjustment_record(self, record: AdjustmentRecord) -> dict[str, object]:
        """Build the JSONL record for one credit, refund or tax line item.

        Args:
            record: The computed adjustment record.

        Returns:
            The record to write. ``tax_type`` and ``resource_id`` are present
            but null on the records where they do not apply.
        """
        return {
            "timestamp": format_utc(record.usage_start),
            "event_type": "billing_adjustment",
            "category": record.category.value,
            "name": record.name,
            "period": record.period_start.date().isoformat(),
            "account_id": record.account_id,
            "product_code": record.product_code,
            "billing_entity": record.billing_entity,
            "amount": float(record.amount),
            "tax_type": record.tax_type,
            "resource_id": record.resource_id,
        }

    def _support_record(
        self, charge: SupportCharge, period: tuple[datetime, datetime]
    ) -> dict[str, object]:
        """Build the JSONL record for one billing period's AWS Support charge.

        It carries the whole reconciliation: the gross base, any credits applied,
        the fee base the tiers saw, the tier breakdown, the plan minimum and both
        the gross and net fee. Checkpoints exclude the support charge, so this
        record is the answer key for it.

        Args:
            charge: The period's computed charge.
            period: The period's ``(start, exclusive end)``.

        Returns:
            The record to write.
        """
        assert self._support is not None  # guarded by finalize
        assert self._sim_start is not None  # guarded by __init__
        discount = self._discount
        rate = (
            0.0
            if discount is None
            else discount.rate_for(self._support.discount_service_key, marketplace=False)
        )
        net_fee = (charge.fee * (Decimal(1) - Decimal(str(rate)))).quantize(
            SIX_PLACES, rounding=ROUND_HALF_UP
        )
        return {
            "timestamp": format_utc(max(period[0], self._sim_start)),
            "event_type": "support_charge",
            "resource_id": self._support.billing_account,
            "resource_type": "support",
            "cost_delta": float(net_fee),
            "cause": "support_plan",
            "plan": charge.plan.value,
            "billing_account": self._support.billing_account,
            "billing_period_start": format_utc(period[0]),
            "billing_period_end": format_utc(period[1]),
            "gross_base": float(charge.gross_base),
            "credits_applied": float(charge.credits_applied),
            "fee_base": float(charge.fee_base),
            "tiered_fee": float(charge.tiered_fee),
            "minimum_fee": float(charge.minimum_fee),
            "fee": float(charge.fee),
            "discount_rate": rate,
            "net_fee": float(net_fee),
            "tiers": [
                {
                    "lower": float(tier.lower),
                    "upper": None if tier.upper is None else float(tier.upper),
                    "rate": float(tier.rate),
                    "chargeable": float(tier.chargeable),
                    "amount": float(tier.amount),
                }
                for tier in charge.tiers
            ],
        }

    def _write_billing_records(self) -> None:
        """Write every billing record, period by period.

        This covers the scenario's credits, refunds and tax, whose amounts come
        from :func:`curgen.adjustments.compute_adjustments` over the same base
        costs CUR 2.0 and FOCUS use, and its AWS Support charge, whose fee comes
        from :func:`curgen.support.compute_period_support` over the period's
        gross charges. The three outputs reconcile by construction.

        Refunds naming a resource are validated here, once every hour has billed:
        a name that never billed fails the run before any record is written.
        Each period writes its adjustment records first, then its
        ``support_charge`` record, so the answer key's order is deterministic.
        """
        accumulator = self._base_costs
        assert self._sim_start is not None and self._sim_end is not None
        if accumulator is not None:
            validate_refund_resources(self._adjustments, accumulator.resources)
        commitments_by_id = self._commitments_by_id()
        for (period_start, commitment_id), (first_hour, recurring) in sorted(
            self._ri_recurring_fees.items()
        ):
            commitment = commitments_by_id.get(commitment_id)
            if commitment is None or recurring <= 0:
                continue
            assert isinstance(commitment, ReservedInstanceCommitment)
            # The monthly RIFee is billed net of the discount, like the
            # rendered CUR 2.0 ``RIFee`` and FOCUS ``Purchase`` rows. The
            # support base takes the gross fee, which is what the account spent.
            amount = self._discounted_amount(recurring, commitment.service)
            if accumulator is not None:
                accumulator.add(
                    period_start=period_start,
                    account_id=commitment.owner_account_id,
                    product_code=product_code_for_service(commitment.service),
                    billing_entity=AWS_BILLING_ENTITY,
                    usage_date=first_hour.date(),
                    amount=amount,
                    eligible=amount,
                )
            if self._support_costs is not None:
                self._support_costs.add(
                    period_start=period_start,
                    account_id=commitment.owner_account_id,
                    product_code=product_code_for_service(commitment.service),
                    billing_entity=AWS_BILLING_ENTITY,
                    usage_date=first_hour.date(),
                    amount=recurring,
                    eligible=0,
                )
        records: list[dict[str, object]] = []
        for period in self._billing_periods:
            # The same charge list FOCUS renders, so both tax the same base.
            for charge in marketplace_charges(
                self._marketplace,
                max(period[0], self._sim_start),
                min(period[1], self._sim_end),
            ):
                if accumulator is not None:
                    accumulator.add(
                        period_start=period[0],
                        account_id=charge.subscription.account_id,
                        product_code=charge.subscription.product_code,
                        billing_entity=MARKETPLACE_BILLING_ENTITY,
                        usage_date=charge.start.date(),
                        amount=self._discounted_amount(
                            charge.amount, MARKETPLACE_SERVICE, marketplace=True
                        ),
                    )
                if self._support_costs is not None:
                    self._support_costs.add(
                        period_start=period[0],
                        account_id=charge.subscription.account_id,
                        product_code=charge.subscription.product_code,
                        billing_entity=MARKETPLACE_BILLING_ENTITY,
                        usage_date=charge.start.date(),
                        amount=charge.amount,
                        eligible=0,
                    )
            period_records: list[AdjustmentRecord] = []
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
                records.extend(self._adjustment_record(record) for record in period_records)
            if self._support is not None and self._support_costs is not None:
                support_charge = compute_period_support(
                    self._support,
                    costs=self._support_costs.costs,
                    period_start=period[0],
                    credit_total=credit_total_for_period(period_records, self._support),
                )
                records.append(self._support_record(support_charge, period))
        if not records:
            return
        for record in records:
            self._ensure_file_for_date(datetime.fromisoformat(str(record["timestamp"])))
            self._write_record(record)

    def _extended_support_records(self) -> list[dict[str, object]]:
        """Build one record per resource and billing period billed for Extended Support.

        The surcharge lines come from :func:`~curgen.expansion.get_interval_line_items`
        and their hours from :func:`~curgen.hourly.anchored_intervals`, the two
        steps CUR 2.0 renders the same ledger with. Cost is at the public rate,
        before discounts, as CUR 2.0's ``line_item_unblended_cost`` on the usage
        row is. Commitments never cover these lines.

        Returns:
            The records, ordered by billing period then resource ID.
        """
        if self._interval_ledger is None or self._sim_start is None:
            return []
        lines: list[tuple[BillingInterval, LineItem]] = [
            (interval, item)
            for interval in self._interval_ledger.closed_intervals
            if _has_extended_support(interval)
            for item in get_interval_line_items(interval, self.pricing_loader)
            if is_extended_support_item(item)
        ]
        if not lines:
            return []
        spans = anchored_intervals(
            [
                _SurchargeSpan(
                    self._ensure_utc(interval.start_time),
                    self._ensure_utc(interval.end_time),
                    index,
                )
                for index, (interval, _) in enumerate(lines)
            ],
            _SURCHARGE_SPAN_DTYPE,
        ).sort("start_hour", "line")
        if spans.is_empty():
            return []
        periods = calendar_billing_periods(
            min(spans["start_hour"].to_list()), max(spans["end_time"].to_list())
        )
        records: list[dict[str, object]] = []
        for period_start, period_end in periods:
            # world id (one per lifetime) -> segment key -> [first line, billed hours]
            resources: dict[str, dict[tuple[str, str, bool], list[Any]]] = {}
            for span in spans.iter_rows(named=True):
                first = max(span["start_hour"], period_start)
                last = min(span["end_time"], period_end)
                if first >= last:
                    continue
                interval, item = lines[span["line"]]
                db_class = str(interval.key[5]) if interval.resource_type == "rds" else ""
                multi_az = interval.resource_type == "rds" and bool(interval.key[9])
                segments = resources.setdefault(interval.world_id, {})
                segment = segments.setdefault(
                    (item.usage_type, db_class, multi_az), [span["line"], 0]
                )
                # Hour starts h with first <= h < last, as in the hourly expansion.
                segment[1] += -((first - last) // _HOUR)
            records.extend(
                self._extended_support_record(
                    [(lines[line], hours) for line, hours in resources[resource_id].values()],
                    period_start,
                    period_end,
                )
                for resource_id in sorted(resources)
            )
        return records

    def _extended_support_record(
        self,
        segments: Sequence[tuple[tuple[BillingInterval, LineItem], int]],
        period_start: datetime,
        period_end: datetime,
    ) -> dict[str, object]:
        """Build one resource's ``extended_support`` record for one billing period.

        Args:
            segments: ``((interval, surcharge line), billed hours)`` per distinct
                usage type and instance shape, in the order first billed.
            period_start: Start of the billing period.
            period_end: Exclusive end of the billing period.

        Returns:
            The record to write.
        """
        assert self._sim_start is not None  # guarded by the caller
        interval = segments[0][0][0]
        is_rds = interval.resource_type == "rds"
        if is_rds:
            engine, engine_version = str(interval.key[4]), str(interval.key[10])
        else:
            cluster = self.world_state.resources[interval.world_id]
            assert isinstance(cluster, EKSClusterResource)
            engine, engine_version = "kubernetes", cluster.kubernetes_version
        breakdown: list[dict[str, object]] = []
        total_hours = 0
        total_cost = Decimal(0)
        for (span_interval, item), hours in segments:
            key = span_interval.key
            vcpus = self.pricing_loader.get_rds_vcpu_count(str(key[5])) if is_rds else None
            cost = item.cost * hours
            total_hours += hours
            total_cost += cost
            breakdown.append(
                {
                    "support_tier": str(key[12]) if is_rds else None,
                    "db_instance_class": str(key[5]) if is_rds else None,
                    "multi_az": bool(key[9]) if is_rds else None,
                    "vcpus": vcpus,
                    "usage_type": item.usage_type,
                    "hours": hours,
                    "vcpu_hours": int(item.quantity) * hours if is_rds else None,
                    "cost": float(cost),
                }
            )
        return {
            "timestamp": format_utc(max(period_start, self._sim_start)),
            "event_type": "extended_support",
            "resource_id": interval.resource_id,
            "resource_type": interval.resource_type,
            "billing_period_start": format_utc(period_start),
            "billing_period_end": format_utc(period_end),
            "account_id": interval.account_id,
            "region": interval.region,
            "engine": engine,
            "engine_version": engine_version,
            "hours": total_hours,
            "cost": float(total_cost),
            "breakdown": breakdown,
        }

    def finalize(self) -> None:
        """Finalize and flush all output data.

        Writes anomaly metadata if anomaly definitions were set, then any
        credit, refund, tax and AWS Support billing records, then any
        ``extended_support`` records, then closes the
        currently open output file. The hourly checkpoints keep their meaning
        throughout: their totals are the run's charges *before* adjustments and
        before the support plan fee, and the ``billing_adjustment`` and
        ``support_charge`` records carry those themselves.
        Thread-safe: writes are serialized by a lock.
        """
        if self._anomaly_definitions:
            self.write_anomaly_metadata(self._anomaly_definitions)

        if self._tagging_policy is not None:
            self.write_tag_truth()

        if not self._adjustments.is_empty or self._support is not None:
            self._write_billing_records()

        for record in self._extended_support_records():
            self._ensure_file_for_date(datetime.fromisoformat(str(record["timestamp"])))
            self._write_record(record)

        self.write_contract_truth()

        with self._file_lock:
            self._flush_records_locked()
            if self.current_file is not None:
                self.current_file.close()
                self.current_file = None
                self.current_file_date = None
                self._current_file_day = None
                self._last_file_timestamp = None
