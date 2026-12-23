"""Tests for the Savings Plans hourly allocator.

Covers: usage-component classification, plan scope matching (region, family,
account-sharing tiers), the reading-order zero-commitment fast path, EC2
Instance before Compute precedence, greedy descending-savings ordering, exact
fractional splits, hourly recurring and one-time upfront fee rows, and the four
conservation properties (quantity, negation, commitment, order invariance).
"""

from __future__ import annotations

import random
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime, timedelta
from decimal import Context, Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from curgen.commitments.models import (
    PaymentOption,
    SavingsPlanCommitment,
    SavingsPlanOfferingType,
)
from curgen.commitments.pricing import CommitmentPricingProvider, CommitmentRates
from curgen.commitments.records import AllocatedUsageRow, HourlyUsageRow
from curgen.commitments.sp_allocator import (
    SPHourAllocationResult,
    allocate_sps_for_hour,
    classify_sp_usage_component,
    sp_covers_row,
)
from tests._hypothesis_profiles import load_ci_profile

load_ci_profile()

ANCHOR = datetime(2026, 1, 1, tzinfo=UTC)
HOUR_END = ANCHOR + timedelta(hours=1)

OWNER = "111111111111"
LINKED = "222222222222"
OTHER_PAYER = "333333333333"
STRANGER = "444444444444"

#: Consolidated-billing topology: OWNER and LINKED share one payer.
PAYERS: dict[str, str] = {OWNER: "payer-a", LINKED: "payer-a", OTHER_PAYER: "payer-b"}

ZERO = Decimal("0")

#: Wide-precision context so test-side sums of 28-digit Decimals stay exact.
_EXACT_CONTEXT = Context(prec=60)

#: Published per-(offering type, service, component) rates used by the fixtures.
RATES: dict[tuple[str, str, str], Decimal] = {
    ("EC2InstanceSavingsPlans", "ec2", "instance"): Decimal("0.12"),
    ("ComputeSavingsPlans", "ec2", "instance"): Decimal("0.10"),
    ("ComputeSavingsPlans", "ecs", "fargate_vcpu"): Decimal("0.028"),
    ("ComputeSavingsPlans", "lambda", "lambda_duration"): Decimal("0.0000138"),
}

#: 40% / 30.8% / 17.2% off on-demand, for the greedy-ordering test.
GREEDY_RATES: dict[tuple[str, str, str], Decimal] = {
    ("ComputeSavingsPlans", "ec2", "instance"): Decimal("0.12"),
    ("ComputeSavingsPlans", "ecs", "fargate_vcpu"): Decimal("0.028"),
    ("ComputeSavingsPlans", "lambda", "lambda_duration"): Decimal("0.0000138"),
}


class _FixedRateProvider(CommitmentPricingProvider):
    """Pricing provider that returns fixed per-key rates, falling back to on-demand."""

    def __init__(self, rates: Mapping[tuple[str, str, str], Decimal]) -> None:
        super().__init__()
        self._rates = dict(rates)

    def get_sp_rate(
        self,
        sp: SavingsPlanCommitment,
        *,
        service: str,
        region: str,
        usage_component: str,
        od_rate: Decimal,
        instance_type: str | None = None,
        operating_system: str | None = None,
        tenancy: str | None = None,
    ) -> CommitmentRates:
        del region, instance_type, operating_system, tenancy
        rate = self._rates.get((sp.offering_type.value, service, usage_component), od_rate)
        discount = (od_rate - rate) / od_rate * Decimal("100") if od_rate > ZERO else ZERO
        return CommitmentRates(
            od_rate=od_rate,
            effective_rate=rate,
            hourly_upfront_amortization=ZERO,
            hourly_recurring_fee=ZERO,
            total_upfront=ZERO,
            discount_pct=discount,
        )


