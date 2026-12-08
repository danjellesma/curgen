"""Tests for the unified hourly commitment allocation engine (WP-07).

Covers the composition of the Reserved Instance and Savings Plan allocators: the
empty-ledger fast path that never touches the pricing provider, RI-then-SP-then-
On-Demand precedence in a single hour, hourly and window-level accounting
summaries, idle hours that still accrue commitment fees, multi-month ``RIFee``
partitioning, post-expiration hours in a non-empty ledger, the conservation
identities every summary must satisfy, input validation, and determinism under
shuffled input. A Hypothesis property re-derives the summary identities from the
returned rows for arbitrary multi-hour windows.
"""

from __future__ import annotations

import random
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Context, Decimal
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from curgen.commitments.engine import (
    HourAllocationResult,
    WindowAllocationResult,
    allocate_hour,
    allocate_window,
)
from curgen.commitments.models import (
    Commitment,
    CommitmentLedger,
    PaymentOption,
    ReservedInstanceCommitment,
    RIScope,
    SavingsPlanCommitment,
    SavingsPlanOfferingType,
)
from curgen.commitments.pricing import CommitmentPricingProvider, CommitmentRates
from curgen.commitments.records import AllocatedUsageRow, HourlyUsageRow
from curgen.commitments.ri_allocator import PeriodRIAccumulator
from tests._hypothesis_profiles import load_ci_profile

load_ci_profile()

ANCHOR = datetime(2026, 1, 1, tzinfo=UTC)
HOUR_END = ANCHOR + timedelta(hours=1)

OWNER = "111111111111"
LINKED = "222222222222"

#: Consolidated-billing topology: OWNER and LINKED share one payer.
PAYERS: dict[str, str] = {OWNER: "payer-a", LINKED: "payer-a"}

ZERO = Decimal("0")

#: Wide-precision context so test-side sums of Decimal amounts stay exact.
_EXACT_CONTEXT = Context(prec=60)

#: Published per-(offering type, service, component) rates used by the fixtures.
RATES: dict[tuple[str, str, str], Decimal] = {
    ("EC2InstanceSavingsPlans", "ec2", "instance"): Decimal("0.08"),
    ("ComputeSavingsPlans", "ec2", "instance"): Decimal("0.10"),
    ("ComputeSavingsPlans", "ecs", "fargate_vcpu"): Decimal("0.02"),
    ("ComputeSavingsPlans", "lambda", "lambda_duration"): Decimal("0.00001"),
}

#: A path that never exists, so the exploding provider cannot read an artifact.
_MISSING_PARQUET = Path("/nonexistent/aws_commitments.parquet")


class _FixedRateProvider(CommitmentPricingProvider):
    """Pricing provider returning fixed Savings Plan rates, on-demand otherwise."""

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


class _ExplodingProvider(CommitmentPricingProvider):
    """Pricing provider that fails if any rate lookup happens."""

    def __init__(self) -> None:
        super().__init__(parquet_path=_MISSING_PARQUET)

    def get_ri_rates(
        self,
        ri: ReservedInstanceCommitment,
        *,
        od_rate: Decimal,
    ) -> CommitmentRates:
        del ri, od_rate
        raise AssertionError("pricing provider must not be called")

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
        del sp, service, region, usage_component, od_rate
        del instance_type, operating_system, tenancy
        raise AssertionError("pricing provider must not be called")


def _fixed_sp_provider(
    rates: Mapping[tuple[str, str, str], Decimal] | None = None,
) -> CommitmentPricingProvider:
    """Build a provider with fixed SP rates and effective RI rates from the models."""
    return _FixedRateProvider(RATES if rates is None else rates)


def _exploding_provider() -> CommitmentPricingProvider:
    """Build a provider that asserts no pricing lookup occurs."""
    return _ExplodingProvider()


def _usage_row(
    *,
    usage_start: datetime = ANCHOR,
    resource_id: str = "i-0001",
    account_id: str = OWNER,
    region: str = "us-east-1",
    availability_zone: str | None = "us-east-1a",
    service: str = "ec2",
    product_code: str = "AmazonEC2",
    usage_type: str | None = None,
    operation: str = "RunInstances",
    quantity: Decimal = Decimal("1"),
    od_rate: Decimal = Decimal("0.192"),
    pricing_unit: str = "Hrs",
    instance_type: str = "m5.large",
    is_spot: bool = False,
    interval_idx: int = 0,
) -> HourlyUsageRow:
    """Build one hourly usage row, defaulted to a single EC2 ``m5.large`` hour."""
    return HourlyUsageRow(
        usage_start=usage_start,
        usage_end=usage_start + timedelta(hours=1),
        resource_id=resource_id,
        account_id=account_id,
        region=region,
        availability_zone=availability_zone,
        service=service,
        product_code=product_code,
        usage_type=usage_type if usage_type is not None else f"BoxUsage:{instance_type}",
        operation=operation,
        quantity=quantity,
        od_rate=od_rate,
        pricing_unit=pricing_unit,
        instance_type=instance_type,
        is_spot=is_spot,
        interval_idx=interval_idx,
    )


def _ri(**overrides: object) -> ReservedInstanceCommitment:
    """Build a valid regional EC2 Reserved Instance, with one-line overrides."""
    values: dict[str, object] = {
        "commitment_id": "ri-0000000000000001",
        "arn": f"arn:aws:ec2:us-east-1:{OWNER}:reserved-instances/ri-0000000000000001",
        "subscription_id": "1234567890",
        "owner_account_id": OWNER,
        "service": "ec2",
        "region": "us-east-1",
        "instance_type": "m5.large",
        "count": 1,
        "start_time": ANCHOR,
        "end_time": ANCHOR + timedelta(days=365),
        "effective_rate": Decimal("0.10"),
    }
    values.update(overrides)
    if overrides.get("discount_rate") is not None:
        values.pop("effective_rate", None)
    return ReservedInstanceCommitment(**values)


