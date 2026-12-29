"""Hourly Savings Plans allocation for CURGen.

A Savings Plan is applied to the expanded hourly usage rows of one UTC hour,
*after* Reserved Instances have taken their share. This module is a pure
function of its inputs: it never mutates the rows it is given, never consults a
clock, and never touches the filesystem directly (published rates come from an
injected :class:`~curgen.commitments.pricing.CommitmentPricingProvider`).

AWS's own accounting rules, reproduced here:

* **Precedence.** ``EC2InstanceSavingsPlans`` are applied before
  ``ComputeSavingsPlans``. Within an offering type, plans are applied in
  ``(start_time, commitment_id)`` order.
* **Scope.** An EC2 Instance plan covers EC2-hour usage (``AmazonEC2``
  ``BoxUsage:*``, which includes EKS node groups) in its own region and
  instance family. A Compute plan covers EC2-hours, ECS Fargate and AWS Lambda
  in any region and any family. Capacity an On-Demand Capacity Reservation
  holds unused is EC2-hour usage too (``AmazonEC2`` ``UnusedBox:*``).
* **Account sharing.** The owning account is served first (tier 0); linked
  accounts sharing the same payer account are served next (tier 1) when the
  plan's ``sharing_enabled`` flag is set.
* **Candidate order.** Running usage before unused reserved capacity, then
  descending savings percentage, tie-broken deterministically by
  ``(account_id, resource_id, usage_type, operation, interval_idx)``.
* **Line items.** Each covered slice emits a ``SavingsPlanCoveredUsage`` row
  carrying the *public on-demand* cost and a paired ``SavingsPlanNegation`` row
  cancelling it, exactly as AWS CUR 2.0 does. One ``SavingsPlanRecurringFee``
  is emitted per active plan per hour, plus a one-time
  ``SavingsPlanUpfrontFee`` on the purchase hour for non-baseline,
  non-No-Upfront plans.

Conservation laws (asserted by the property tests): covered quantity plus
remaining quantity equals the input quantity for every row; covered and
negation unblended costs cancel exactly; and the sum of covered effective costs
equals the ``sp_used_commitment`` of the recurring fee rows. Money is
accumulated in a wide :class:`decimal.Context` so those dollar identities hold
bit-exactly, not merely approximately.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Context, Decimal

from curgen.commitments.models import (
    PaymentOption,
    SavingsPlanCommitment,
    SavingsPlanOfferingType,
)
from curgen.commitments.normalization import parse_instance_family_and_size
from curgen.commitments.pricing import (
    CommitmentPricingProvider,
    CommitmentRates,
    get_sp_commitment_split,
)
from curgen.commitments.records import (
    PRICING_TERM_ON_DEMAND,
    PRICING_TERM_RESERVED,
    AllocatedUsageRow,
    CommitmentFeeRow,
    HourlyUsageRow,
)
from curgen.usage_types import UNUSED_RESERVATION_USAGE

_ZERO = Decimal("0")

#: ``service`` a Savings Plan's fee line item carries. A plan's fee is not an
#: AWS service charge -- it is the plan itself -- so the renderers must not look
#: up the covered usage's service rate for it: a per-service EDP override on
#: ``ec2`` would then discount a plan's fees at one rate and the covered usage's
#: amortized effective cost at another. The fee rows and the covered rows'
#: amortized columns both key off this service.
SAVINGS_PLAN_FEE_SERVICE = "savingsplans"

#: Wide context for money accumulators: summing per-row amounts never rounds.
_ACCUMULATOR = Context(prec=60)

#: Services a Compute Savings Plan can cover.
_COMPUTE_PRICING_SERVICES: frozenset[str] = frozenset({"ec2", "ecs", "lambda"})

#: Instance families are compared on this billing product code only.
_EC2_PRODUCT_CODE = "AmazonEC2"

#: EC2 on-demand hours (including EKS node groups) bill under this usage type.
_EC2_BOX_USAGE_MARKER = "BoxUsage:"

_ECS_PRODUCT_CODE = "AmazonECS"
_FARGATE_VCPU_MARKER = "Fargate-vCPU-Hours"
_FARGATE_MEMORY_MARKER = "Fargate-GB-Hours"

_LAMBDA_PRODUCT_CODE = "AWSLambda"
_LAMBDA_DURATION_MARKER = "Lambda-GB-Second"
_LAMBDA_REQUEST_MARKER = "Request"

_ARM_MARKER = "ARM"


@dataclass(frozen=True)
class SPHourAllocationResult:
    """Everything one UTC hour of Savings Plan allocation produced.

    Attributes:
        allocated_rows: ``SavingsPlanCoveredUsage`` rows and their paired
            ``SavingsPlanNegation`` rows, in allocation order.
        remaining_uncovered: Usage rows (and fractional remainders) left for
            on-demand ``Usage``, in input order.
        recurring_fee_rows: One ``SavingsPlanRecurringFee`` row per active plan.
        upfront_fee_rows: One ``SavingsPlanUpfrontFee`` row per plan purchased
            in this hour.
        total_commitment: Sum of ``hourly_commitment`` across active plans.
        total_used_commitment: Sum of the commitment each plan actually spent.
        total_unused_commitment: ``total_commitment - total_used_commitment``.
    """

    allocated_rows: list[AllocatedUsageRow]
    remaining_uncovered: list[HourlyUsageRow]
    recurring_fee_rows: list[CommitmentFeeRow]
    upfront_fee_rows: list[CommitmentFeeRow]
    total_commitment: Decimal
    total_used_commitment: Decimal
    total_unused_commitment: Decimal


@dataclass(frozen=True)
class _Candidate:
    """One remaining usage row that a specific plan may cover."""

    index: int
    row: HourlyUsageRow
    usage_component: str
    rates: CommitmentRates
    account_tier: int


def classify_sp_usage_component(row: HourlyUsageRow) -> tuple[str, str] | None:
    """Classify a usage row into the Savings Plan pricing key it bills under.

    Spot usage, non-positive quantities and non-positive on-demand rates are
    never eligible. EBS, NAT Gateway, RDS, S3, the EKS control plane and every
    other service fall outside both Compute and EC2 Instance Savings Plans, so
    they return ``None``.

    Args:
        row: The uncovered hourly usage row to classify.

    Returns:
        A ``(pricing_service, usage_component)`` pair for a covered component,
        or ``None`` when the row is ineligible.
    """
    if row.is_spot:
        return None
    if row.quantity <= _ZERO or row.od_rate <= _ZERO:
        return None

    if row.product_code == _EC2_PRODUCT_CODE and (
        _EC2_BOX_USAGE_MARKER in row.usage_type or UNUSED_RESERVATION_USAGE in row.usage_type
    ):
        # EKS node groups bill as AmazonEC2 BoxUsage:<type>, so they land here
        # and qualify for both EC2 Instance and Compute Savings Plans. So does
        # capacity a reservation holds and nothing uses.
        return ("ec2", "instance")

    if row.product_code == _ECS_PRODUCT_CODE:
        if _FARGATE_VCPU_MARKER in row.usage_type:
            component = "fargate_vcpu_arm" if _ARM_MARKER in row.usage_type else "fargate_vcpu"
            return ("ecs", component)
        if _FARGATE_MEMORY_MARKER in row.usage_type:
            component = "fargate_memory_arm" if _ARM_MARKER in row.usage_type else "fargate_memory"
            return ("ecs", component)
        return None

    if row.product_code == _LAMBDA_PRODUCT_CODE:
        if _LAMBDA_DURATION_MARKER in row.usage_type:
            component = (
                "lambda_duration_arm" if _ARM_MARKER in row.usage_type else "lambda_duration"
            )
            return ("lambda", component)
        if _LAMBDA_REQUEST_MARKER in row.usage_type:
            component = "lambda_request_arm" if _ARM_MARKER in row.usage_type else "lambda_request"
            return ("lambda", component)
        return None

    return None


def _account_tier(
    sp: SavingsPlanCommitment,
    row: HourlyUsageRow,
    payer_account_ids: Mapping[str, str],
) -> int | None:
    """Return the sharing tier of ``row`` for ``sp``, or ``None`` if ineligible.

    Args:
        sp: The Savings Plan being applied.
        row: The usage row under consideration.
        payer_account_ids: Member account id to payer account id mapping.

    Returns:
        ``0`` for the owning account, ``1`` for a linked account under the same
        payer when sharing is enabled, ``None`` otherwise.
    """
    if row.account_id == sp.owner_account_id:
        return 0
    if not sp.sharing_enabled:
        return None
    row_payer = payer_account_ids.get(row.account_id, row.account_id)
    owner_payer = payer_account_ids.get(sp.owner_account_id, sp.owner_account_id)
    if row_payer == owner_payer:
        return 1
    return None


def sp_covers_row(
    sp: SavingsPlanCommitment,
    row: HourlyUsageRow,
    pricing_service: str,
    *,
    payer_account_ids: Mapping[str, str],
) -> bool:
    """Report whether a Savings Plan may cover a usage row.

    Args:
        sp: The Savings Plan being applied.
        row: The usage row under consideration.
        pricing_service: The service code returned by
            :func:`classify_sp_usage_component`.
        payer_account_ids: Member account id to payer account id mapping.

    Returns:
        True when the plan's account and offering scope cover the row.
    """
    if _account_tier(sp, row, payer_account_ids) is None:
        return False

    if sp.offering_type is SavingsPlanOfferingType.EC2_INSTANCE:
        if pricing_service != "ec2":
            return False
        if row.region != sp.region:
            return False
        if not row.instance_type:
            return False
        try:
            family, _ = parse_instance_family_and_size(row.instance_type)
        except ValueError:
            return False
        return family == sp.instance_type_family

    return pricing_service in _COMPUTE_PRICING_SERVICES


def _ordered_plans(sps: Sequence[SavingsPlanCommitment]) -> list[SavingsPlanCommitment]:
    """Order plans the way AWS applies them: EC2 Instance first, then Compute.

    Args:
        sps: The active Savings Plans, in any order.

    Returns:
        The plans sorted by offering type, then ``(start_time, commitment_id)``.
    """

    def by_start(sp: SavingsPlanCommitment) -> tuple[datetime, str]:
        return (sp.start_time, sp.commitment_id)

    instance = sorted(
        (sp for sp in sps if sp.offering_type is SavingsPlanOfferingType.EC2_INSTANCE),
        key=by_start,
    )
    compute = sorted(
        (sp for sp in sps if sp.offering_type is SavingsPlanOfferingType.COMPUTE),
        key=by_start,
    )
    return [*instance, *compute]


def _eligible_candidates(
    sp: SavingsPlanCommitment,
    remaining: Sequence[HourlyUsageRow],
    payer_account_ids: Mapping[str, str],
    pricing_provider: CommitmentPricingProvider,
) -> list[_Candidate]:
    """Price every remaining row the plan could cover, in AWS candidate order.

    Args:
        sp: The Savings Plan being applied.
        remaining: Uncovered usage rows left by earlier plans.
        payer_account_ids: Member account id to payer account id mapping.
        pricing_provider: Source of per-unit plan rates.

    Returns:
        Candidates that offer a positive discount, sorted by account tier, then
        running usage before unused reserved capacity, then descending savings
        percentage, then deterministic identity fields.
    """
    candidates: list[_Candidate] = []
    for index, row in enumerate(remaining):
        classified = classify_sp_usage_component(row)
        if classified is None:
            continue
        pricing_service, usage_component = classified
        if not sp_covers_row(sp, row, pricing_service, payer_account_ids=payer_account_ids):
            continue
        rates = pricing_provider.get_sp_rate(
            sp,
            service=pricing_service,
            region=row.region,
            usage_component=usage_component,
            od_rate=row.od_rate,
            instance_type=row.instance_type or None,
            operating_system=row.operating_system or None,
            tenancy=row.tenancy or None,
        )
        if not _ZERO < rates.effective_rate <= row.od_rate:
            continue
        tier = _account_tier(sp, row, payer_account_ids)
        if tier is None:  # pragma: no cover - sp_covers_row already rejected this
            continue
        candidates.append(
            _Candidate(
                index=index,
                row=row,
                usage_component=usage_component,
                rates=rates,
                account_tier=tier,
            )
        )

    candidates.sort(
        key=lambda candidate: (
            candidate.account_tier,
            UNUSED_RESERVATION_USAGE in candidate.row.usage_type,
            -candidate.rates.discount_pct,
            candidate.row.account_id,
            candidate.row.resource_id,
            candidate.row.usage_type,
            candidate.row.operation,
            candidate.row.interval_idx,
            candidate.row.quantity,
        )
    )
    return candidates


def _allocated_usage_row(
    sp: SavingsPlanCommitment,
    row: HourlyUsageRow,
    *,
    usage_component: str,
    line_item_type: str,
    quantity: Decimal,
    unblended_rate: Decimal,
    unblended_cost: Decimal,
    public_on_demand_rate: Decimal,
    public_on_demand_cost: Decimal,
    effective_cost: Decimal,
    sp_rate: Decimal,
    sp_effective_cost: Decimal,
) -> AllocatedUsageRow:
    """Build one plan-attributed usage row, copying the source row's identity.

    Args:
        sp: The Savings Plan that produced this line item.
        row: The usage row the line item was carved from.
        usage_component: Classified component, e.g. ``instance``.
        line_item_type: ``SavingsPlanCoveredUsage`` or ``SavingsPlanNegation``.
        quantity: Line-item quantity, possibly fractional.
        unblended_rate: Line-item unblended rate.
        unblended_cost: Line-item unblended cost.
        public_on_demand_rate: Line-item public on-demand rate.
        public_on_demand_cost: Line-item public on-demand cost.
        effective_cost: Line-item effective (amortized) cost.
        sp_rate: Savings Plan effective per-unit rate.
        sp_effective_cost: Savings Plan effective cost for the line item.

    Returns:
        The attributed usage row.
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
        usage_component=usage_component,
        line_item_type=line_item_type,
        pricing_term=PRICING_TERM_ON_DEMAND,
        quantity=quantity,
        unblended_rate=unblended_rate,
        unblended_cost=unblended_cost,
        public_on_demand_rate=public_on_demand_rate,
        public_on_demand_cost=public_on_demand_cost,
        effective_cost=effective_cost,
        commitment_id=sp.commitment_id,
        commitment_arn=sp.arn,
        commitment_family="savings_plan",
        commitment_name=sp.name,
        offering_type=sp.offering_type.value,
        lease_contract_length=sp.term.value,
        purchase_option=sp.payment_option.value,
        commitment_start_time=sp.start_time,
        commitment_end_time=sp.end_time,
        commitment_region=sp.region or "",
        commitment_instance_family=sp.instance_type_family or "",
        sp_rate=sp_rate,
        sp_effective_cost=sp_effective_cost,
    )