def _usage_row(
    *,
    resource_id: str = "i-0001",
    account_id: str = OWNER,
    region: str = "us-east-1",
    availability_zone: str | None = "us-east-1a",
    service: str = "ec2",
    product_code: str = "AmazonEC2",
    usage_type: str = "BoxUsage:m5.large",
    operation: str = "RunInstances",
    quantity: Decimal = Decimal("1"),
    od_rate: Decimal = Decimal("0.20"),
    pricing_unit: str = "Hrs",
    instance_type: str = "m5.large",
    is_spot: bool = False,
    interval_idx: int = 0,
) -> HourlyUsageRow:
    """Build one hourly usage row, defaulted to a single EC2 ``m5.large`` hour."""
    return HourlyUsageRow(
        usage_start=ANCHOR,
        usage_end=HOUR_END,
        resource_id=resource_id,
        account_id=account_id,
        region=region,
        availability_zone=availability_zone,
        service=service,
        product_code=product_code,
        usage_type=usage_type,
        operation=operation,
        quantity=quantity,
        od_rate=od_rate,
        pricing_unit=pricing_unit,
        instance_type=instance_type,
        is_spot=is_spot,
        interval_idx=interval_idx,
    )


def _fargate_row(
    *,
    resource_id: str = "fargate-1",
    account_id: str = OWNER,
    quantity: Decimal = Decimal("1"),
    usage_type: str = "Fargate-vCPU-Hours:perCPU",
) -> HourlyUsageRow:
    """Build one ECS Fargate vCPU-hour usage row."""
    return _usage_row(
        resource_id=resource_id,
        account_id=account_id,
        service="ecs",
        product_code="AmazonECS",
        usage_type=usage_type,
        operation="RunTasks",
        quantity=quantity,
        od_rate=Decimal("0.04048"),
        pricing_unit="vCPU-Hours",
        instance_type="",
    )


def _lambda_row(
    *, resource_id: str = "lambda-1", quantity: Decimal = Decimal("1")
) -> HourlyUsageRow:
    """Build one AWS Lambda GB-second usage row."""
    return _usage_row(
        resource_id=resource_id,
        service="lambda",
        product_code="AWSLambda",
        usage_type="Lambda-GB-Second",
        operation="Invoke",
        quantity=quantity,
        od_rate=Decimal("0.0000166667"),
        pricing_unit="GB-Seconds",
        instance_type="",
    )


def _make_sp(
    *,
    commitment_id: str,
    offering_type: SavingsPlanOfferingType = SavingsPlanOfferingType.COMPUTE,
    hourly_commitment: Decimal = Decimal("1"),
    owner_account_id: str = OWNER,
    region: str | None = None,
    instance_type_family: str | None = None,
    payment_option: PaymentOption = PaymentOption.NO_UPFRONT,
    start_time: datetime = ANCHOR,
    end_time: datetime = ANCHOR + timedelta(hours=24),
    is_baseline: bool = False,
    sharing_enabled: bool = True,
    tags: Mapping[str, str] | None = None,
) -> SavingsPlanCommitment:
    """Build one Savings Plan, defaulting to a Compute plan owned by ``OWNER``."""
    return SavingsPlanCommitment(
        commitment_id=commitment_id,
        arn=f"arn:aws:savingsplans::{owner_account_id}:savingsplan/{commitment_id}",
        owner_account_id=owner_account_id,
        offering_type=offering_type,
        hourly_commitment=hourly_commitment,
        region=region,
        instance_type_family=instance_type_family,
        payment_option=payment_option,
        start_time=start_time,
        end_time=end_time,
        is_baseline=is_baseline,
        sharing_enabled=sharing_enabled,
        tags=dict(tags or {}),
    )