def _sp(**overrides: object) -> SavingsPlanCommitment:
    """Build a valid Compute Savings Plan, with one-line overrides."""
    values: dict[str, object] = {
        "commitment_id": "sp-00000000-0000-0000-0000-000000000001",
        "arn": f"arn:aws:savingsplans::{OWNER}:savingsplan/sp-00000000-0000-0000-0000-000000000001",
        "owner_account_id": OWNER,
        "offering_type": SavingsPlanOfferingType.COMPUTE,
        "hourly_commitment": Decimal("1"),
        "start_time": ANCHOR,
        "end_time": ANCHOR + timedelta(days=365),
    }
    values.update(overrides)
    return SavingsPlanCommitment(**values)


def _ledger(*commitments: Commitment) -> CommitmentLedger:
    """Build a ledger holding the given commitments in insertion order."""
    ledger = CommitmentLedger()
    for commitment in commitments:
        ledger.add(commitment)
    return ledger


def _exact_sum(values: Iterable[Decimal]) -> Decimal:
    """Sum Decimals in a wide context so no test-side rounding creeps in."""
    total = ZERO
    for value in values:
        total = _EXACT_CONTEXT.add(total, value)
    return total


def _exact_add(*values: Decimal) -> Decimal:
    """Add Decimals in a wide context so identities compare bit-exactly."""
    return _exact_sum(values)


def _pct(numerator: Decimal, denominator: Decimal) -> Decimal:
    """Return ``numerator / denominator * 100`` exactly, as the engine does."""
    return _EXACT_CONTEXT.multiply(_EXACT_CONTEXT.divide(numerator, denominator), Decimal("100"))


def _group_by_hour[T](items: Iterable[T], key: Callable[[T], datetime]) -> dict[datetime, list[T]]:
    """Group items by their hour start, preserving first-seen order per group."""
    grouped: dict[datetime, list[T]] = {}
    for item in items:
        grouped.setdefault(key(item), []).append(item)
    return grouped


def _allocate_one_hour(
    rows: Sequence[HourlyUsageRow],
    ledger: CommitmentLedger,
    *,
    provider: CommitmentPricingProvider | None = None,
    hour_start: datetime = ANCHOR,
    hour_end: datetime = HOUR_END,
) -> HourAllocationResult:
    """Allocate one hour with the fixture payer topology."""
    return allocate_hour(
        rows,
        ledger,
        hour_start=hour_start,
        hour_end=hour_end,
        payer_account_ids=PAYERS,
        pricing_provider=provider if provider is not None else _fixed_sp_provider(),
    )


def _allocate_span(
    rows: Sequence[HourlyUsageRow],
    ledger: CommitmentLedger,
    *,
    hours: int = 1,
    provider: CommitmentPricingProvider | None = None,
    window_start: datetime = ANCHOR,
    ri_accumulator: PeriodRIAccumulator | None = None,
) -> WindowAllocationResult:
    """Allocate a whole-hour window with the fixture payer topology."""
    return allocate_window(
        rows,
        ledger,
        window_start=window_start,
        window_end=window_start + timedelta(hours=hours),
        payer_account_ids=PAYERS,
        pricing_provider=provider if provider is not None else _fixed_sp_provider(),
        ri_accumulator=ri_accumulator,
    )


def _allocated_multiset(
    rows: Iterable[AllocatedUsageRow],
) -> list[tuple[str, str, Decimal, Decimal]]:
    """Render allocated rows order-independently for multiset comparison."""
    return sorted(
        (row.resource_id, row.line_item_type, row.quantity, row.effective_cost) for row in rows
    )


# ---------------------------------------------------------------------------
# Zero-commitment fast path
# ---------------------------------------------------------------------------


def test_zero_commitment_fast_path_leaves_usage_on_demand() -> None:
    rows = [
        _usage_row(resource_id="i-ec2", quantity=Decimal("1"), od_rate=Decimal("0.192")),
        _usage_row(
            resource_id="ebs-1",
            service="ebs",
            product_code="AmazonEC2",
            usage_type="EBS:VolumeUsage.gp3",
            quantity=Decimal("1"),
            od_rate=Decimal("0.08"),
            pricing_unit="GB-Mo",
            instance_type="",
            availability_zone=None,
        ),
    ]

    result = _allocate_one_hour(
        rows,
        CommitmentLedger(),
        provider=_exploding_provider(),
    )

    assert [row.line_item_type for row in result.allocated_rows] == ["Usage", "Usage"]
    for allocated, source in zip(result.allocated_rows, rows, strict=True):
        assert allocated.unblended_cost == source.od_cost
        assert allocated.public_on_demand_cost == source.od_cost
        assert allocated.effective_cost == source.od_cost
    assert result.sp_recurring_fee_rows == []
    assert result.upfront_fee_rows == []
    assert result.ri_tallies == []

    expected = _exact_sum(row.od_cost for row in rows)
    summary = result.summary
    assert summary.total_on_demand_cost == expected
    assert summary.total_amortized_cost == expected
    assert summary.total_billed_cost == expected
    assert summary.uncovered_od_cost == expected
    assert summary.ri_covered_od_cost == ZERO
    assert summary.sp_covered_od_cost == ZERO
    assert summary.commitment_savings == ZERO
    assert summary.ri_utilization_pct is None
    assert summary.sp_utilization_pct is None
    assert summary.ri_coverage_pct == ZERO
    assert summary.sp_coverage_pct == ZERO