def _covered_usage_row(
    sp: SavingsPlanCommitment,
    row: HourlyUsageRow,
    *,
    usage_component: str,
    quantity: Decimal,
    sp_rate: Decimal,
    od_cost: Decimal,
    sp_cost: Decimal,
) -> AllocatedUsageRow:
    """Build the ``SavingsPlanCoveredUsage`` row for one covered slice.

    AWS reports the *public on-demand* cost on this line item; the discount is
    carried by the paired negation row, not by a reduced unblended cost.

    Args:
        sp: The Savings Plan that covered the slice.
        row: The usage row being covered.
        usage_component: Classified component, e.g. ``instance``.
        quantity: Covered quantity, possibly fractional.
        sp_rate: The plan's effective per-unit rate.
        od_cost: ``quantity * row.od_rate``.
        sp_cost: ``quantity * sp_rate``.

    Returns:
        The covered usage row.
    """
    return _allocated_usage_row(
        sp,
        row,
        usage_component=usage_component,
        line_item_type="SavingsPlanCoveredUsage",
        quantity=quantity,
        unblended_rate=row.od_rate,
        unblended_cost=od_cost,
        public_on_demand_rate=row.od_rate,
        public_on_demand_cost=od_cost,
        effective_cost=sp_cost,
        sp_rate=sp_rate,
        sp_effective_cost=sp_cost,
    )


