"""Hourly Reserved Instance allocation and monthly ``RIFee`` accumulation.

This module is the Reserved Instance half of CURGen's commitment engine. It is
pure and deterministic: :func:`allocate_ris_for_hour` takes the usage rows that
survived expansion for one UTC hour plus the Reserved Instances active in that
hour, and returns

* the ``DiscountedUsage`` rows the RIs covered,
* the uncovered remainder, including fractional leftovers, for the Savings Plan
  allocator and on-demand pricing,
* the one-time ``Fee`` rows for upfront purchases made during that hour, and
* one utilization tally per active RI, for the monthly ``RIFee`` row, FOCUS
  unused-commitment rows and Ground Truth checkpoints.

:class:`PeriodRIAccumulator` then folds those hourly tallies into the single
monthly ``RIFee`` row AWS bills per reservation per calendar month.

Accounting follows AWS CUR 2.0 exactly:

* A covered row is ``DiscountedUsage`` with ``unblended_cost = 0`` -- the cash
  was paid through the fee rows, not through the usage row -- while
  ``effective_cost`` (CUR's ``reservation_effective_cost``) carries the
  amortized upfront plus recurring fee attributed to that slice of usage.
* Fees are attributed per *normalized* unit, so a size-flexible RI bought for
  one size can cover another size in the same family without drift. The final
  slice of a fully-consumed RI takes the exact remainder of the hourly totals,
  so ``used + unused == total`` holds with no rounding residue.
* Upfront cash appears exactly once, as a ``Fee`` row in the purchase hour, and
  is never repeated. The monthly ``RIFee`` carries the recurring cash plus the
  amortization and unused-quantity columns.

Milestone A covered EC2 only (including EKS node groups, which bill as
``AmazonEC2`` ``BoxUsage:<instance_type>``). :func:`ri_covers_row` is the single
place that knows which usage a service's reservation can cover, and it now
dispatches per service: EC2 (zonal and regional, with Linux/Shared size
flexibility), RDS (engine-scoped, size-flexible for MySQL/PostgreSQL/MariaDB,
exact class and deployment option for Oracle and SQL Server), ElastiCache
(size-flexible within a node family and engine), exact-node-type matching
for OpenSearch and Redshift, and provisioned capacity units for DynamoDB.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from decimal import Decimal

from curgen.commitments.models import (
    DYNAMODB_CAPACITY_UNITS,
    CommitmentFamily,
    PaymentOption,
    ReservedInstanceCommitment,
    RIScope,
)
from curgen.commitments.normalization import (
    is_size_flexible,
    normalization_factor,
    parse_instance_family_and_size,
    unit_normalization_factor,
)
from curgen.commitments.pricing import CommitmentPricingProvider, CommitmentRates
from curgen.commitments.records import (
    PRICING_TERM_RESERVED,
    AllocatedUsageRow,
    CommitmentFeeRow,
    HourlyUsageRow,
    RIHourTally,
)
from curgen.usage_types import RDS_INSTANCE_USAGE_PREFIXES, UNUSED_RESERVATION_USAGE

__all__ = [
    "PeriodRIAccumulator",
    "RIHourAllocationResult",
    "allocate_ris_for_hour",
    "product_code_for_service",
    "ri_covers_row",
]

_ZERO = Decimal("0")

#: AWS product code for every service that can carry a Reserved Instance.
_PRODUCT_CODES: dict[str, str] = {
    "ec2": "AmazonEC2",
    "rds": "AmazonRDS",
    "elasticache": "AmazonElastiCache",
    "opensearch": "AmazonES",
    "redshift": "AmazonRedshift",
    "dynamodb": "AmazonDynamoDB",
}

#: The CUR usage-type prefix every EC2 instance hour carries, EKS nodes included.
_EC2_BOX_USAGE_PREFIX = "BoxUsage:"

#: CUR usage-type prefixes that encode an RI service's instance/node hours.
#: Most services have one spelling; RDS has a single-AZ and a Multi-AZ prefix.
_RI_USAGE_PREFIXES: dict[str, tuple[str, ...]] = {
    "ec2": (_EC2_BOX_USAGE_PREFIX,),
    "rds": RDS_INSTANCE_USAGE_PREFIXES,
    "elasticache": ("NodeUsage:",),
    "opensearch": ("ESInstance:",),
    "redshift": ("Node:",),
}

#: Precedence buckets: zonal RIs are consumed before regional ones, and a
#: regional RI that cannot flex across sizes is consumed before one that can.
_PRECEDENCE_ZONAL = 0
_PRECEDENCE_REGIONAL_STRICT = 1
_PRECEDENCE_REGIONAL_FLEXIBLE = 2


@dataclass(frozen=True)
class RIHourAllocationResult:
    """Everything one hour of Reserved Instance allocation produced.

    Attributes:
        allocated_rows: The ``DiscountedUsage`` rows emitted for this hour.
        remaining_uncovered: Rows no RI covered, plus the fractional leftovers
            of partly covered rows, ready for the Savings Plan allocator.
        upfront_fee_rows: One ``Fee`` row per RI purchased during this hour.
        ri_tallies: One utilization tally per active RI, in
            ``(start_time, commitment_id)`` order.
    """

    allocated_rows: list[AllocatedUsageRow]
    remaining_uncovered: list[HourlyUsageRow]
    upfront_fee_rows: list[CommitmentFeeRow]
    ri_tallies: list[RIHourTally]


def _product_code(service: str) -> str:
    """Return the AWS product code for an RI-eligible service.

    Args:
        service: The CURGen service code carried by the commitment.

    Returns:
        The AWS product code, e.g. ``AmazonEC2``.

    Raises:
        KeyError: If the service has no product code. The commitment model
            already restricts ``service`` to the services mapped here, so a
            miss means the two lists drifted apart.
    """
    return _PRODUCT_CODES[service]


def product_code_for_service(service: str) -> str:
    """Return the AWS product code a commitment-eligible service bills under.

    Public alias of :func:`_product_code`, so a renderer that has to name the
    service behind a commitment (FOCUS does, for purchase and unused rows) uses
    the same product-code mapping the allocator matches usage against instead
    of a second table.

    Args:
        service: The CURGen service code carried by the commitment.

    Returns:
        The AWS product code, e.g. ``AmazonEC2``.

    Raises:
        KeyError: If the service has no product code.
    """
    return _product_code(service)


def _resolved_payer(account_id: str, payer_account_ids: Mapping[str, str]) -> str:
    """Resolve an account to its payer account, defaulting to itself.

    Args:
        account_id: The member or linked account.
        payer_account_ids: Map from account id to payer account id, as built by
            ``curgen.scenario.resolve_payer_account_ids``.

    Returns:
        The payer account id, or ``account_id`` when the account is its own
        payer (or is absent from the map, which makes it its own payer).
    """
    return payer_account_ids.get(account_id, account_id)


def _account_tier(
    ri: ReservedInstanceCommitment,
    account_id: str,
    payer_account_ids: Mapping[str, str],
) -> int:
    """Rank how eligible an account is for an RI's coverage.

    AWS applies a reservation to its owner's usage first, then to usage in
    other accounts of the same consolidated billing family when the
    reservation is shared.

    Args:
        ri: The Reserved Instance being allocated.
        account_id: The account that owns the usage row.
        payer_account_ids: Map from account id to payer account id.

    Returns:
        ``0`` for the owner account, ``1`` for a linked account sharing the
        same payer, and ``-1`` when the RI cannot cover that account at all.
    """
    if account_id == ri.owner_account_id:
        return 0
    if ri.sharing_enabled and _resolved_payer(account_id, payer_account_ids) == _resolved_payer(
        ri.owner_account_id, payer_account_ids
    ):
        return 1
    return -1


def ri_covers_row(
    ri: ReservedInstanceCommitment,
    row: HourlyUsageRow,
    payer_account_ids: Mapping[str, str],
) -> bool:
    """Report whether a Reserved Instance may cover one hourly usage row.

    Matching is the AWS rule, expressed once so every caller agrees. EC2 checks
    the region, operating system, tenancy and billing family, then either the
    same Availability Zone and exact instance type (zonal scope), any size in
    the same instance family (regional size flexibility), or the exact instance
    type (regional without size flexibility). The other RI services share the
    region, account-sharing and positive-quantity preconditions and then match
    on their own product code, usage type, engine, family and size rules.

    Args:
        ri: The Reserved Instance being allocated.
        row: The hourly usage row to test.
        payer_account_ids: Map from account id to payer account id, used for
            cross-account sharing.

    Returns:
        True when the RI is allowed to cover the row.
    """
    if ri.service == "ec2":
        return _ec2_ri_covers_row(ri, row, payer_account_ids)
    if ri.service not in _PRODUCT_CODES:
        return False
    if row.region != ri.region:
        return False
    if _account_tier(ri, row.account_id, payer_account_ids) < 0:
        return False
    if row.quantity <= _ZERO:
        return False
    if ri.service == "rds":
        return _rds_ri_covers_row(ri, row)
    if ri.service == "elasticache":
        return _elasticache_ri_covers_row(ri, row)
    if ri.service == "dynamodb":
        return _dynamodb_ri_covers_row(ri, row)
    return _exact_type_ri_covers_row(ri, row, _RI_USAGE_PREFIXES[ri.service])


def _ec2_ri_covers_row(
    ri: ReservedInstanceCommitment,
    row: HourlyUsageRow,
    payer_account_ids: Mapping[str, str],
) -> bool:
    """Apply the EC2 Reserved Instance matching rules to one usage row.

    Args:
        ri: The EC2 Reserved Instance being allocated.
        row: The hourly usage row to test.
        payer_account_ids: Map from account id to payer account id.

    Returns:
        True when the EC2 RI may cover the row.
    """
    if row.product_code != "AmazonEC2":
        return False
    # A regional RI also covers capacity reserved and not used. A zonal one does not: it
    # already reserves capacity of its own.
    if _EC2_BOX_USAGE_PREFIX not in row.usage_type and (
        UNUSED_RESERVATION_USAGE not in row.usage_type or ri.scope is RIScope.AVAILABILITY_ZONE
    ):
        return False
    if row.is_spot or row.quantity <= _ZERO:
        return False
    if row.region != ri.region:
        return False
    if row.operating_system != (ri.operating_system or "Linux"):
        return False
    if row.tenancy != (ri.tenancy or "Shared"):
        return False
    if _account_tier(ri, row.account_id, payer_account_ids) < 0:
        return False
    if ri.scope is RIScope.AVAILABILITY_ZONE:
        return (
            row.availability_zone == ri.availability_zone and row.instance_type == ri.instance_type
        )
    if is_size_flexible(ri):
        try:
            family, _ = parse_instance_family_and_size(row.instance_type)
        except ValueError:
            return False
        return family == ri.instance_family
    return row.instance_type == ri.instance_type


def _engines_match(ri: ReservedInstanceCommitment, row: HourlyUsageRow) -> bool:
    """Report whether the RI and the usage row name the same non-empty engine.

    Args:
        ri: The Reserved Instance being allocated.
        row: The hourly usage row to test.

    Returns:
        True when both engines are present and equal ignoring case.
    """
    commitment_engine = (ri.engine or "").lower()
    row_engine = (row.engine or "").lower()
    return bool(commitment_engine) and commitment_engine == row_engine


def _family_and_size_resolve(ri: ReservedInstanceCommitment, row: HourlyUsageRow) -> bool:
    """Report whether a row is in the RI's family with a published size factor.

    Size-flexible matching needs both halves: the instance must belong to the
    reserved family, and AWS must publish a NormalizationSizeFactor for its
    size. A specialized class such as ``db.r5.large.tpc1.mem2x`` has no
    published factor and is therefore not covered by a flexible RI.

    Args:
        ri: The Reserved Instance being allocated.
        row: The hourly usage row to test.

    Returns:
        True when the row's family matches and its normalization factor exists.
    """
    try:
        family, _ = parse_instance_family_and_size(row.instance_type)
        normalization_factor(row.instance_type)
    except ValueError:
        return False
    return family == ri.instance_family


def _rds_ri_covers_row(ri: ReservedInstanceCommitment, row: HourlyUsageRow) -> bool:
    """Apply the RDS Reserved Instance matching rules to one usage row.

    MySQL, PostgreSQL and MariaDB reservations are size-flexible within the DB
    instance family and are not tied to a deployment option; the 2x Multi-AZ
    normalized units are handled by the allocator. Oracle and SQL Server
    reservations are tied to the exact DB instance class and deployment option.

    Args:
        ri: The RDS Reserved Instance being allocated.
        row: The hourly usage row to test.

    Returns:
        True when the RDS RI may cover the row.
    """
    if row.product_code != "AmazonRDS":
        return False
    if not any(prefix in row.usage_type for prefix in RDS_INSTANCE_USAGE_PREFIXES):
        return False
    if row.is_spot:
        return False
    if not _engines_match(ri, row):
        return False
    if is_size_flexible(ri):
        return _family_and_size_resolve(ri, row)
    if row.instance_type != ri.instance_type:
        return False
    return (ri.deployment_option == "Multi-AZ") == row.multi_az


def _elasticache_ri_covers_row(ri: ReservedInstanceCommitment, row: HourlyUsageRow) -> bool:
    """Apply the ElastiCache Reserved Instance matching rules to one usage row.

    ElastiCache reservations are size-flexible within the cache node family for
    the same engine, because AWS publishes a normalization factor for every
    node type.

    Args:
        ri: The ElastiCache Reserved Instance being allocated.
        row: The hourly usage row to test.

    Returns:
        True when the ElastiCache RI may cover the row.
    """
    if row.product_code != "AmazonElastiCache":
        return False
    if "NodeUsage:" not in row.usage_type:
        return False
    if not _engines_match(ri, row):
        return False
    return _family_and_size_resolve(ri, row)


def _dynamodb_ri_covers_row(ri: ReservedInstanceCommitment, row: HourlyUsageRow) -> bool:
    """Apply the DynamoDB reserved capacity matching rules to one usage row.

    Reserved capacity covers provisioned read or write capacity units of
    Standard tables. On-demand requests bill in another unit, and a Standard-IA
    table reports its class as the row's engine; neither is covered.

    Args:
        ri: The DynamoDB reserved capacity being allocated.
        row: The hourly usage row to test.

    Returns:
        True when the reserved capacity may cover the row.
    """
    return (
        row.product_code == "AmazonDynamoDB"
        and row.pricing_unit == DYNAMODB_CAPACITY_UNITS[ri.instance_type]
        and not row.engine
    )


def _exact_type_ri_covers_row(
    ri: ReservedInstanceCommitment,
    row: HourlyUsageRow,
    usage_prefixes: tuple[str, ...],
) -> bool:
    """Apply exact-node-type matching for OpenSearch and Redshift.

    Both services sell reservations tied to one node type: AWS publishes no
    normalization factor for them, so an RI covers only the same instance type
    under the service's product code.

    Args:
        ri: The Reserved Instance being allocated.
        row: The hourly usage row to test.
        usage_prefixes: The CUR usage-type prefixes the service bills instance
            hours under, e.g. ``("Node:",)`` for Redshift.

    Returns:
        True when the RI may cover the row.
    """
    if row.product_code != _PRODUCT_CODES[ri.service]:
        return False
    if not any(prefix in row.usage_type for prefix in usage_prefixes):
        return False
    return row.instance_type == ri.instance_type


def _precedence_bucket(ri: ReservedInstanceCommitment) -> int:
    """Return the precedence bucket an RI is consumed in.

    Args:
        ri: The Reserved Instance to classify.

    Returns:
        ``0`` for zonal RIs, ``1`` for regional RIs without size flexibility
        (including OpenSearch and Redshift, which never flex), and ``2`` for
        regional size-flexible RIs (EC2 Linux/Shared and the flexible RDS and
        ElastiCache reservations).
    """
    if ri.service == "ec2" and ri.scope is RIScope.AVAILABILITY_ZONE:
        return _PRECEDENCE_ZONAL
    if is_size_flexible(ri):
        return _PRECEDENCE_REGIONAL_FLEXIBLE
    return _PRECEDENCE_REGIONAL_STRICT


def _ri_order_key(ri: ReservedInstanceCommitment) -> tuple[int, datetime, str]:
    """Return the deterministic allocation order key for an RI.

    Args:
        ri: The Reserved Instance to key.

    Returns:
        ``(precedence bucket, start_time, commitment_id)``.
    """
    return (_precedence_bucket(ri), ri.start_time, ri.commitment_id)


def _candidate_key(
    ri: ReservedInstanceCommitment,
    row: HourlyUsageRow,
    payer_account_ids: Mapping[str, str],
) -> tuple[int, bool, str, str, str, str, int]:
    """Return the deterministic candidate order key for one usage row.

    Within an account tier, running usage comes before unused reserved capacity.

    Args:
        ri: The Reserved Instance that would cover the row.
        row: The candidate usage row.
        payer_account_ids: Map from account id to payer account id.

    Returns:
        ``(account tier, unused capacity, account_id, resource_id, usage_type,
        operation, interval_idx)``.
    """
    return (
        _account_tier(ri, row.account_id, payer_account_ids),
        UNUSED_RESERVATION_USAGE in row.usage_type,
        row.account_id,
        row.resource_id,
        row.usage_type,
        row.operation,
        row.interval_idx,
    )


def _ri_on_demand_rate(
    ri: ReservedInstanceCommitment,
    candidates: Sequence[HourlyUsageRow],
    ri_od_rates: Mapping[str, Decimal] | None,
    ri_normalization: Decimal,
) -> Decimal:
    """Resolve the on-demand rate a Reserved Instance's discount applies to.

    The RI is priced in units of its own instance type, so a row matches the
    exact type only when its effective normalization also agrees -- a Single-AZ
    ``db.r5.large`` RI must not price a Multi-AZ row at the doubled rate, and
    vice versa. Otherwise the closest candidate's rate is rescaled by the ratio
    of normalization factors, which keeps a ``discount_rate`` override exact
    when, for example, an ``m5.large`` RI covers an ``m5.xlarge`` instance.

    Args:
        ri: The Reserved Instance being priced.
        candidates: Rows this RI is allowed to cover, already deterministically
            ordered.
        ri_od_rates: Optional per-commitment on-demand rate overrides.
        ri_normalization: The RI's effective unit normalization factor.

    Returns:
        The on-demand rate per RI unit, or ``Decimal("0")`` when there is no
        usage to price against.
    """
    if ri_od_rates is not None:
        override = ri_od_rates.get(ri.commitment_id)
        if override is not None:
            return override
    for row in candidates:
        if row.instance_type != ri.instance_type:
            continue
        if _unit_normalization(row) == ri_normalization:
            return row.od_rate
    if candidates:
        row = candidates[0]
        return row.od_rate * (ri_normalization / _unit_normalization(row))
    return _ZERO


def _unit_normalization(row: HourlyUsageRow) -> Decimal:
    """Return a usage row's effective normalized units per reservation unit.

    Args:
        row: The hourly usage row.

    Returns:
        The row's NormalizationSizeFactor, doubled for a Multi-AZ RDS row.
    """
    return unit_normalization_factor(row.service, row.instance_type, multi_az=row.multi_az)


def _resolve_ri_pricing(
    ri: ReservedInstanceCommitment,
    candidates: Sequence[HourlyUsageRow],
    ri_od_rates: Mapping[str, Decimal] | None,
    pricing_provider: CommitmentPricingProvider,
    ri_normalization: Decimal,
) -> tuple[CommitmentRates, Decimal]:
    """Resolve an RI's hourly rates and the normalization factor to allocate by.

    Args:
        ri: The Reserved Instance to price.
        candidates: Rows this RI is allowed to cover.
        ri_od_rates: Optional per-commitment on-demand rate overrides.
        pricing_provider: The commitment pricing provider.
        ri_normalization: The RI's effective unit normalization, including the
            RDS Multi-AZ multiplier.

    Returns:
        The RI's rates and the normalization factor to allocate by, preferring
        a published factor when the pricing artifact carries a positive one.
    """
    od_rate = _ri_on_demand_rate(ri, candidates, ri_od_rates, ri_normalization)
    rates = pricing_provider.get_ri_rates(ri, od_rate=od_rate)
    published = rates.normalization_factor
    if published is None or published <= _ZERO or published == ri_normalization:
        return rates, ri_normalization
    rescaled = _ri_on_demand_rate(ri, candidates, ri_od_rates, published)
    if rescaled != od_rate:
        rates = pricing_provider.get_ri_rates(ri, od_rate=rescaled)
    return rates, published


def _discounted_usage_row(
    ri: ReservedInstanceCommitment,
    row: HourlyUsageRow,
    *,
    quantity: Decimal,
    public_on_demand_cost: Decimal,
    effective_cost: Decimal,
    row_normalization: Decimal,
    normalized_usage: Decimal,
    recurring_fee: Decimal,
    amortized_upfront_fee: Decimal,
) -> AllocatedUsageRow:
    """Build the ``DiscountedUsage`` row for one covered slice of usage.

    Args:
        ri: The Reserved Instance that covered the slice.
        row: The usage row being covered.
        quantity: Covered quantity, in the row's own units.
        public_on_demand_cost: What the covered quantity would have cost at the
            public on-demand rate.
        effective_cost: Amortized upfront plus recurring fee for the slice.
        row_normalization: The usage row's normalization factor.
        normalized_usage: Covered normalized units.
        recurring_fee: Recurring fee attributed to the slice.
        amortized_upfront_fee: Amortized upfront fee attributed to the slice.

    Returns:
        The frozen ``DiscountedUsage`` row.
    """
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
        line_item_type="DiscountedUsage",
        pricing_term=PRICING_TERM_RESERVED,
        quantity=quantity,
        unblended_rate=_ZERO,
        unblended_cost=_ZERO,
        public_on_demand_rate=row.od_rate,
        public_on_demand_cost=public_on_demand_cost,
        effective_cost=effective_cost,
        normalization_factor=row_normalization,
        normalized_usage_amount=normalized_usage,
        commitment_id=ri.commitment_id,
        commitment_arn=ri.arn,
        commitment_family=CommitmentFamily.RESERVED_INSTANCE.value,
        commitment_name=ri.name,
        subscription_id=ri.subscription_id,
        offering_class=ri.offering_class.value,
        lease_contract_length=ri.term.value,
        purchase_option=ri.payment_option.value,
        commitment_start_time=ri.start_time,
        commitment_end_time=ri.end_time,
        commitment_region=ri.region,
        commitment_availability_zone=ri.availability_zone,
        commitment_instance_family=ri.instance_family,
        ri_amortized_upfront_cost_for_usage=amortized_upfront_fee,
        ri_recurring_fee_for_usage=recurring_fee,
    )


def _upfront_fee_row(
    ri: ReservedInstanceCommitment,
    *,
    hour_start: datetime,
    hour_end: datetime,
    upfront_value: Decimal,
    charge: Decimal,
) -> CommitmentFeeRow:
    """Build the one-time ``Fee`` row for an upfront RI purchase or exchange.

    Args:
        ri: The Reserved Instance that was purchased.
        hour_start: Start of the purchase hour.
        hour_end: End of the purchase hour.
        upfront_value: Total upfront fee for every reservation held.
        charge: The part of ``upfront_value`` due now: all of it for a purchase,
            the true-up for an exchange.

    Returns:
        The frozen ``Fee`` row.
    """
    return CommitmentFeeRow(
        usage_start=hour_start,
        usage_end=hour_end,
        account_id=ri.owner_account_id,
        region=ri.region,
        availability_zone=ri.availability_zone,
        service=ri.service,
        product_code=_product_code(ri.service),
        line_item_type="Fee",
        pricing_term=PRICING_TERM_RESERVED,
        unblended_cost=charge,
        commitment_id=ri.commitment_id,
        commitment_arn=ri.arn,
        commitment_family=CommitmentFamily.RESERVED_INSTANCE.value,
        lease_contract_length=ri.term.value,
        purchase_option=ri.payment_option.value,
        commitment_start_time=ri.start_time,
        commitment_end_time=ri.end_time,
        commitment_name=ri.name,
        subscription_id=ri.subscription_id,
        offering_class=ri.offering_class.value,
        commitment_region=ri.region,
        commitment_instance_family=ri.instance_family,
        instance_type=ri.instance_type,
        ri_upfront_value=upfront_value,
        ri_number_of_reservations=ri.count,
    )


def allocate_ris_for_hour(
    rows: Sequence[HourlyUsageRow],
    active_ris: Sequence[ReservedInstanceCommitment],
    *,
    hour_start: datetime,
    hour_end: datetime,
    payer_account_ids: Mapping[str, str],
    pricing_provider: CommitmentPricingProvider,
    ri_od_rates: Mapping[str, Decimal] | None = None,
) -> RIHourAllocationResult:
    """Apply every RI active in one UTC hour to that hour's usage rows.

    Reserved Instances are consumed in AWS's precedence order -- zonal, then
    regional without size flexibility, then regional size-flexible -- and
    within an RI the owner account's usage is covered before usage in linked
    accounts that share the same payer. Each RI's hourly fees are attributed
    per normalized unit, so any mix of sizes in a family splits exactly.

    Args:
        rows: Uncovered usage rows for the hour.
        active_ris: Reserved Instances active during the hour.
        hour_start: Start of the hour (UTC).
        hour_end: End of the hour (UTC), normally ``hour_start + 1h``.
        payer_account_ids: Map from account id to payer account id, used for
            cross-account sharing.
        pricing_provider: The commitment pricing provider.
        ri_od_rates: Optional per-commitment on-demand rates. When a commitment
            id is present its rate wins over any row-derived rate.

    Returns:
        The hour's covered rows, uncovered remainder, upfront ``Fee`` rows and
        per-RI tallies.
    """
    if not active_ris:
        return RIHourAllocationResult(
            allocated_rows=[],
            remaining_uncovered=list(rows),
            upfront_fee_rows=[],
            ri_tallies=[],
        )

    pool: list[HourlyUsageRow] = list(rows)
    allocated_rows: list[AllocatedUsageRow] = []
    upfront_fee_rows: list[CommitmentFeeRow] = []
    tallies: list[tuple[ReservedInstanceCommitment, RIHourTally]] = []

    for ri in sorted(active_ris, key=_ri_order_key):
        candidates = [
            (index, row)
            for index, row in enumerate(pool)
            if ri_covers_row(ri, row, payer_account_ids)
        ]
        candidates.sort(key=lambda candidate: _candidate_key(ri, candidate[1], payer_account_ids))

        rates, ri_normalization = _resolve_ri_pricing(
            ri,
            [row for _, row in candidates],
            ri_od_rates,
            pricing_provider,
            unit_normalization_factor(
                ri.service,
                ri.instance_type,
                multi_az=(ri.deployment_option == "Multi-AZ"),
            ),
        )
        reserved_units = Decimal(ri.count)
        reserved_normalized_units = reserved_units * ri_normalization
        total_recurring = reserved_units * rates.hourly_recurring_fee
        total_amortized_upfront = reserved_units * rates.hourly_upfront_amortization
        recurring_per_normalized_unit = total_recurring / reserved_normalized_units
        upfront_per_normalized_unit = total_amortized_upfront / reserved_normalized_units

        remaining_normalized = reserved_normalized_units
        used_normalized = _ZERO
        used_recurring = _ZERO
        used_amortized_upfront = _ZERO
        replacements: dict[int, HourlyUsageRow | None] = {}

        for index, row in candidates:
            if remaining_normalized <= _ZERO:
                break
            row_normalization = _unit_normalization(row)
            needed_normalized = row.quantity * row_normalization
            if remaining_normalized >= needed_normalized:
                covered_normalized = needed_normalized
                covered_quantity = row.quantity
                uncovered_quantity = _ZERO
            else:
                covered_normalized = remaining_normalized
                covered_quantity = covered_normalized / row_normalization
                uncovered_quantity = row.quantity - covered_quantity

            if covered_normalized == remaining_normalized:
                # Last slice of a fully consumed RI: take the exact remainder so
                # the hourly totals are conserved without division rounding.
                row_recurring = total_recurring - used_recurring
                row_amortized_upfront = total_amortized_upfront - used_amortized_upfront
            else:
                row_recurring = covered_normalized * recurring_per_normalized_unit
                row_amortized_upfront = covered_normalized * upfront_per_normalized_unit

            allocated_rows.append(
                _discounted_usage_row(
                    ri,
                    row,
                    quantity=covered_quantity,
                    public_on_demand_cost=covered_quantity * row.od_rate,
                    effective_cost=row_recurring + row_amortized_upfront,
                    row_normalization=row_normalization,
                    normalized_usage=covered_normalized,
                    recurring_fee=row_recurring,
                    amortized_upfront_fee=row_amortized_upfront,
                )
            )
            remaining_normalized -= covered_normalized
            used_normalized += covered_normalized
            used_recurring += row_recurring
            used_amortized_upfront += row_amortized_upfront
            replacements[index] = (
                replace(row, quantity=uncovered_quantity) if uncovered_quantity > _ZERO else None
            )

        if replacements:
            rebuilt: list[HourlyUsageRow] = []
            for index, row in enumerate(pool):
                if index not in replacements:
                    rebuilt.append(row)
                    continue
                remainder = replacements[index]
                if remainder is not None:
                    rebuilt.append(remainder)
            pool = rebuilt

        tallies.append(
            (
                ri,
                RIHourTally(
                    usage_start=hour_start,
                    usage_end=hour_end,
                    commitment_id=ri.commitment_id,
                    commitment_arn=ri.arn,
                    owner_account_id=ri.owner_account_id,
                    reserved_units=reserved_units,
                    reserved_normalized_units=reserved_normalized_units,
                    used_normalized_units=used_normalized,
                    unused_normalized_units=reserved_normalized_units - used_normalized,
                    unused_units=(reserved_normalized_units - used_normalized) / ri_normalization,
                    total_recurring_fee=total_recurring,
                    total_amortized_upfront_fee=total_amortized_upfront,
                    used_recurring_fee=used_recurring,
                    used_amortized_upfront_fee=used_amortized_upfront,
                    unused_recurring_fee=total_recurring - used_recurring,
                    unused_amortized_upfront_fee=total_amortized_upfront - used_amortized_upfront,
                    total_upfront_per_unit=rates.total_upfront,
                    capacity_units=ri.service == "dynamodb",
                ),
            )
        )

        upfront_value = reserved_units * rates.total_upfront
        charge = upfront_value if ri.exchange is None else ri.exchange.true_up
        if (
            not ri.is_baseline
            and ri.payment_option is not PaymentOption.NO_UPFRONT
            and hour_start <= ri.start_time < hour_end
            and (ri.exchange is None or charge > _ZERO)
        ):
            upfront_fee_rows.append(
                _upfront_fee_row(
                    ri,
                    hour_start=hour_start,
                    hour_end=hour_end,
                    upfront_value=upfront_value,
                    charge=charge,
                )
            )

    tallies.sort(key=lambda item: (item[0].start_time, item[0].commitment_id))
    upfront_fee_rows.sort(key=lambda fee: (fee.commitment_start_time, fee.commitment_id))
    return RIHourAllocationResult(
        allocated_rows=allocated_rows,
        remaining_uncovered=pool,
        upfront_fee_rows=upfront_fee_rows,
        ri_tallies=[tally for _, tally in tallies],
    )


@dataclass
class _PeriodEntry:
    """One RI's tallies accumulated so far in a billing period."""

    ri: ReservedInstanceCommitment
    total_upfront_per_unit: Decimal
    tallies: dict[datetime, RIHourTally] = field(default_factory=dict)