def test_zero_commitment_window_returns_no_summaries() -> None:
    rows = [
        _usage_row(resource_id="i-ec2"),
        _usage_row(
            resource_id="ebs-1",
            service="ebs",
            product_code="AmazonEC2",
            usage_type="EBS:VolumeUsage.gp3",
            quantity=Decimal("1"),
            od_rate=Decimal("0.08"),
            pricing_unit="GB-Mo",
            instance_type="",
            availability_zone=None,
        ),
    ]

    result = _allocate_span(
        rows,
        CommitmentLedger(),
        hours=2,
        provider=_exploding_provider(),
    )

    assert result.hour_summaries == []
    assert [row.line_item_type for row in result.allocated_rows] == ["Usage", "Usage"]
    assert [row.unblended_cost for row in result.allocated_rows] == [row.od_cost for row in rows]
    assert result.sp_recurring_fee_rows == []
    assert result.upfront_fee_rows == []
    assert result.ri_tallies == []


def test_zero_cost_hour_reports_no_coverage_ratio() -> None:
    rows = [_usage_row(resource_id="i-free", quantity=Decimal("0"))]

    result = _allocate_one_hour(rows, CommitmentLedger(), provider=_exploding_provider())

    summary = result.summary
    assert summary.total_on_demand_cost == ZERO
    assert summary.total_amortized_cost == ZERO
    assert summary.total_billed_cost == ZERO
    assert summary.commitment_savings == ZERO
    assert summary.ri_coverage_pct is None
    assert summary.sp_coverage_pct is None


# ---------------------------------------------------------------------------
# Full precedence chain in one hour
# ---------------------------------------------------------------------------


def _precedence_rows() -> list[HourlyUsageRow]:
    """Build the eight mixed rows of the precedence scenario."""
    return [
        _usage_row(
            resource_id="i-0001-zonal",
            instance_type="m5.large",
            availability_zone="us-east-1a",
            quantity=Decimal("1"),
            od_rate=Decimal("0.192"),
            interval_idx=0,
        ),
        _usage_row(
            resource_id="i-0002-regional",
            instance_type="m5.xlarge",
            availability_zone="us-east-1a",
            quantity=Decimal("1"),
            od_rate=Decimal("0.384"),
            interval_idx=1,
        ),
        _usage_row(
            resource_id="i-0003-instance-sp",
            instance_type="c5.large",
            usage_type="BoxUsage:c5.large",
            availability_zone="us-east-1a",
            quantity=Decimal("2"),
            od_rate=Decimal("0.17"),
            interval_idx=2,
        ),
        _usage_row(
            resource_id="i-0004-compute-ec2",
            instance_type="m5.large",
            availability_zone="us-east-1a",
            quantity=Decimal("1"),
            od_rate=Decimal("0.19"),
            interval_idx=3,
        ),
        _usage_row(
            resource_id="fargate-1",
            service="ecs",
            product_code="AmazonECS",
            usage_type="Fargate-vCPU-Hours:perCPU",
            operation="RunTasks",
            quantity=Decimal("5"),
            od_rate=Decimal("0.04048"),
            pricing_unit="vCPU-Hours",
            instance_type="",
            interval_idx=4,
        ),
        _usage_row(
            resource_id="lambda-1",
            service="lambda",
            product_code="AWSLambda",
            usage_type="Lambda-GB-Second",
            operation="Invoke",
            quantity=Decimal("1000"),
            od_rate=Decimal("0.0000166667"),
            pricing_unit="GB-Seconds",
            instance_type="",
            interval_idx=5,
        ),
        _usage_row(
            resource_id="spot-1",
            instance_type="m5.large",
            availability_zone="us-east-1a",
            quantity=Decimal("1"),
            od_rate=Decimal("0.05"),
            is_spot=True,
            interval_idx=6,
        ),
        _usage_row(
            resource_id="ebs-1",
            service="ebs",
            product_code="AmazonEC2",
            usage_type="EBS:VolumeUsage.gp3",
            quantity=Decimal("1"),
            od_rate=Decimal("0.08"),
            pricing_unit="GB-Mo",
            instance_type="",
            availability_zone=None,
            interval_idx=7,
        ),
    ]


def _precedence_ledger() -> CommitmentLedger:
    """Build two RIs and two Savings Plans for the precedence scenario."""
    zonal = _ri(
        commitment_id="ri-zonal",
        instance_type="m5.large",
        scope=RIScope.AVAILABILITY_ZONE,
        availability_zone="us-east-1a",
        count=1,
        effective_rate=Decimal("0.10"),
    )
    regional = _ri(
        commitment_id="ri-regional",
        instance_type="m5.xlarge",
        count=1,
        effective_rate=Decimal("0.20"),
    )
    instance_sp = _sp(
        commitment_id="sp-instance",
        offering_type=SavingsPlanOfferingType.EC2_INSTANCE,
        region="us-east-1",
        instance_type_family="c5",
        hourly_commitment=Decimal("0.20"),
        payment_option=PaymentOption.NO_UPFRONT,
    )
    compute_sp = _sp(
        commitment_id="sp-compute",
        hourly_commitment=Decimal("0.30"),
        payment_option=PaymentOption.NO_UPFRONT,
    )
    # Deliberately inserted out of precedence order.
    return _ledger(compute_sp, instance_sp, regional, zonal)