def _negation_usage_row(
    sp: SavingsPlanCommitment,
    row: HourlyUsageRow,
    *,
    usage_component: str,
    quantity: Decimal,
    od_cost: Decimal,
) -> AllocatedUsageRow:
    """Build the ``SavingsPlanNegation`` row that cancels a covered line item.

    Args:
        sp: The Savings Plan that covered the slice.
        row: The usage row being covered.
        usage_component: Classified component, e.g. ``instance``.
        quantity: Covered quantity, matching the covered row.
        od_cost: ``quantity * row.od_rate``, negated on this row.

    Returns:
        The negation row.
    """
    return _allocated_usage_row(
        sp,
        row,
        usage_component=usage_component,
        line_item_type="SavingsPlanNegation",
        quantity=quantity,
        unblended_rate=-row.od_rate,
        unblended_cost=-od_cost,
        public_on_demand_rate=_ZERO,
        public_on_demand_cost=_ZERO,
        effective_cost=_ZERO,
        sp_rate=_ZERO,
        sp_effective_cost=_ZERO,
    )


def _fee_row(
    sp: SavingsPlanCommitment,
    *,
    hour_start: datetime,
    hour_end: datetime,
    line_item_type: str,
    unblended_cost: Decimal,
    used: Decimal,
) -> CommitmentFeeRow:
    """Build a non-resource Savings Plan fee row for one hour.

    Args:
        sp: The Savings Plan the fee belongs to.
        hour_start: Start of the UTC hour (inclusive).
        hour_end: End of the UTC hour (exclusive).
        line_item_type: ``SavingsPlanRecurringFee`` or ``SavingsPlanUpfrontFee``.
        unblended_cost: Cash cost of the fee for this hour.
        used: Commitment the plan spent during this hour.

    Returns:
        The fee row.
    """
    split = get_sp_commitment_split(sp)
    return CommitmentFeeRow(
        usage_start=hour_start,
        usage_end=hour_end,
        account_id=sp.owner_account_id,
        region=sp.region or "",
        availability_zone=None,
        service=SAVINGS_PLAN_FEE_SERVICE,
        product_code="ComputeSavingsPlans",
        line_item_type=line_item_type,
        pricing_term=PRICING_TERM_RESERVED,
        unblended_cost=unblended_cost,
        commitment_id=sp.commitment_id,
        commitment_arn=sp.arn,
        commitment_family="savings_plan",
        commitment_name=sp.name,
        lease_contract_length=sp.term.value,
        purchase_option=sp.payment_option.value,
        commitment_start_time=sp.start_time,
        commitment_end_time=sp.end_time,
        offering_type=sp.offering_type.value,
        commitment_region=sp.region or "",
        commitment_instance_family=sp.instance_type_family or "",
        sp_total_commitment_to_date=sp.hourly_commitment,
        sp_used_commitment=used,
        sp_amortized_upfront_commitment_for_billing_period=split.hourly_upfront_amortization,
        sp_recurring_commitment_for_billing_period=split.hourly_recurring_fee,
        tags=tuple(sorted(sp.tags.items())),
    )