def _instance_sp(
    *,
    commitment_id: str = "sp-instance",
    hourly_commitment: Decimal = Decimal("1"),
    region: str = "us-east-1",
    instance_type_family: str = "m5",
) -> SavingsPlanCommitment:
    """Build an EC2 Instance Savings Plan for the ``m5`` family."""
    return _make_sp(
        commitment_id=commitment_id,
        offering_type=SavingsPlanOfferingType.EC2_INSTANCE,
        hourly_commitment=hourly_commitment,
        region=region,
        instance_type_family=instance_type_family,
    )


def _allocate(
    rows: Iterable[HourlyUsageRow],
    sps: Iterable[SavingsPlanCommitment],
    *,
    provider: CommitmentPricingProvider | None = None,
    payer_account_ids: Mapping[str, str] | None = None,
) -> SPHourAllocationResult:
    """Allocate one hour with the default fixture rates and payer topology."""
    return allocate_sps_for_hour(
        list(rows),
        list(sps),
        hour_start=ANCHOR,
        hour_end=HOUR_END,
        payer_account_ids=PAYERS if payer_account_ids is None else payer_account_ids,
        pricing_provider=provider or _FixedRateProvider(RATES),
    )


def _covered(result: SPHourAllocationResult) -> list[AllocatedUsageRow]:
    """Return only the ``SavingsPlanCoveredUsage`` rows of a result."""
    return [row for row in result.allocated_rows if row.line_item_type == "SavingsPlanCoveredUsage"]


def _negations(result: SPHourAllocationResult) -> list[AllocatedUsageRow]:
    """Return only the ``SavingsPlanNegation`` rows of a result."""
    return [row for row in result.allocated_rows if row.line_item_type == "SavingsPlanNegation"]


def _sum(values: Iterable[Decimal]) -> Decimal:
    """Sum Decimals in a wide context so no test-side rounding creeps in."""
    total = ZERO
    for value in values:
        total = _EXACT_CONTEXT.add(total, value)
    return total


def _canonical(result: SPHourAllocationResult) -> tuple[object, ...]:
    """Render a result so two allocations can be compared regardless of row order."""
    return (
        tuple(sorted(repr(row) for row in result.allocated_rows)),
        tuple(sorted(repr(row) for row in result.remaining_uncovered)),
        tuple(sorted(repr(row) for row in result.recurring_fee_rows)),
        tuple(sorted(repr(row) for row in result.upfront_fee_rows)),
        result.total_commitment,
        result.total_used_commitment,
        result.total_unused_commitment,
    )


# ---------------------------------------------------------------------------
# Classification and scope
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("service", "product_code", "usage_type", "instance_type", "expected"),
    [
        ("ec2", "AmazonEC2", "BoxUsage:m5.large", "m5.large", ("ec2", "instance")),
        ("eks", "AmazonEC2", "BoxUsage:m5.large", "m5.large", ("ec2", "instance")),
        ("ecs", "AmazonECS", "Fargate-vCPU-Hours:perCPU", "", ("ecs", "fargate_vcpu")),
        ("ecs", "AmazonECS", "Fargate-vCPU-Hours:perCPU-ARM", "", ("ecs", "fargate_vcpu_arm")),
        ("ecs", "AmazonECS", "Fargate-GB-Hours", "", ("ecs", "fargate_memory")),
        ("ecs", "AmazonECS", "Fargate-GB-Hours-ARM", "", ("ecs", "fargate_memory_arm")),
        ("lambda", "AWSLambda", "Lambda-GB-Second", "", ("lambda", "lambda_duration")),
        ("lambda", "AWSLambda", "Lambda-GB-Second-ARM", "", ("lambda", "lambda_duration_arm")),
        ("lambda", "AWSLambda", "Request", "", ("lambda", "lambda_request")),
        ("lambda", "AWSLambda", "Request-ARM", "", ("lambda", "lambda_request_arm")),
        ("ebs", "AmazonEC2", "EBS:VolumeUsage.gp3", "", None),
        ("ecs", "AmazonECS", "Fargate-Other", "", None),
        ("lambda", "AWSLambda", "Lambda-Other", "", None),
        ("s3", "AmazonS3", "TimedStorage-ByteHrs", "", None),
        ("rds", "AmazonRDS", "InstanceUsage:db.r5.large", "db.r5.large", None),
        ("eks", "AmazonEKS", "EKS:Cluster-Hours", "", None),
    ],
)
def test_classify_sp_usage_component(
    service: str,
    product_code: str,
    usage_type: str,
    instance_type: str,
    expected: tuple[str, str] | None,
) -> None:
    row = _usage_row(
        service=service,
        product_code=product_code,
        usage_type=usage_type,
        instance_type=instance_type,
    )

    assert classify_sp_usage_component(row) == expected


