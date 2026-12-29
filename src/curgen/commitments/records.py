"""Shared immutable input/output records for hourly commitment allocation.

Both the Reserved Instance allocator (``ri_allocator.py``) and the Savings Plan
allocator (``sp_allocator.py``) exchange these frozen dataclasses so the
unified hourly engine, CUR 2.0 renderer, FOCUS v1.4 renderer, and Ground Truth
observer consume one consistent, vendor-neutral + AWS-attributed representation.

All monetary values and quantities use :class:`decimal.Decimal` inside the
allocation boundary to guarantee exact conservation laws.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

#: CUR 2.0 ``pricing_term`` values. Savings Plan rows have no term of their own:
#: covered usage and its negation are ``OnDemand``, the plan's fees ``Reserved``.
PRICING_TERM_ON_DEMAND = "OnDemand"
PRICING_TERM_RESERVED = "Reserved"
PRICING_TERM_SPOT = "Spot"


@dataclass(frozen=True)
class HourlyUsageRow:
    """One uncovered resource-component usage row for a single UTC hour.

    Attributes:
        usage_start: Exclusive-end interval start (UTC, on the hour).
        usage_end: Exclusive interval end (UTC, ``usage_start + 1h``).
        resource_id: Resource identifier (e.g. ``i-0123...``).
        account_id: Owning member/linked AWS account ID.
        region: AWS region code (e.g. ``us-east-1``).
        availability_zone: Availability zone for zonal resources, else ``None``.
        service: Normalized CURGen service code (e.g. ``ec2``, ``ecs``, ``lambda``).
        product_code: AWS product code (e.g. ``AmazonEC2``, ``AmazonECS``).
        usage_type: CUR usage type (e.g. ``BoxUsage:m5.large``).
        operation: CUR operation (e.g. ``RunInstances``).
        quantity: Usage amount for this hour (strictly positive).
        od_rate: Per-unit rate the uncovered row bills at, and the rate the
            commitment allocators compare against. For on-demand usage this is
            the public on-demand rate; for Spot usage it is the Spot rate.
        pricing_unit: Pricing unit (e.g. ``Hrs``, ``vCPU-Hours``).
        instance_type: Instance/node/DB class when applicable, else ``""``.
        operating_system: EC2 operating system (default ``"Linux"``), else ``""``.
        tenancy: EC2 tenancy (default ``"Shared"``), else ``""``.
        engine: Database/cache engine when applicable, else ``""``.
        multi_az: Whether an RDS resource is Multi-AZ.
        is_spot: Whether the row represents Spot usage (ineligible for RI/SP).
        interval_idx: Source interval index in the finalize ledger (``-1`` if synthetic).
        usage_component: Optional pre-classified component (e.g. ``instance``,
            ``fargate_vcpu``, ``lambda_duration``).
        public_on_demand_rate: Public on-demand rate reported on the rendered
            row, when it differs from :attr:`od_rate` (EC2 Spot rows carry the
            on-demand rate here while billing at the Spot rate).
    """

    usage_start: datetime
    usage_end: datetime
    resource_id: str
    account_id: str
    region: str
    availability_zone: str | None
    service: str
    product_code: str
    usage_type: str
    operation: str
    quantity: Decimal
    od_rate: Decimal
    pricing_unit: str
    instance_type: str = ""
    operating_system: str = "Linux"
    tenancy: str = "Shared"
    engine: str = ""
    multi_az: bool = False
    is_spot: bool = False
    interval_idx: int = -1
    usage_component: str = ""
    public_on_demand_rate: Decimal | None = None

    @property
    def on_demand_rate(self) -> Decimal:
        """The public on-demand rate reported on the rendered row.

        Equal to :attr:`od_rate` for on-demand usage; for Spot usage
        ``od_rate`` is the Spot rate and this stays the on-demand rate.
        """
        return self.od_rate if self.public_on_demand_rate is None else self.public_on_demand_rate

    @property
    def od_cost(self) -> Decimal:
        """Billed cost of the uncovered row (``quantity * od_rate``)."""
        return self.quantity * self.od_rate


@dataclass(frozen=True)
class AllocatedUsageRow:
    """One post-allocation usage row (``Usage``, ``DiscountedUsage``,
    ``SavingsPlanCoveredUsage``, or ``SavingsPlanNegation``).
    """

    usage_start: datetime
    usage_end: datetime
    resource_id: str
    account_id: str
    region: str
    availability_zone: str | None
    service: str
    product_code: str
    usage_type: str
    operation: str
    pricing_unit: str
    instance_type: str
    interval_idx: int
    usage_component: str
    line_item_type: str
    pricing_term: str
    quantity: Decimal
    unblended_rate: Decimal
    unblended_cost: Decimal
    public_on_demand_rate: Decimal
    public_on_demand_cost: Decimal
    effective_cost: Decimal
    normalization_factor: Decimal | None = None
    normalized_usage_amount: Decimal | None = None
    commitment_id: str | None = None
    commitment_arn: str | None = None
    commitment_family: str | None = None
    commitment_name: str | None = None
    subscription_id: str | None = None
    offering_class: str | None = None
    offering_type: str | None = None
    lease_contract_length: str | None = None
    purchase_option: str | None = None
    commitment_start_time: datetime | None = None
    commitment_end_time: datetime | None = None
    commitment_region: str | None = None
    commitment_availability_zone: str | None = None
    commitment_instance_family: str | None = None
    ri_amortized_upfront_cost_for_usage: Decimal | None = None
    ri_recurring_fee_for_usage: Decimal | None = None
    sp_rate: Decimal | None = None
    sp_effective_cost: Decimal | None = None
    is_spot: bool = False


@dataclass(frozen=True)
class CommitmentFeeRow:
    """A non-resource commitment fee row (``Fee``, ``RIFee``,
    ``SavingsPlanUpfrontFee``, or ``SavingsPlanRecurringFee``).
    """

    usage_start: datetime
    usage_end: datetime
    account_id: str
    region: str
    availability_zone: str | None
    service: str
    product_code: str
    line_item_type: str
    pricing_term: str
    unblended_cost: Decimal
    commitment_id: str
    commitment_arn: str
    commitment_family: str
    lease_contract_length: str
    purchase_option: str
    commitment_start_time: datetime
    commitment_end_time: datetime
    commitment_name: str | None = None
    subscription_id: str | None = None
    offering_class: str | None = None
    offering_type: str | None = None
    commitment_region: str = ""
    commitment_instance_family: str = ""
    instance_type: str = ""
    ri_upfront_value: Decimal | None = None
    ri_amortized_upfront_fee_for_billing_period: Decimal | None = None
    ri_number_of_reservations: int | None = None
    ri_units_per_reservation: Decimal | None = None
    ri_normalized_units_per_reservation: Decimal | None = None
    ri_total_reserved_units: Decimal | None = None
    ri_total_reserved_normalized_units: Decimal | None = None
    ri_unused_quantity: Decimal | None = None
    ri_unused_normalized_unit_quantity: Decimal | None = None
    ri_unused_recurring_fee: Decimal | None = None
    ri_unused_amortized_upfront_fee_for_billing_period: Decimal | None = None
    sp_total_commitment_to_date: Decimal | None = None
    sp_used_commitment: Decimal | None = None
    sp_amortized_upfront_commitment_for_billing_period: Decimal | None = None
    sp_recurring_commitment_for_billing_period: Decimal | None = None
    tags: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class RIHourTally:
    """Per-RI utilization and fee breakdown for one UTC hour.

    Fed into the billing-period ``PeriodRIAccumulator`` (for monthly CUR 2.0
    ``RIFee`` rows), FOCUS hourly ``Unused`` rows, and Ground Truth checkpoints.

    ``capacity_units`` marks DynamoDB reserved capacity. Its "normalized" units
    are read or write capacity units, which cannot be added to instance units.
    """

    usage_start: datetime
    usage_end: datetime
    commitment_id: str
    commitment_arn: str
    owner_account_id: str
    reserved_units: Decimal
    reserved_normalized_units: Decimal
    used_normalized_units: Decimal
    unused_normalized_units: Decimal
    unused_units: Decimal
    total_recurring_fee: Decimal
    total_amortized_upfront_fee: Decimal
    used_recurring_fee: Decimal
    used_amortized_upfront_fee: Decimal
    unused_recurring_fee: Decimal
    unused_amortized_upfront_fee: Decimal
    total_upfront_per_unit: Decimal = Decimal("0")
    capacity_units: bool = False


def uncovered_to_allocated(row: HourlyUsageRow) -> AllocatedUsageRow:
    """Convert an uncovered :class:`HourlyUsageRow` into an On-Demand ``Usage`` row."""
    od_cost = row.od_cost
    return AllocatedUsageRow(
        usage_start=row.usage_start,
        usage_end=row.usage_end,
        resource_id=row.resource_id,
        account_id=row.account_id,
        region=row.region,
        availability_zone=row.availability_zone,
        service=row.service,
        product_code=row.product_code,
        usage_type=row.usage_type,
        operation=row.operation,
        pricing_unit=row.pricing_unit,
        instance_type=row.instance_type,
        interval_idx=row.interval_idx,
        usage_component=row.usage_component,
        line_item_type="Usage",
        pricing_term=PRICING_TERM_ON_DEMAND,
        quantity=row.quantity,
        unblended_rate=row.od_rate,
        unblended_cost=od_cost,
        public_on_demand_rate=row.on_demand_rate,
        public_on_demand_cost=row.quantity * row.on_demand_rate,
        effective_cost=od_cost,
        is_spot=row.is_spot,
    )