def test_full_precedence_chain_in_one_hour() -> None:
    result = _allocate_one_hour(_precedence_rows(), _precedence_ledger())

    discounted = [row for row in result.allocated_rows if row.line_item_type == "DiscountedUsage"]
    covered = [
        row for row in result.allocated_rows if row.line_item_type == "SavingsPlanCoveredUsage"
    ]
    negations = [
        row for row in result.allocated_rows if row.line_item_type == "SavingsPlanNegation"
    ]
    uncovered = [row for row in result.allocated_rows if row.line_item_type == "Usage"]

    assert len(result.allocated_rows) == 12
    assert len(discounted) == 2
    assert len(covered) == 4
    assert len(negations) == 4
    assert len(uncovered) == 2

    assert [row.resource_id for row in discounted] == ["i-0001-zonal", "i-0002-regional"]
    assert [row.effective_cost for row in discounted] == [
        Decimal("0.10"),
        Decimal("0.20"),
    ]
    assert all(row.unblended_cost == ZERO for row in discounted)
    assert [row.resource_id for row in uncovered] == ["spot-1", "ebs-1"]

    covered_by_id = {row.resource_id: row for row in covered}
    assert set(covered_by_id) == {
        "i-0003-instance-sp",
        "fargate-1",
        "i-0004-compute-ec2",
        "lambda-1",
    }
    expected_covered: dict[str, tuple[Decimal, Decimal, Decimal, Decimal, str]] = {
        "i-0003-instance-sp": (
            Decimal("2"),
            Decimal("0.08"),
            Decimal("0.34"),
            Decimal("0.16"),
            "sp-instance",
        ),
        "fargate-1": (
            Decimal("5"),
            Decimal("0.02"),
            Decimal("0.2024"),
            Decimal("0.10"),
            "sp-compute",
        ),
        "i-0004-compute-ec2": (
            Decimal("1"),
            Decimal("0.10"),
            Decimal("0.19"),
            Decimal("0.10"),
            "sp-compute",
        ),
        "lambda-1": (
            Decimal("1000"),
            Decimal("0.00001"),
            Decimal("0.0166667"),
            Decimal("0.01"),
            "sp-compute",
        ),
    }
    for resource_id, (
        quantity,
        sp_rate,
        od_cost,
        effective,
        commitment_id,
    ) in expected_covered.items():
        row = covered_by_id[resource_id]
        assert row.quantity == quantity
        assert row.sp_rate == sp_rate
        assert row.public_on_demand_cost == od_cost
        assert row.effective_cost == effective
        assert row.commitment_id == commitment_id

    negations_by_id = {row.resource_id: row for row in negations}
    for resource_id, row in covered_by_id.items():
        negation = negations_by_id[resource_id]
        assert negation.quantity == row.quantity
        assert negation.unblended_cost == -row.unblended_cost
        assert negation.public_on_demand_cost == ZERO
        assert negation.effective_cost == ZERO

    summary = result.summary
    total_on_demand = Decimal("1.4550667")
    ri_covered = Decimal("0.576")
    sp_covered = Decimal("0.7490667")
    assert summary.total_on_demand_cost == total_on_demand
    assert summary.ri_covered_od_cost == ri_covered
    assert summary.sp_covered_od_cost == sp_covered
    assert summary.uncovered_od_cost == Decimal("0.13")
    assert summary.total_amortized_cost == Decimal("0.93")
    assert summary.total_billed_cost == Decimal("0.93")
    assert summary.commitment_savings == Decimal("0.5250667")
    assert summary.ri_utilization_pct == Decimal("100")
    assert summary.sp_utilization_pct == Decimal("74")
    assert summary.ri_coverage_pct == _pct(ri_covered, total_on_demand)
    assert summary.sp_coverage_pct == _pct(sp_covered, total_on_demand)

    assert [fee.unblended_cost for fee in result.sp_recurring_fee_rows] == [
        Decimal("0.20"),
        Decimal("0.30"),
    ]
    assert [fee.sp_used_commitment for fee in result.sp_recurring_fee_rows] == [
        Decimal("0.16"),
        Decimal("0.21"),
    ]


# ---------------------------------------------------------------------------
# Idle hours with active commitments
# ---------------------------------------------------------------------------


def _idle_ledger() -> CommitmentLedger:
    """Build two RIs and two plans active in the allocated hour."""
    return _ledger(
        _ri(
            commitment_id="ri-no-upfront",
            start_time=ANCHOR - timedelta(hours=5),
            effective_rate=Decimal("0.10"),
            payment_option=PaymentOption.NO_UPFRONT,
        ),
        _ri(
            commitment_id="ri-partial-upfront",
            start_time=ANCHOR,
            effective_rate=Decimal("0.10"),
            payment_option=PaymentOption.PARTIAL_UPFRONT,
        ),
        _sp(
            commitment_id="sp-no-upfront",
            start_time=ANCHOR - timedelta(hours=5),
            hourly_commitment=Decimal("0.25"),
            payment_option=PaymentOption.NO_UPFRONT,
        ),
        _sp(
            commitment_id="sp-all-upfront",
            start_time=ANCHOR,
            hourly_commitment=Decimal("0.10"),
            payment_option=PaymentOption.ALL_UPFRONT,
        ),
    )