def test_classify_excludes_spot_and_non_positive_rows() -> None:
    assert classify_sp_usage_component(_usage_row(is_spot=True)) is None
    assert classify_sp_usage_component(_usage_row(quantity=Decimal("0"))) is None
    assert classify_sp_usage_component(_usage_row(quantity=Decimal("-1"))) is None
    assert classify_sp_usage_component(_usage_row(od_rate=Decimal("0"))) is None
    assert classify_sp_usage_component(_usage_row(od_rate=Decimal("-0.2"))) is None


def test_ec2_instance_plan_scope_is_region_and_family_bound() -> None:
    sp = _instance_sp()

    assert sp_covers_row(sp, _usage_row(), "ec2", payer_account_ids=PAYERS)
    assert not sp_covers_row(sp, _usage_row(region="us-west-2"), "ec2", payer_account_ids=PAYERS)
    assert not sp_covers_row(
        sp,
        _usage_row(instance_type="c5.large", usage_type="BoxUsage:c5.large"),
        "ec2",
        payer_account_ids=PAYERS,
    )
    assert not sp_covers_row(sp, _fargate_row(), "ecs", payer_account_ids=PAYERS)
    assert not sp_covers_row(sp, _lambda_row(), "lambda", payer_account_ids=PAYERS)


def test_compute_plan_scope_is_region_and_family_agnostic() -> None:
    sp = _make_sp(commitment_id="sp-compute")

    assert sp_covers_row(sp, _usage_row(region="eu-west-1"), "ec2", payer_account_ids=PAYERS)
    assert sp_covers_row(sp, _fargate_row(), "ecs", payer_account_ids=PAYERS)
    assert sp_covers_row(sp, _lambda_row(), "lambda", payer_account_ids=PAYERS)
    assert not sp_covers_row(sp, _usage_row(), "rds", payer_account_ids=PAYERS)


# ---------------------------------------------------------------------------
# Fast path, precedence and greedy ordering
# ---------------------------------------------------------------------------


def test_no_active_plans_returns_rows_untouched() -> None:
    rows = [_usage_row(), _fargate_row()]

    result = _allocate(rows, [])

    assert result.allocated_rows == []
    assert result.remaining_uncovered == rows
    assert result.recurring_fee_rows == []
    assert result.upfront_fee_rows == []
    assert result.total_commitment == ZERO
    assert result.total_used_commitment == ZERO
    assert result.total_unused_commitment == ZERO


def test_ec2_instance_plan_precedes_compute_plan() -> None:
    rows = [
        _usage_row(),
        _usage_row(resource_id="i-0002", usage_type="BoxUsage:c5.large", instance_type="c5.large"),
    ]
    compute = _make_sp(commitment_id="sp-compute", hourly_commitment=Decimal("1"))
    instance = _instance_sp(hourly_commitment=Decimal("1"))

    # The Compute plan is listed first: processing order must not follow input order.
    result = _allocate(rows, [compute, instance])

    covered = _covered(result)
    assert [(row.usage_type, row.commitment_id) for row in covered] == [
        ("BoxUsage:m5.large", "sp-instance"),
        ("BoxUsage:c5.large", "sp-compute"),
    ]
    assert [row.sp_rate for row in covered] == [Decimal("0.12"), Decimal("0.10")]
    assert result.remaining_uncovered == []
    assert result.total_used_commitment == Decimal("0.22")
    assert result.total_unused_commitment == Decimal("1.78")