def _recurring_fee_row(
    sp: SavingsPlanCommitment,
    *,
    hour_start: datetime,
    hour_end: datetime,
    used: Decimal,
) -> CommitmentFeeRow:
    """Build the hourly ``SavingsPlanRecurringFee`` row for one plan.

    Args:
        sp: The active Savings Plan.
        hour_start: Start of the UTC hour (inclusive).
        hour_end: End of the UTC hour (exclusive).
        used: Commitment the plan spent during this hour.

    Returns:
        The recurring fee row.
    """
    return _fee_row(
        sp,
        hour_start=hour_start,
        hour_end=hour_end,
        line_item_type="SavingsPlanRecurringFee",
        unblended_cost=get_sp_commitment_split(sp).hourly_recurring_fee,
        used=used,
    )


def _upfront_fee_row(
    sp: SavingsPlanCommitment,
    *,
    hour_start: datetime,
    hour_end: datetime,
    used: Decimal,
) -> CommitmentFeeRow:
    """Build the one-time ``SavingsPlanUpfrontFee`` row for a purchase hour.

    Args:
        sp: The Savings Plan purchased in this hour.
        hour_start: Start of the UTC hour (inclusive).
        hour_end: End of the UTC hour (exclusive).
        used: Commitment the plan spent during its first hour.

    Returns:
        The upfront fee row.
    """
    return _fee_row(
        sp,
        hour_start=hour_start,
        hour_end=hour_end,
        line_item_type="SavingsPlanUpfrontFee",
        unblended_cost=get_sp_commitment_split(sp).total_upfront,
        used=used,
    )