def test_idle_hour_still_accrues_commitment_fees() -> None:
    result = _allocate_one_hour([], _idle_ledger())

    assert result.allocated_rows == []
    assert len(result.ri_tallies) == 2
    for tally in result.ri_tallies:
        assert tally.used_normalized_units == ZERO
        assert tally.unused_recurring_fee == tally.total_recurring_fee

    assert len(result.sp_recurring_fee_rows) == 2
    assert [fee.sp_used_commitment for fee in result.sp_recurring_fee_rows] == [ZERO, ZERO]
    assert [fee.unblended_cost for fee in result.sp_recurring_fee_rows] == [
        Decimal("0.25"),
        ZERO,
    ]

    assert len(result.upfront_fee_rows) == 2
    assert [fee.unblended_cost for fee in result.upfront_fee_rows] == [
        Decimal("0.05") * Decimal("8760"),
        Decimal("0.10") * Decimal("8760"),
    ]

    summary = result.summary
    assert summary.total_on_demand_cost == ZERO
    assert summary.total_amortized_cost == Decimal("0.55")
    assert summary.total_billed_cost == Decimal("1314.40")
    assert summary.commitment_savings == Decimal("-0.55")
    assert summary.commitment_savings < ZERO
    assert summary.ri_utilization_pct == ZERO
    assert summary.sp_utilization_pct == ZERO
    assert summary.ri_coverage_pct is None
    assert summary.sp_coverage_pct is None


def test_idle_hour_feeds_the_period_accumulator() -> None:
    accumulator = PeriodRIAccumulator(period_start=ANCHOR, period_end=ANCHOR + timedelta(days=1))

    window = _allocate_span(
        [],
        _idle_ledger(),
        hours=1,
        ri_accumulator=accumulator,
    )

    assert len(window.hour_summaries) == 1
    fee_rows = accumulator.finalize()
    assert len(fee_rows) == 2
    by_id = {fee.commitment_id: fee for fee in fee_rows}
    assert by_id["ri-no-upfront"].unblended_cost == Decimal("0.10")
    assert by_id["ri-no-upfront"].ri_amortized_upfront_fee_for_billing_period == ZERO
    assert by_id["ri-partial-upfront"].unblended_cost == Decimal("0.05")
    assert by_id["ri-partial-upfront"].ri_amortized_upfront_fee_for_billing_period == Decimal(
        "0.05"
    )
    assert by_id["ri-partial-upfront"].ri_upfront_value == Decimal("0.05") * Decimal("8760")


# ---------------------------------------------------------------------------
# Multi-hour and multi-month windows
# ---------------------------------------------------------------------------


def test_multi_month_window_partitions_rifee_by_period() -> None:
    ri = _ri(
        commitment_id="ri-boundary",
        count=1,
        effective_rate=Decimal("0.10"),
        start_time=datetime(2026, 1, 1, tzinfo=UTC),
        end_time=datetime(2026, 3, 1, tzinfo=UTC),
    )
    first_hour = datetime(2026, 1, 31, 22, tzinfo=UTC)
    rows = [
        _usage_row(
            usage_start=first_hour + timedelta(hours=index),
            resource_id=f"i-{index}",
            interval_idx=index,
        )
        for index in range(4)
    ]

    window = _allocate_span(
        rows,
        _ledger(ri),
        hours=4,
        window_start=first_hour,
    )

    january = PeriodRIAccumulator(
        period_start=datetime(2026, 1, 1, tzinfo=UTC),
        period_end=datetime(2026, 2, 1, tzinfo=UTC),
    )
    february = PeriodRIAccumulator(
        period_start=datetime(2026, 2, 1, tzinfo=UTC),
        period_end=datetime(2026, 3, 1, tzinfo=UTC),
    )
    for tally in window.ri_tallies:
        accumulator = january if tally.usage_start < february.period_start else february
        accumulator.record(ri, tally, total_upfront_per_unit=tally.total_upfront_per_unit)

    january_rows = january.finalize()
    february_rows = february.finalize()
    assert [fee.unblended_cost for fee in january_rows] == [Decimal("0.20")]
    assert [fee.unblended_cost for fee in february_rows] == [Decimal("0.20")]

    assert len(window.hour_summaries) == 4
    for summary in window.hour_summaries:
        assert summary.ri_utilization_pct == Decimal("100")

    assert _exact_sum(summary.total_billed_cost for summary in window.hour_summaries) == _exact_add(
        _exact_sum(row.unblended_cost for row in window.allocated_rows),
        _exact_sum(fee.unblended_cost for fee in window.sp_recurring_fee_rows),
        _exact_sum(fee.unblended_cost for fee in window.upfront_fee_rows),
        _exact_sum(fee.unblended_cost for fee in [*january_rows, *february_rows]),
    )


def test_post_expiration_hours_fall_back_to_on_demand() -> None:
    ri = _ri(
        commitment_id="ri-short",
        count=1,
        effective_rate=Decimal("0.10"),
        start_time=ANCHOR,
        end_time=ANCHOR + timedelta(hours=2),
    )
    rows = [
        _usage_row(
            usage_start=ANCHOR + timedelta(hours=index),
            resource_id=f"i-{index}",
            interval_idx=index,
        )
        for index in range(4)
    ]

    window = _allocate_span(rows, _ledger(ri), hours=4)

    by_hour = _group_by_hour(window.allocated_rows, lambda row: row.usage_start)
    for index in range(2):
        hour_rows = by_hour[ANCHOR + timedelta(hours=index)]
        assert [row.line_item_type for row in hour_rows] == ["DiscountedUsage"]
    for index in range(2, 4):
        hour_rows = by_hour[ANCHOR + timedelta(hours=index)]
        assert [row.line_item_type for row in hour_rows] == ["Usage"]

    assert len(window.hour_summaries) == 4
    for summary in window.hour_summaries[2:]:
        assert summary.commitment_savings == ZERO
        assert summary.ri_utilization_pct is None
        assert summary.sp_utilization_pct is None
        assert summary.ri_coverage_pct == ZERO
        assert summary.sp_coverage_pct == ZERO
        assert summary.total_on_demand_cost == Decimal("0.192")
        assert summary.total_amortized_cost == Decimal("0.192")
        assert summary.total_billed_cost == Decimal("0.192")