def test_greedy_order_follows_descending_savings_percentage() -> None:
    rows = [_usage_row(), _fargate_row(), _lambda_row()]
    sp = _make_sp(commitment_id="sp-compute", hourly_commitment=Decimal("0.13"))

    result = _allocate(rows, [sp], provider=_FixedRateProvider(GREEDY_RATES))

    covered = _covered(result)
    assert [row.resource_id for row in covered] == ["i-0001", "fargate-1"]
    assert covered[0].quantity == Decimal("1")
    assert covered[0].effective_cost == Decimal("0.12")
    assert covered[1].quantity == Decimal("0.01") / Decimal("0.028")
    assert covered[1].effective_cost == Decimal("0.01")

    remaining = {row.resource_id: row.quantity for row in result.remaining_uncovered}
    assert remaining == {
        "fargate-1": Decimal("1") - Decimal("0.01") / Decimal("0.028"),
        "lambda-1": Decimal("1"),
    }


def test_exact_fractional_split_across_two_plans() -> None:
    rows = [_usage_row(quantity=Decimal("1"), od_rate=Decimal("0.20"))]
    instance = _instance_sp(hourly_commitment=Decimal("0.10"))
    compute = _make_sp(commitment_id="sp-compute", hourly_commitment=Decimal("0.02"))
    provider = _FixedRateProvider(
        {**RATES, ("ComputeSavingsPlans", "ec2", "instance"): Decimal("0.14")}
    )

    result = _allocate(rows, [compute, instance], provider=provider)

    first, second = _covered(result)
    assert first.commitment_id == "sp-instance"
    assert first.quantity == Decimal("0.10") / Decimal("0.12")
    assert first.effective_cost == Decimal("0.10")
    assert first.unblended_cost == first.quantity * Decimal("0.20")
    assert second.commitment_id == "sp-compute"
    assert second.quantity == Decimal("0.02") / Decimal("0.14")
    assert second.effective_cost == Decimal("0.02")

    (remainder,) = result.remaining_uncovered
    assert remainder.resource_id == "i-0001"
    assert remainder.quantity == Decimal("1") - first.quantity - second.quantity

    assert [fee.sp_used_commitment for fee in result.recurring_fee_rows] == [
        Decimal("0.10"),
        Decimal("0.02"),
    ]
    assert result.total_commitment == Decimal("0.12")
    assert result.total_used_commitment == Decimal("0.12")
    assert result.total_unused_commitment == ZERO


def test_eks_node_group_box_usage_is_covered() -> None:
    row = _usage_row(resource_id="eks-node", service="eks", usage_type="BoxUsage:m5.large")

    result = _allocate([row], [_instance_sp(hourly_commitment=Decimal("1"))])

    (covered,) = _covered(result)
    assert covered.commitment_id == "sp-instance"
    assert covered.quantity == Decimal("1")
    assert covered.sp_rate == Decimal("0.12")
    assert result.remaining_uncovered == []

    compute_only = _allocate([row], [_make_sp(commitment_id="sp-compute")])

    (compute_covered,) = _covered(compute_only)
    assert compute_covered.commitment_id == "sp-compute"


# ---------------------------------------------------------------------------
# Account sharing
# ---------------------------------------------------------------------------