class PeriodRIAccumulator:
    """Fold hourly RI tallies into one monthly ``RIFee`` row per RI.

    AWS bills an active reservation once per calendar month: a ``RIFee`` row
    carrying the month's recurring cash, the amortized upfront fee for the
    period, and the unused quantities and fees that no usage consumed. Hourly
    ``DiscountedUsage`` rows carry only the used side, so this accumulator is
    what makes the conservation identity

    ``sum(DiscountedUsage.effective_cost) + unused_recurring + unused_upfront
    == RIFee.unblended_cost + RIFee.ri_amortized_upfront_fee_for_billing_period``

    hold exactly for any billing period.
    """

    def __init__(self, *, period_start: datetime, period_end: datetime) -> None:
        """Create an accumulator for one billing period.

        Args:
            period_start: First instant of the period, inclusive (UTC).
            period_end: End of the period, exclusive (UTC).

        Raises:
            ValueError: If ``period_end`` is not after ``period_start``.
        """
        if period_end <= period_start:
            raise ValueError("period_end must be after period_start")
        self._period_start = period_start
        self._period_end = period_end
        self._entries: dict[str, _PeriodEntry] = {}

    @property
    def period_start(self) -> datetime:
        """First instant of the accumulated billing period."""
        return self._period_start

    @property
    def period_end(self) -> datetime:
        """End of the accumulated billing period, exclusive."""
        return self._period_end

    def record(
        self,
        ri: ReservedInstanceCommitment,
        tally: RIHourTally,
        *,
        total_upfront_per_unit: Decimal,
    ) -> None:
        """Record one hour of an RI's utilization.

        Tallies whose hour lies outside the billing period are ignored, so a
        caller streaming a wider window cannot inflate the month. Recording the
        same hour twice keeps the first tally, so retrying a window cannot
        double the monthly fee.

        Args:
            ri: The Reserved Instance the tally belongs to.
            tally: The hour's utilization and fee breakdown.
            total_upfront_per_unit: The whole-term upfront fee for one
                reservation, for the ``RIFee`` ``ri_upfront_value`` column.

        Raises:
            ValueError: If the tally belongs to a different commitment.
        """
        if tally.commitment_id != ri.commitment_id:
            raise ValueError(
                f"tally for {tally.commitment_id!r} cannot be recorded against {ri.commitment_id!r}"
            )
        if tally.usage_start >= self._period_end or tally.usage_end <= self._period_start:
            return
        entry = self._entries.get(ri.commitment_id)
        if entry is None:
            entry = _PeriodEntry(ri=ri, total_upfront_per_unit=total_upfront_per_unit)
            self._entries[ri.commitment_id] = entry
        entry.tallies.setdefault(tally.usage_start, tally)

    def finalize(self) -> list[CommitmentFeeRow]:
        """Emit one ``RIFee`` row per RI that was active in the period.

        Returns:
            The ``RIFee`` rows, sorted by ``(start_time, commitment_id)``.
            Calling this twice returns the same rows; the accumulator is not
            consumed.
        """
        fee_rows: list[CommitmentFeeRow] = []
        entries = sorted(
            self._entries.values(), key=lambda entry: (entry.ri.start_time, entry.ri.commitment_id)
        )
        for entry in entries:
            if not entry.tallies:
                continue
            ri = entry.ri
            tallies = [entry.tallies[hour] for hour in sorted(entry.tallies)]
            hours_active = Decimal(len(tallies))
            first = tallies[0]
            ri_normalization = (
                first.reserved_normalized_units / first.reserved_units
                if first.reserved_units != _ZERO
                else normalization_factor(ri.instance_type)
            )
            usage_start = max(min(tally.usage_start for tally in tallies), self._period_start)
            usage_end = min(max(tally.usage_end for tally in tallies), self._period_end)
            fee_rows.append(
                CommitmentFeeRow(
                    usage_start=usage_start,
                    usage_end=usage_end,
                    account_id=ri.owner_account_id,
                    region=ri.region,
                    availability_zone=ri.availability_zone,
                    service=ri.service,
                    product_code=_product_code(ri.service),
                    line_item_type="RIFee",
                    pricing_term=PRICING_TERM_RESERVED,
                    unblended_cost=sum(
                        (tally.total_recurring_fee for tally in tallies), start=_ZERO
                    ),
                    commitment_id=ri.commitment_id,
                    commitment_arn=ri.arn,
                    commitment_family=CommitmentFamily.RESERVED_INSTANCE.value,
                    lease_contract_length=ri.term.value,
                    purchase_option=ri.payment_option.value,
                    commitment_start_time=ri.start_time,
                    commitment_end_time=ri.end_time,
                    commitment_name=ri.name,
                    subscription_id=ri.subscription_id,
                    offering_class=ri.offering_class.value,
                    commitment_region=ri.region,
                    commitment_instance_family=ri.instance_family,
                    instance_type=ri.instance_type,
                    ri_upfront_value=Decimal(ri.count) * entry.total_upfront_per_unit,
                    ri_amortized_upfront_fee_for_billing_period=sum(
                        (tally.total_amortized_upfront_fee for tally in tallies), start=_ZERO
                    ),
                    ri_number_of_reservations=ri.count,
                    ri_units_per_reservation=hours_active,
                    ri_normalized_units_per_reservation=hours_active * ri_normalization,
                    ri_total_reserved_units=sum(
                        (tally.reserved_units for tally in tallies), start=_ZERO
                    ),
                    ri_total_reserved_normalized_units=sum(
                        (tally.reserved_normalized_units for tally in tallies), start=_ZERO
                    ),
                    ri_unused_quantity=sum((tally.unused_units for tally in tallies), start=_ZERO),
                    ri_unused_normalized_unit_quantity=sum(
                        (tally.unused_normalized_units for tally in tallies), start=_ZERO
                    ),
                    ri_unused_recurring_fee=sum(
                        (tally.unused_recurring_fee for tally in tallies), start=_ZERO
                    ),
                    ri_unused_amortized_upfront_fee_for_billing_period=sum(
                        (tally.unused_amortized_upfront_fee for tally in tallies), start=_ZERO
                    ),
                )
            )
        return fee_rows