# ---------------------------------------------------------------------------
# Conservation identities
# ---------------------------------------------------------------------------


def _conservation_rows(hours: int = 3) -> list[HourlyUsageRow]:
    """Build mixed hourly rows (EC2, Fargate, Lambda, Spot, EBS)."""
    rows: list[HourlyUsageRow] = []
    for hour in range(hours):
        start = ANCHOR + timedelta(hours=hour)
        rows.extend(
            [
                _usage_row(
                    usage_start=start,
                    resource_id=f"i-{hour}",
                    interval_idx=hour,
                ),
                _usage_row(
                    usage_start=start,
                    resource_id=f"fargate-{hour}",
                    service="ecs",
                    product_code="AmazonECS",
                    usage_type="Fargate-vCPU-Hours:perCPU",
                    operation="RunTasks",
                    quantity=Decimal("2"),
                    od_rate=Decimal("0.04048"),
                    pricing_unit="vCPU-Hours",
                    instance_type="",
                    interval_idx=hour,
                ),
                _usage_row(
                    usage_start=start,
                    resource_id=f"lambda-{hour}",
                    service="lambda",
                    product_code="AWSLambda",
                    usage_type="Lambda-GB-Second",
                    operation="Invoke",
                    quantity=Decimal("100"),
                    od_rate=Decimal("0.0000166667"),
                    pricing_unit="GB-Seconds",
                    instance_type="",
                    interval_idx=hour,
                ),
                _usage_row(
                    usage_start=start,
                    resource_id=f"spot-{hour}",
                    quantity=Decimal("1"),
                    od_rate=Decimal("0.05"),
                    is_spot=True,
                    interval_idx=hour,
                ),
                _usage_row(
                    usage_start=start,
                    resource_id=f"ebs-{hour}",
                    service="ebs",
                    product_code="AmazonEC2",
                    usage_type="EBS:VolumeUsage.gp3",
                    quantity=Decimal("1"),
                    od_rate=Decimal("0.08"),
                    pricing_unit="GB-Mo",
                    instance_type="",
                    availability_zone=None,
                    interval_idx=hour,
                ),
            ]
        )
    return rows


def test_conservation_identities_across_all_hours() -> None:
    ledger = _ledger(
        _ri(
            commitment_id="ri-conserve",
            count=1,
            effective_rate=Decimal("0.10"),
            start_time=ANCHOR - timedelta(hours=1),
            end_time=ANCHOR + timedelta(days=1),
        ),
        _sp(
            commitment_id="sp-conserve",
            hourly_commitment=Decimal("0.50"),
            start_time=ANCHOR - timedelta(hours=1),
        ),
    )

    window = _allocate_span(_conservation_rows(), ledger, hours=3)

    allocated_by_hour = _group_by_hour(window.allocated_rows, lambda row: row.usage_start)
    tallies_by_hour = _group_by_hour(window.ri_tallies, lambda tally: tally.usage_start)
    sp_fees_by_hour = _group_by_hour(window.sp_recurring_fee_rows, lambda fee: fee.usage_start)
    upfront_by_hour = _group_by_hour(window.upfront_fee_rows, lambda fee: fee.usage_start)

    for summary in window.hour_summaries:
        hour = summary.usage_start
        assert summary.total_on_demand_cost == _exact_add(
            summary.ri_covered_od_cost,
            summary.sp_covered_od_cost,
            summary.uncovered_od_cost,
        )
        ri_fees = _exact_sum(
            tally.total_recurring_fee + tally.total_amortized_upfront_fee
            for tally in tallies_by_hour.get(hour, [])
        )
        sp_commitment = _exact_sum(
            fee.sp_total_commitment_to_date or ZERO for fee in sp_fees_by_hour.get(hour, [])
        )
        assert summary.total_amortized_cost == _exact_add(
            summary.uncovered_od_cost, ri_fees, sp_commitment
        )
        assert summary.commitment_savings == _exact_add(
            summary.total_on_demand_cost, -summary.total_amortized_cost
        )
        assert summary.total_billed_cost == _exact_add(
            _exact_sum(row.unblended_cost for row in allocated_by_hour.get(hour, [])),
            _exact_sum(fee.unblended_cost for fee in sp_fees_by_hour.get(hour, [])),
            _exact_sum(fee.unblended_cost for fee in upfront_by_hour.get(hour, [])),
            _exact_sum(tally.total_recurring_fee for tally in tallies_by_hour.get(hour, [])),
        )

    assert _exact_sum(summary.total_amortized_cost for summary in window.hour_summaries) == (
        _exact_add(
            _exact_sum(summary.uncovered_od_cost for summary in window.hour_summaries),
            _exact_sum(
                tally.total_recurring_fee + tally.total_amortized_upfront_fee
                for tally in window.ri_tallies
            ),
            _exact_sum(
                fee.sp_total_commitment_to_date or ZERO for fee in window.sp_recurring_fee_rows
            ),
        )
    )