def test_owner_account_is_served_before_shared_linked_account() -> None:
    rows = [
        _usage_row(resource_id="linked", account_id=LINKED),
        _usage_row(resource_id="stranger", account_id=STRANGER),
        _usage_row(resource_id="owner", account_id=OWNER),
        _usage_row(resource_id="other-payer", account_id=OTHER_PAYER),
    ]
    sp = _make_sp(commitment_id="sp-shared", hourly_commitment=Decimal("0.15"))

    result = _allocate(rows, [sp])

    covered = _covered(result)
    assert [row.resource_id for row in covered] == ["owner", "linked"]
    assert covered[0].quantity == Decimal("1")
    assert covered[1].quantity == Decimal("0.05") / Decimal("0.10")

    remaining = {row.resource_id: row.quantity for row in result.remaining_uncovered}
    assert remaining == {
        "linked": Decimal("1") - Decimal("0.05") / Decimal("0.10"),
        "stranger": Decimal("1"),
        "other-payer": Decimal("1"),
    }
    assert result.total_used_commitment == Decimal("0.15")


def test_sharing_disabled_excludes_linked_accounts() -> None:
    rows = [_usage_row(resource_id="owner"), _usage_row(resource_id="linked", account_id=LINKED)]
    sp = _make_sp(
        commitment_id="sp-unshared",
        hourly_commitment=Decimal("0.15"),
        sharing_enabled=False,
    )

    result = _allocate(rows, [sp])

    assert [row.resource_id for row in _covered(result)] == ["owner"]
    assert [row.resource_id for row in result.remaining_uncovered] == ["linked"]
    assert result.total_used_commitment == Decimal("0.10")


# ---------------------------------------------------------------------------
# Ineligible usage
# ---------------------------------------------------------------------------


def test_ineligible_services_and_spot_rows_are_untouched() -> None:
    rows = [
        _usage_row(
            resource_id="s3",
            service="s3",
            product_code="AmazonS3",
            usage_type="TimedStorage-ByteHrs",
            pricing_unit="GB-Mo",
            instance_type="",
        ),
        _usage_row(
            resource_id="ebs",
            service="ebs",
            usage_type="EBS:VolumeUsage.gp3",
            pricing_unit="GB-Mo",
            instance_type="",
        ),
        _usage_row(
            resource_id="rds",
            service="rds",
            product_code="AmazonRDS",
            usage_type="InstanceUsage:db.r5.large",
            instance_type="db.r5.large",
        ),
        _usage_row(
            resource_id="nat",
            service="vpc",
            usage_type="NatGateway-Hours",
            instance_type="",
        ),
        _usage_row(
            resource_id="eks-control",
            service="eks",
            product_code="AmazonEKS",
            usage_type="EKS:Cluster-Hours",
            instance_type="",
        ),
        _usage_row(resource_id="spot", is_spot=True),
        _usage_row(resource_id="zero", quantity=Decimal("0")),
        _usage_row(resource_id="free", od_rate=Decimal("0")),
    ]

    result = _allocate(
        rows, [_make_sp(commitment_id="sp-compute", hourly_commitment=Decimal("100"))]
    )

    assert result.allocated_rows == []
    assert [row.resource_id for row in result.remaining_uncovered] == [
        row.resource_id for row in rows
    ]
    assert result.total_used_commitment == ZERO
    assert len(result.recurring_fee_rows) == 1


# ---------------------------------------------------------------------------
# Fee rows
# ---------------------------------------------------------------------------