def allocate_sps_for_hour(
    rows: Sequence[HourlyUsageRow],
    active_sps: Sequence[SavingsPlanCommitment],
    *,
    hour_start: datetime,
    hour_end: datetime,
    payer_account_ids: Mapping[str, str],
    pricing_provider: CommitmentPricingProvider,
) -> SPHourAllocationResult:
    """Apply every active Savings Plan to one hour of uncovered usage.

    Plans consume usage greedily: each plan walks its eligible candidates in
    AWS's order and spends its hourly commitment on whole rows first, then
    fractionally on the row that exhausts the budget. A partially covered row
    is replaced by its remainder so the next plan can cover the rest, and
    whatever survives reaches on-demand billing.

    This function is pure: it copies ``rows`` into a working list and never
    mutates the caller's sequence or the rows themselves. Money is accumulated
    in a 60-digit :class:`decimal.Context`, so per-row amounts sum exactly and
    the commitment totals reconcile to the last digit.

    Args:
        rows: Uncovered usage rows for the hour, in input order.
        active_sps: Savings Plans active during the hour, in any order.
        hour_start: Start of the UTC hour (inclusive).
        hour_end: End of the UTC hour (exclusive).
        payer_account_ids: Member account id to payer account id mapping.
        pricing_provider: Source of per-unit plan rates.

    Returns:
        The hour's allocated rows, unconsumed remainders and fee rows, plus the
        plan-level commitment totals.
    """
    if not active_sps:
        return SPHourAllocationResult(
            allocated_rows=[],
            remaining_uncovered=list(rows),
            recurring_fee_rows=[],
            upfront_fee_rows=[],
            total_commitment=_ZERO,
            total_used_commitment=_ZERO,
            total_unused_commitment=_ZERO,
        )

    remaining = list(rows)
    allocated_rows: list[AllocatedUsageRow] = []
    recurring_fee_rows: list[CommitmentFeeRow] = []
    upfront_fee_rows: list[CommitmentFeeRow] = []
    total_commitment = _ZERO
    total_used = _ZERO

    for sp in _ordered_plans(active_sps):
        total_commitment = _ACCUMULATOR.add(total_commitment, sp.hourly_commitment)
        remaining_budget = sp.hourly_commitment
        used_budget = _ZERO
        replacements: dict[int, HourlyUsageRow] = {}
        removals: set[int] = set()

        for candidate in _eligible_candidates(sp, remaining, payer_account_ids, pricing_provider):
            if remaining_budget <= _ZERO:
                break
            row = candidate.row
            sp_rate = candidate.rates.effective_rate
            max_sp_spend = row.quantity * sp_rate
            if remaining_budget >= max_sp_spend:
                covered_quantity = row.quantity
                covered_spend = max_sp_spend
                uncovered_quantity = _ZERO
            else:
                covered_spend = remaining_budget
                covered_quantity = covered_spend / sp_rate
                uncovered_quantity = row.quantity - covered_quantity

            covered_od_cost = covered_quantity * row.od_rate
            allocated_rows.append(
                _covered_usage_row(
                    sp,
                    row,
                    usage_component=candidate.usage_component,
                    quantity=covered_quantity,
                    sp_rate=sp_rate,
                    od_cost=covered_od_cost,
                    sp_cost=covered_spend,
                )
            )
            allocated_rows.append(
                _negation_usage_row(
                    sp,
                    row,
                    usage_component=candidate.usage_component,
                    quantity=covered_quantity,
                    od_cost=covered_od_cost,
                )
            )

            remaining_budget = _ACCUMULATOR.subtract(remaining_budget, covered_spend)
            used_budget = _ACCUMULATOR.add(used_budget, covered_spend)

            if uncovered_quantity > _ZERO:
                replacements[candidate.index] = replace(row, quantity=uncovered_quantity)
            else:
                removals.add(candidate.index)

        if replacements or removals:
            remaining = [
                replacements.get(index, row)
                for index, row in enumerate(remaining)
                if index not in removals
            ]

        recurring_fee_rows.append(
            _recurring_fee_row(sp, hour_start=hour_start, hour_end=hour_end, used=used_budget)
        )
        if (
            not sp.is_baseline
            and sp.payment_option is not PaymentOption.NO_UPFRONT
            and hour_start <= sp.start_time < hour_end
        ):
            upfront_fee_rows.append(
                _upfront_fee_row(sp, hour_start=hour_start, hour_end=hour_end, used=used_budget)
            )

        total_used = _ACCUMULATOR.add(total_used, used_budget)

    return SPHourAllocationResult(
        allocated_rows=allocated_rows,
        remaining_uncovered=remaining,
        recurring_fee_rows=recurring_fee_rows,
        upfront_fee_rows=upfront_fee_rows,
        total_commitment=total_commitment,
        total_used_commitment=total_used,
        total_unused_commitment=_ACCUMULATOR.subtract(total_commitment, total_used),
    )