def test_underutilized_ri_produces_negative_savings() -> None:
    ri = _ri(commitment_id="ri-unused", count=4, effective_rate=Decimal("0.10"))
    row = _usage_row(resource_id="i-single", od_rate=Decimal("0.192"))

    result = _allocate_one_hour([row], _ledger(ri))

    assert result.summary.commitment_savings == Decimal("-0.208")


def test_idle_savings_plan_produces_negative_savings() -> None:
    sp = _sp(
        commitment_id="sp-idle",
        hourly_commitment=Decimal("0.5"),
        payment_option=PaymentOption.NO_UPFRONT,
    )

    result = _allocate_one_hour([], _ledger(sp))

    assert result.summary.total_amortized_cost == Decimal("0.5")
    assert result.summary.commitment_savings == Decimal("-0.5")


# ---------------------------------------------------------------------------
# Input validation
# ---------------------------------------------------------------------------


def test_allocate_hour_rejects_non_forward_hours() -> None:
    ledger = CommitmentLedger()
    provider = _exploding_provider()

    with pytest.raises(ValueError):
        allocate_hour(
            [],
            ledger,
            hour_start=ANCHOR,
            hour_end=ANCHOR,
            payer_account_ids=PAYERS,
            pricing_provider=provider,
        )
    with pytest.raises(ValueError):
        allocate_hour(
            [],
            ledger,
            hour_start=ANCHOR,
            hour_end=ANCHOR - timedelta(hours=1),
            payer_account_ids=PAYERS,
            pricing_provider=provider,
        )


def test_allocate_window_rejects_a_backwards_window() -> None:
    with pytest.raises(ValueError):
        allocate_window(
            [],
            CommitmentLedger(),
            window_start=ANCHOR,
            window_end=ANCHOR - timedelta(hours=1),
            payer_account_ids=PAYERS,
            pricing_provider=_exploding_provider(),
        )


@pytest.mark.parametrize("active", [False, True])
def test_rows_outside_the_window_are_rejected(active: bool) -> None:
    ledger = (
        _ledger(
            _ri(
                commitment_id="ri-active",
                start_time=ANCHOR - timedelta(hours=1),
                end_time=ANCHOR + timedelta(hours=4),
            )
        )
        if active
        else CommitmentLedger()
    )
    provider = _exploding_provider()

    for usage_start in (ANCHOR - timedelta(hours=1), ANCHOR + timedelta(hours=2)):
        with pytest.raises(ValueError):
            allocate_window(
                [_usage_row(usage_start=usage_start)],
                ledger,
                window_start=ANCHOR,
                window_end=ANCHOR + timedelta(hours=2),
                payer_account_ids=PAYERS,
                pricing_provider=provider,
            )


# ---------------------------------------------------------------------------
# Determinism
# ---------------------------------------------------------------------------


def _determinism_rows() -> list[HourlyUsageRow]:
    """Build six mixed rows for the shuffled-input test."""
    return [
        _usage_row(resource_id="i-1", quantity=Decimal("1"), od_rate=Decimal("0.192")),
        _usage_row(
            resource_id="i-2",
            instance_type="c5.large",
            usage_type="BoxUsage:c5.large",
            quantity=Decimal("2"),
            od_rate=Decimal("0.17"),
        ),
        _usage_row(
            resource_id="i-3",
            service="ecs",
            product_code="AmazonECS",
            usage_type="Fargate-vCPU-Hours:perCPU",
            operation="RunTasks",
            quantity=Decimal("5"),
            od_rate=Decimal("0.04048"),
            pricing_unit="vCPU-Hours",
            instance_type="",
        ),
        _usage_row(
            resource_id="i-4",
            service="lambda",
            product_code="AWSLambda",
            usage_type="Lambda-GB-Second",
            operation="Invoke",
            quantity=Decimal("1000"),
            od_rate=Decimal("0.0000166667"),
            pricing_unit="GB-Seconds",
            instance_type="",
        ),
        _usage_row(resource_id="i-5", quantity=Decimal("1"), od_rate=Decimal("0.05"), is_spot=True),
        _usage_row(
            resource_id="i-6",
            service="ebs",
            product_code="AmazonEC2",
            usage_type="EBS:VolumeUsage.gp3",
            quantity=Decimal("1"),
            od_rate=Decimal("0.08"),
            pricing_unit="GB-Mo",
            instance_type="",
            availability_zone=None,
        ),
    ]


def _determinism_ledger() -> CommitmentLedger:
    """Build one RI and two plans for the shuffled-input test."""
    return _ledger(
        _ri(
            commitment_id="ri-shuffle",
            count=1,
            effective_rate=Decimal("0.10"),
            start_time=ANCHOR,
            end_time=ANCHOR + timedelta(days=1),
        ),
        _sp(
            commitment_id="sp-instance",
            offering_type=SavingsPlanOfferingType.EC2_INSTANCE,
            region="us-east-1",
            instance_type_family="c5",
            hourly_commitment=Decimal("0.20"),
        ),
        _sp(commitment_id="sp-compute", hourly_commitment=Decimal("0.30")),
    )