def test_upfront_fee_only_for_non_baseline_purchases_in_the_hour() -> None:
    purchase = ANCHOR + timedelta(minutes=30)
    rows = [_usage_row()]
    plans = [
        _make_sp(
            commitment_id="sp-all-upfront",
            hourly_commitment=Decimal("1"),
            payment_option=PaymentOption.ALL_UPFRONT,
            start_time=purchase,
        ),
        _make_sp(
            commitment_id="sp-baseline",
            hourly_commitment=Decimal("1"),
            payment_option=PaymentOption.ALL_UPFRONT,
            start_time=purchase,
            is_baseline=True,
        ),
        _make_sp(
            commitment_id="sp-no-upfront",
            hourly_commitment=Decimal("1"),
            start_time=purchase,
        ),
        _make_sp(
            commitment_id="sp-partial",
            hourly_commitment=Decimal("1"),
            payment_option=PaymentOption.PARTIAL_UPFRONT,
            start_time=purchase,
        ),
        _make_sp(
            commitment_id="sp-existing",
            hourly_commitment=Decimal("1"),
            payment_option=PaymentOption.ALL_UPFRONT,
            start_time=ANCHOR - timedelta(hours=5),
        ),
    ]

    result = _allocate(rows, plans)

    assert [fee.commitment_id for fee in result.upfront_fee_rows] == [
        "sp-all-upfront",
        "sp-partial",
    ]
    for upfront in result.upfront_fee_rows:
        assert upfront.line_item_type == "SavingsPlanUpfrontFee"
        assert upfront.pricing_term == "SavingsPlan"
    assert [fee.unblended_cost for fee in result.upfront_fee_rows] == [
        Decimal("1") * Decimal("8760"),
        Decimal("0.5") * Decimal("8760"),
    ]

    assert len(result.recurring_fee_rows) == 5
    assert [fee.line_item_type for fee in result.recurring_fee_rows] == [
        "SavingsPlanRecurringFee"
    ] * 5
    by_id = {fee.commitment_id: fee for fee in result.recurring_fee_rows}
    assert by_id["sp-all-upfront"].unblended_cost == ZERO
    assert by_id["sp-all-upfront"].sp_amortized_upfront_commitment_for_billing_period == Decimal(
        "1"
    )
    assert by_id["sp-partial"].unblended_cost == Decimal("0.5")
    assert by_id["sp-no-upfront"].unblended_cost == Decimal("1")
    assert by_id["sp-existing"].unblended_cost == ZERO


def test_recurring_fee_row_carries_plan_metadata() -> None:
    sp = _make_sp(
        commitment_id="sp-meta",
        offering_type=SavingsPlanOfferingType.EC2_INSTANCE,
        region="us-west-2",
        instance_type_family="m5",
        hourly_commitment=Decimal("2"),
        tags={"team": "platform", "env": "prod"},
    )

    result = _allocate([], [sp])

    (fee,) = result.recurring_fee_rows
    assert fee.usage_start == ANCHOR
    assert fee.usage_end == HOUR_END
    assert fee.account_id == OWNER
    assert fee.region == "us-west-2"
    assert fee.availability_zone is None
    assert fee.service == "savingsplans"
    assert fee.product_code == "ComputeSavingsPlans"
    assert fee.pricing_term == "SavingsPlan"
    assert fee.commitment_arn == sp.arn
    assert fee.commitment_family == "savings_plan"
    assert fee.offering_type == "EC2InstanceSavingsPlans"
    assert fee.commitment_region == "us-west-2"
    assert fee.commitment_instance_family == "m5"
    assert fee.tags == (("env", "prod"), ("team", "platform"))
    assert fee.sp_total_commitment_to_date == Decimal("2")
    assert fee.sp_used_commitment == ZERO
    assert fee.sp_recurring_commitment_for_billing_period == Decimal("2")
    assert result.total_commitment == Decimal("2")
    assert result.total_unused_commitment == Decimal("2")


def test_unused_commitment_is_reported_for_an_idle_hour() -> None:
    result = _allocate([], [_make_sp(commitment_id="sp-idle", hourly_commitment=Decimal("0.75"))])

    assert result.total_commitment == Decimal("0.75")
    assert result.total_used_commitment == ZERO
    assert result.total_unused_commitment == Decimal("0.75")


# ---------------------------------------------------------------------------
# Property tests
# ---------------------------------------------------------------------------

_QUANTITY = st.decimals(min_value=Decimal("0.01"), max_value=Decimal("4"), places=3)
_COMMITMENT = st.decimals(min_value=Decimal("0.01"), max_value=Decimal("0.5"), places=3)


@st.composite
def _hourly_case(draw: st.DrawFn) -> tuple[list[HourlyUsageRow], list[SavingsPlanCommitment]]:
    """Draw EC2 rows, one Fargate row, and an instance + compute plan pair."""
    quantities = draw(st.lists(_QUANTITY, min_size=1, max_size=4))
    rows = [
        _usage_row(resource_id=f"i-{index:04d}", quantity=quantity)
        for index, quantity in enumerate(quantities)
    ]
    rows.append(_fargate_row(quantity=draw(_QUANTITY)))
    sps = [
        _make_sp(commitment_id="sp-compute", hourly_commitment=draw(_COMMITMENT)),
        _instance_sp(hourly_commitment=draw(_COMMITMENT)),
    ]
    return rows, sps


@given(case=_hourly_case())
def test_property_each_resource_keeps_its_quantity(
    case: tuple[list[HourlyUsageRow], list[SavingsPlanCommitment]],
) -> None:
    """Checked per resource: a total would hide coverage moved between resources."""
    rows, sps = case

    result = _allocate(rows, sps)

    covered, remaining = _covered(result), result.remaining_uncovered
    assert all(row.quantity > ZERO for row in [*covered, *remaining])
    # Covered quantities come from dividing the budget by a rate, so the identity
    # holds far beyond any economic precision but not bit-exactly.
    quantum = Decimal("1e-18")
    for row in rows:
        kept = _sum(
            [
                *(part.quantity for part in covered if part.resource_id == row.resource_id),
                *(part.quantity for part in remaining if part.resource_id == row.resource_id),
            ]
        )
        assert kept.quantize(quantum) == row.quantity.quantize(quantum)


@given(case=_hourly_case())
def test_property_negation_cancels_exactly(
    case: tuple[list[HourlyUsageRow], list[SavingsPlanCommitment]],
) -> None:
    rows, sps = case

    result = _allocate(rows, sps)

    covered_cost = _sum(row.unblended_cost for row in _covered(result))
    negation_cost = _sum(row.unblended_cost for row in _negations(result))
    assert _sum([covered_cost, negation_cost]) == ZERO
    assert len(_covered(result)) == len(_negations(result))
    assert result.allocated_rows[0::2] == _covered(result)


@given(case=_hourly_case())
def test_property_commitment_is_conserved(
    case: tuple[list[HourlyUsageRow], list[SavingsPlanCommitment]],
) -> None:
    """Checked per plan: a total would hide one plan spending another's commitment."""
    rows, sps = case

    result = _allocate(rows, sps)

    used_by_plan = {fee.commitment_id: fee.sp_used_commitment for fee in result.recurring_fee_rows}
    assert used_by_plan.keys() == {sp.commitment_id for sp in sps}
    for sp in sps:
        used = used_by_plan[sp.commitment_id]
        assert used is not None
        assert ZERO <= used <= sp.hourly_commitment
        assert used == _sum(
            row.effective_cost for row in _covered(result) if row.commitment_id == sp.commitment_id
        )
    assert result.total_used_commitment == _sum(used or ZERO for used in used_by_plan.values())
    assert result.total_used_commitment + result.total_unused_commitment == result.total_commitment
    assert result.total_commitment == _sum(sp.hourly_commitment for sp in sps)


@given(case=_hourly_case(), seed=st.integers(min_value=0, max_value=2**32 - 1))
def test_property_result_is_invariant_under_shuffled_input(
    case: tuple[list[HourlyUsageRow], list[SavingsPlanCommitment]],
    seed: int,
) -> None:
    rows, sps = case
    shuffled_rows = list(rows)
    shuffled_sps = list(sps)
    rng = random.Random(seed)
    rng.shuffle(shuffled_rows)
    rng.shuffle(shuffled_sps)

    baseline = _allocate(rows, sps)
    reordered = _allocate(shuffled_rows, shuffled_sps)

    assert _canonical(reordered) == _canonical(baseline)