@pytest.mark.parametrize("seed", [0, 7, 42])
def test_allocation_is_invariant_under_shuffled_input(seed: int) -> None:
    rows = _determinism_rows()
    ledger = _determinism_ledger()
    baseline = _allocate_span(rows, ledger, hours=1)

    shuffled = list(rows)
    random.Random(seed).shuffle(shuffled)
    reordered = _allocate_span(shuffled, ledger, hours=1)

    assert reordered.hour_summaries == baseline.hour_summaries
    assert reordered.ri_tallies == baseline.ri_tallies
    assert reordered.sp_recurring_fee_rows == baseline.sp_recurring_fee_rows
    assert reordered.upfront_fee_rows == baseline.upfront_fee_rows
    assert _allocated_multiset(reordered.allocated_rows) == _allocated_multiset(
        baseline.allocated_rows
    )


# ---------------------------------------------------------------------------
# Hypothesis property
# ---------------------------------------------------------------------------

_QUANTITIES = (Decimal("0.5"), Decimal("1"), Decimal("2"))
_OD_RATES = (Decimal("0.192"), Decimal("0.384"), Decimal("0.05"))
_ROW_KINDS = ("ec2", "fargate", "lambda", "spot", "ebs")


def _palette_row(
    kind: str,
    *,
    usage_start: datetime,
    resource_id: str,
    quantity: Decimal,
    od_rate: Decimal,
) -> HourlyUsageRow:
    """Build one row of a named kind from the fixed property palette."""
    if kind == "ec2":
        return _usage_row(
            usage_start=usage_start,
            resource_id=resource_id,
            quantity=quantity,
            od_rate=od_rate,
        )
    if kind == "fargate":
        return _usage_row(
            usage_start=usage_start,
            resource_id=resource_id,
            service="ecs",
            product_code="AmazonECS",
            usage_type="Fargate-vCPU-Hours:perCPU",
            operation="RunTasks",
            quantity=quantity,
            od_rate=od_rate,
            pricing_unit="vCPU-Hours",
            instance_type="",
        )
    if kind == "lambda":
        return _usage_row(
            usage_start=usage_start,
            resource_id=resource_id,
            service="lambda",
            product_code="AWSLambda",
            usage_type="Lambda-GB-Second",
            operation="Invoke",
            quantity=quantity,
            od_rate=od_rate,
            pricing_unit="GB-Seconds",
            instance_type="",
        )
    if kind == "spot":
        return _usage_row(
            usage_start=usage_start,
            resource_id=resource_id,
            quantity=quantity,
            od_rate=od_rate,
            is_spot=True,
        )
    return _usage_row(
        usage_start=usage_start,
        resource_id=resource_id,
        service="ebs",
        product_code="AmazonEC2",
        usage_type="EBS:VolumeUsage.gp3",
        quantity=quantity,
        od_rate=od_rate,
        pricing_unit="GB-Mo",
        instance_type="",
        availability_zone=None,
    )


@st.composite
def _window_case(
    draw: st.DrawFn,
) -> tuple[list[HourlyUsageRow], CommitmentLedger, int]:
    """Draw 1-3 hours of palette rows plus one RI and one Compute plan."""
    hours = draw(st.integers(min_value=1, max_value=3))
    kinds = draw(st.lists(st.sampled_from(_ROW_KINDS), min_size=0, max_size=3))
    quantity = draw(st.sampled_from(_QUANTITIES))
    od_rate = draw(st.sampled_from(_OD_RATES))

    rows: list[HourlyUsageRow] = []
    for hour in range(hours):
        start = ANCHOR + timedelta(hours=hour)
        for index, kind in enumerate(kinds):
            rows.append(
                _palette_row(
                    kind,
                    usage_start=start,
                    resource_id=f"{kind}-{hour}-{index}",
                    quantity=quantity,
                    od_rate=od_rate,
                )
            )

    ledger = _ledger(
        _ri(
            commitment_id="ri-property",
            count=1,
            effective_rate=Decimal("0.10"),
            start_time=ANCHOR - timedelta(hours=1),
            end_time=ANCHOR + timedelta(days=1),
        ),
        _sp(
            commitment_id="sp-property",
            hourly_commitment=Decimal("0.30"),
            start_time=ANCHOR - timedelta(hours=1),
        ),
    )
    return rows, ledger, hours


@given(case=_window_case())
def test_property_summary_identities(
    case: tuple[list[HourlyUsageRow], CommitmentLedger, int],
) -> None:
    rows, ledger, hours = case

    window = _allocate_span(rows, ledger, hours=hours)

    allocated_by_hour = _group_by_hour(window.allocated_rows, lambda row: row.usage_start)
    tallies_by_hour = _group_by_hour(window.ri_tallies, lambda tally: tally.usage_start)
    sp_fees_by_hour = _group_by_hour(window.sp_recurring_fee_rows, lambda fee: fee.usage_start)
    upfront_by_hour = _group_by_hour(window.upfront_fee_rows, lambda fee: fee.usage_start)

    for summary in window.hour_summaries:
        hour = summary.usage_start
        assert summary.total_on_demand_cost == _exact_add(
            summary.ri_covered_od_cost,
            summary.sp_covered_od_cost,
            summary.uncovered_od_cost,
        )
        assert summary.commitment_savings == _exact_add(
            summary.total_on_demand_cost, -summary.total_amortized_cost
        )
        expected_billed = _exact_add(
            _exact_sum(row.unblended_cost for row in allocated_by_hour.get(hour, [])),
            _exact_sum(fee.unblended_cost for fee in sp_fees_by_hour.get(hour, [])),
            _exact_sum(fee.unblended_cost for fee in upfront_by_hour.get(hour, [])),
            _exact_sum(tally.total_recurring_fee for tally in tallies_by_hour.get(hour, [])),
        )
        assert summary.total_billed_cost == expected_billed
