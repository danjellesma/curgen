"""Tests for commitment pricing (WP-03).

Covers: lazy, filesystem-free provider construction; Reserved Instance rates
for every payment option from an injected table; EC2 Instance, Compute
(Fargate and Lambda) Savings Plan lookups; scenario rate overrides; missing-key
fallback recording and dedupe; Savings Plan plan-level fee splits; and the
Parquet round trip against a ``tmp_path`` artifact.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import curgen.commitments.pricing as commitments_pricing
from curgen.commitments import (
    CommitmentPricingProvider,
    CommitmentTerm,
    PaymentOption,
    ReservedInstanceCommitment,
    SavingsPlanCommitment,
    SavingsPlanOfferingType,
    get_sp_commitment_split,
    payment_option_split,
)

ANCHOR = datetime(2026, 1, 1, tzinfo=UTC)

#: The artifact's exact 18 columns, in schema order.
COLUMNS: tuple[str, ...] = (
    "commitment_family",
    "service",
    "region",
    "offering_type",
    "lease_contract_length",
    "purchase_option",
    "instance_type",
    "instance_family",
    "operating_system",
    "tenancy",
    "engine",
    "deployment_option",
    "usage_component",
    "pricing_unit",
    "upfront_fee",
    "recurring_hourly_rate",
    "effective_rate",
    "normalization_factor",
)

FLOAT_COLUMNS: frozenset[str] = frozenset(
    {"upfront_fee", "recurring_hourly_rate", "effective_rate", "normalization_factor"}
)

ZERO_FEES = (Decimal("0"), Decimal("0"), Decimal("0"))


def _row(**overrides: object) -> dict[str, object]:
    """Build one all-NULL artifact row, with one-line overrides."""
    values: dict[str, object] = dict.fromkeys(COLUMNS)
    values.update(overrides)
    return values


def _commitments_table(rows: list[dict[str, object]]) -> pa.Table:
    """Build a Parquet-shaped table with the artifact's exact Arrow types."""
    return pa.table(
        {name: [row.get(name) for row in rows] for name in COLUMNS},
        schema=pa.schema(
            [(name, pa.float64() if name in FLOAT_COLUMNS else pa.string()) for name in COLUMNS]
        ),
    )


def _ec2_ri_row(
    payment_option: PaymentOption,
    *,
    upfront: float,
    recurring: float,
    **overrides: object,
) -> dict[str, object]:
    """Build one published EC2 Reserved Instance row."""
    return _row(
        commitment_family="reserved_instance",
        service="ec2",
        region="us-east-1",
        offering_type="standard",
        lease_contract_length="1yr",
        purchase_option=payment_option.value,
        instance_type="m5.large",
        instance_family="m5",
        operating_system="Linux",
        tenancy="Shared",
        usage_component="instance",
        pricing_unit="Hrs",
        upfront_fee=upfront,
        recurring_hourly_rate=recurring,
        effective_rate=0.15,
        normalization_factor=8.0,
        **overrides,
    )


def _ec2_sp_row(**overrides: object) -> dict[str, object]:
    """Build one published EC2 Instance Savings Plan row."""
    return _row(
        commitment_family="savings_plan",
        service="ec2",
        region="us-east-1",
        offering_type="EC2InstanceSavingsPlans",
        lease_contract_length="1yr",
        purchase_option="No Upfront",
        instance_type="m5.large",
        instance_family="m5",
        operating_system="Linux",
        tenancy="Shared",
        usage_component="instance",
        pricing_unit="Hrs",
        effective_rate=0.11,
        normalization_factor=8.0,
        **overrides,
    )


def _compute_sp_row(
    *,
    service: str,
    usage_component: str,
    pricing_unit: str,
    effective_rate: float,
    **overrides: object,
) -> dict[str, object]:
    """Build one published Compute Savings Plan row (no instance attributes)."""
    return _row(
        commitment_family="savings_plan",
        service=service,
        region="us-east-1",
        offering_type="ComputeSavingsPlans",
        lease_contract_length="1yr",
        purchase_option="No Upfront",
        usage_component=usage_component,
        pricing_unit=pricing_unit,
        effective_rate=effective_rate,
        **overrides,
    )


def _make_ri(**overrides: object) -> ReservedInstanceCommitment:
    """Build a valid regional EC2 Reserved Instance, with one-line overrides."""
    values: dict[str, object] = {
        "commitment_id": "ri-0000000000000001",
        "arn": "arn:aws:ec2:us-east-1:123456789012:reserved-instances/ri-0000000000000001",
        "subscription_id": "1234567890",
        "owner_account_id": "123456789012",
        "service": "ec2",
        "region": "us-east-1",
        "instance_type": "m5.large",
        "count": 1,
        "start_time": ANCHOR,
        "end_time": ANCHOR + timedelta(hours=24),
    }
    values.update(overrides)
    return ReservedInstanceCommitment(**values)


def _make_sp(**overrides: object) -> SavingsPlanCommitment:
    """Build a valid Compute Savings Plan, with one-line overrides."""
    values: dict[str, object] = {
        "commitment_id": "sp-00000000-0000-0000-0000-000000000001",
        "arn": "arn:aws:savingsplans::123456789012:savingsplan/sp-00000000-0000-0000-0000-000000000001",
        "owner_account_id": "123456789012",
        "offering_type": SavingsPlanOfferingType.COMPUTE,
        "hourly_commitment": Decimal("1"),
        "start_time": ANCHOR,
        "end_time": ANCHOR + timedelta(hours=24),
    }
    values.update(overrides)
    return SavingsPlanCommitment(**values)


def test_construction_never_reads_and_missing_path_skips_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[object] = []

    def _explode(path: object, *_args: object, **_kwargs: object) -> pa.Table:
        calls.append(path)
        raise AssertionError(f"unexpected Parquet read of {path}")

    monkeypatch.setattr(commitments_pricing.pq, "read_table", _explode)

    provider = CommitmentPricingProvider(parquet_path=tmp_path / "missing.parquet")
    assert provider.fallbacks == []

    rates = provider.get_ri_rates(_make_ri(), od_rate=Decimal("0.2"))

    assert calls == []
    assert rates.effective_rate == Decimal("0.2")
    assert provider.fallback_count == 1


def test_parquet_is_read_once_on_first_lookup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    table = _commitments_table([_ec2_ri_row(PaymentOption.NO_UPFRONT, upfront=0.0, recurring=0.15)])
    path = tmp_path / "aws_commitments.parquet"
    path.write_bytes(b"placeholder")
    calls: list[object] = []

    def _read(path: object, *_args: object, **_kwargs: object) -> pa.Table:
        calls.append(path)
        return table

    monkeypatch.setattr(commitments_pricing.pq, "read_table", _read)

    provider = CommitmentPricingProvider(parquet_path=path)
    assert calls == []

    provider.get_ri_rates(_make_ri(), od_rate=Decimal("0.192"))
    assert len(calls) == 1

    provider.get_ri_rates(_make_ri(), od_rate=Decimal("0.192"))
    assert len(calls) == 1


@pytest.mark.parametrize(
    (
        "payment_option",
        "upfront",
        "recurring",
        "expected_amortization",
        "expected_recurring",
        "expected_total",
    ),
    [
        pytest.param(
            PaymentOption.ALL_UPFRONT,
            876.0,
            0.0,
            Decimal("876") / Decimal("8760"),
            Decimal("0"),
            Decimal("876"),
            id="all-upfront",
        ),
        pytest.param(
            PaymentOption.PARTIAL_UPFRONT,
            438.0,
            0.075,
            Decimal("438") / Decimal("8760"),
            Decimal("0.075"),
            Decimal("438"),
            id="partial-upfront",
        ),
        pytest.param(
            PaymentOption.NO_UPFRONT,
            0.0,
            0.15,
            Decimal("0"),
            Decimal("0.15"),
            Decimal("0"),
            id="no-upfront",
        ),
    ],
)
def test_ec2_ri_rates_from_injected_table(
    payment_option: PaymentOption,
    upfront: float,
    recurring: float,
    expected_amortization: Decimal,
    expected_recurring: Decimal,
    expected_total: Decimal,
) -> None:
    table = _commitments_table([_ec2_ri_row(payment_option, upfront=upfront, recurring=recurring)])
    provider = CommitmentPricingProvider(table=table)
    ri = _make_ri(payment_option=payment_option)
    od_rate = Decimal("0.192")

    rates = provider.get_ri_rates(ri, od_rate=od_rate)

    assert rates.effective_rate == Decimal("0.15")
    assert rates.total_upfront == expected_total
    assert rates.hourly_upfront_amortization == expected_amortization
    assert rates.hourly_recurring_fee == expected_recurring
    assert rates.discount_pct == (od_rate - Decimal("0.15")) / od_rate * Decimal("100")
    assert rates.discount_pct == Decimal("21.875")
    assert rates.normalization_factor == Decimal("8.0")
    assert provider.fallbacks == []


def test_ec2_ri_rows_for_all_payment_options_coexist() -> None:
    table = _commitments_table(
        [
            _ec2_ri_row(PaymentOption.ALL_UPFRONT, upfront=876.0, recurring=0.0),
            _ec2_ri_row(PaymentOption.PARTIAL_UPFRONT, upfront=438.0, recurring=0.075),
            _ec2_ri_row(PaymentOption.NO_UPFRONT, upfront=0.0, recurring=0.15),
        ]
    )
    provider = CommitmentPricingProvider(table=table)

    expected_recurring = {
        PaymentOption.ALL_UPFRONT: Decimal("0"),
        PaymentOption.PARTIAL_UPFRONT: Decimal("0.075"),
        PaymentOption.NO_UPFRONT: Decimal("0.15"),
    }
    for payment_option, recurring in expected_recurring.items():
        rates = provider.get_ri_rates(
            _make_ri(payment_option=payment_option), od_rate=Decimal("0.192")
        )
        assert rates.effective_rate == Decimal("0.15")
        assert rates.hourly_recurring_fee == recurring

    assert provider.fallbacks == []


def test_ec2_instance_sp_rate_has_no_plan_level_fees() -> None:
    table = _commitments_table([_ec2_sp_row()])
    provider = CommitmentPricingProvider(table=table)
    sp = _make_sp(
        offering_type=SavingsPlanOfferingType.EC2_INSTANCE,
        region="us-east-1",
        instance_type_family="m5",
    )
    od_rate = Decimal("0.192")

    rates = provider.get_sp_rate(
        sp,
        service="ec2",
        region="us-east-1",
        usage_component="instance",
        od_rate=od_rate,
        instance_type="m5.large",
        operating_system="Linux",
        tenancy="Shared",
    )

    assert rates.effective_rate == Decimal("0.11")
    assert rates.hourly_upfront_amortization == Decimal("0")
    assert rates.hourly_recurring_fee == Decimal("0")
    assert rates.total_upfront == Decimal("0")
    assert rates.discount_pct == (od_rate - Decimal("0.11")) / od_rate * Decimal("100")
    assert rates.normalization_factor == Decimal("8.0")
    assert provider.fallbacks == []
    # Plan-level cash fees come from the hourly commitment, not this lookup.
    assert get_sp_commitment_split(sp).total_upfront == Decimal("0")


def test_compute_fargate_rows_ignore_instance_attributes() -> None:
    table = _commitments_table(
        [
            _compute_sp_row(
                service="ecs",
                usage_component="fargate_vcpu",
                pricing_unit="vCPU-Hours",
                effective_rate=0.03,
            )
        ]
    )
    provider = CommitmentPricingProvider(table=table)
    sp = _make_sp()

    rates = provider.get_sp_rate(
        sp,
        service="ecs",
        region="us-east-1",
        usage_component="fargate_vcpu",
        od_rate=Decimal("0.04"),
        instance_type="m5.large",
        operating_system="Linux",
        tenancy="Shared",
    )

    assert rates.effective_rate == Decimal("0.03")
    assert rates.normalization_factor is None
    assert provider.fallbacks == []

    memory = provider.get_sp_rate(
        sp,
        service="ecs",
        region="us-east-1",
        usage_component="fargate_memory",
        od_rate=Decimal("0.004"),
    )

    assert memory.effective_rate == Decimal("0.004")
    assert provider.fallback_count == 1
    service, region, key = provider.fallbacks[0]
    assert (service, region) == ("ecs", "us-east-1")
    assert key.startswith("savings_plan|ComputeSavingsPlans|")
    assert key.endswith("fargate_memory")


def test_compute_lambda_rows_resolve_per_usage_component() -> None:
    table = _commitments_table(
        [
            _compute_sp_row(
                service="lambda",
                usage_component="lambda_duration",
                pricing_unit="GB-Seconds",
                effective_rate=0.0000133334,
            )
        ]
    )
    provider = CommitmentPricingProvider(table=table)
    sp = _make_sp()

    rates = provider.get_sp_rate(
        sp,
        service="lambda",
        region="us-east-1",
        usage_component="lambda_duration",
        od_rate=Decimal("0.0000166667"),
    )

    assert rates.effective_rate == Decimal("0.0000133334")
    assert provider.fallbacks == []

    request_rates = provider.get_sp_rate(
        sp,
        service="lambda",
        region="us-east-1",
        usage_component="lambda_request",
        od_rate=Decimal("0.0000002"),
    )

    assert request_rates.effective_rate == Decimal("0.0000002")
    assert provider.fallback_count == 1
    assert provider.fallbacks[0][2].startswith("savings_plan|ComputeSavingsPlans|")


def test_ri_discount_rate_override(tmp_path: Path) -> None:
    provider = CommitmentPricingProvider(parquet_path=tmp_path / "missing.parquet")
    ri = _make_ri(
        discount_rate=Decimal("0.3"),
        payment_option=PaymentOption.ALL_UPFRONT,
    )

    rates = provider.get_ri_rates(ri, od_rate=Decimal("0.20"))

    assert rates.effective_rate == Decimal("0.14")
    assert rates.hourly_upfront_amortization == Decimal("0.14")
    assert rates.hourly_recurring_fee == Decimal("0")
    assert rates.total_upfront == Decimal("0.14") * Decimal("8760")
    assert provider.fallbacks == []


def test_ri_effective_rate_override(tmp_path: Path) -> None:
    provider = CommitmentPricingProvider(parquet_path=tmp_path / "missing.parquet")
    ri = _make_ri(effective_rate=Decimal("0.05"))

    rates = provider.get_ri_rates(ri, od_rate=Decimal("0.20"))

    assert rates.effective_rate == Decimal("0.05")
    assert rates.discount_pct == Decimal("75")
    assert rates.hourly_upfront_amortization == Decimal("0")
    assert rates.hourly_recurring_fee == Decimal("0.05")
    assert provider.fallbacks == []


def test_sp_effective_rate_override(tmp_path: Path) -> None:
    provider = CommitmentPricingProvider(parquet_path=tmp_path / "missing.parquet")
    sp = _make_sp(effective_rate=Decimal("0.05"))

    rates = provider.get_sp_rate(
        sp,
        service="ec2",
        region="us-east-1",
        usage_component="instance",
        od_rate=Decimal("0.20"),
    )

    assert rates.effective_rate == Decimal("0.05")
    assert rates.discount_pct == Decimal("75")
    assert (
        rates.hourly_upfront_amortization,
        rates.hourly_recurring_fee,
        rates.total_upfront,
    ) == ZERO_FEES
    assert rates.normalization_factor is None
    assert provider.fallbacks == []


def test_sp_discount_rate_override(tmp_path: Path) -> None:
    provider = CommitmentPricingProvider(parquet_path=tmp_path / "missing.parquet")
    sp = _make_sp(discount_rate=Decimal("0.3"))

    rates = provider.get_sp_rate(
        sp,
        service="ec2",
        region="us-east-1",
        usage_component="instance",
        od_rate=Decimal("0.20"),
    )

    assert rates.effective_rate == Decimal("0.14")
    assert rates.discount_pct == Decimal("30")
    assert (
        rates.hourly_upfront_amortization,
        rates.hourly_recurring_fee,
        rates.total_upfront,
    ) == ZERO_FEES


def test_missing_ri_key_falls_back_to_on_demand() -> None:
    table = _commitments_table([_ec2_ri_row(PaymentOption.NO_UPFRONT, upfront=0.0, recurring=0.15)])
    provider = CommitmentPricingProvider(table=table)
    ri = _make_ri(instance_type="m5.16xlarge")
    od_rate = Decimal("0.2")
    expected_fallback = (
        "ec2",
        "us-east-1",
        "reserved_instance|standard|1yr|No Upfront|m5.16xlarge|Linux|Shared|||instance",
    )

    rates = provider.get_ri_rates(ri, od_rate=od_rate)

    assert rates.effective_rate == od_rate
    assert rates.discount_pct == Decimal("0")
    assert rates.hourly_upfront_amortization == Decimal("0")
    assert rates.hourly_recurring_fee == od_rate
    assert rates.total_upfront == Decimal("0")
    assert provider.fallbacks == [expected_fallback]

    provider.get_ri_rates(ri, od_rate=od_rate)

    assert provider.fallbacks == [expected_fallback]
    assert provider.fallback_count == 1


def test_missing_sp_key_falls_back_to_on_demand() -> None:
    table = _commitments_table(
        [
            _compute_sp_row(
                service="ecs",
                usage_component="fargate_vcpu",
                pricing_unit="vCPU-Hours",
                effective_rate=0.03,
            )
        ]
    )
    provider = CommitmentPricingProvider(table=table)
    sp = _make_sp()
    od_rate = Decimal("0.004")

    rates = provider.get_sp_rate(
        sp,
        service="ecs",
        region="us-east-1",
        usage_component="fargate_memory",
        od_rate=od_rate,
    )

    assert rates.effective_rate == od_rate
    assert rates.discount_pct == Decimal("0")
    assert (
        rates.hourly_upfront_amortization,
        rates.hourly_recurring_fee,
        rates.total_upfront,
    ) == ZERO_FEES
    assert rates.normalization_factor is None
    assert provider.fallback_count == 1
    assert provider.fallbacks[0][2].startswith("savings_plan|ComputeSavingsPlans|")


@pytest.mark.parametrize(
    ("payment_option", "expected_upfront", "expected_recurring", "expected_total"),
    [
        (PaymentOption.ALL_UPFRONT, Decimal("1"), Decimal("0"), Decimal("8760")),
        (PaymentOption.PARTIAL_UPFRONT, Decimal("0.5"), Decimal("0.5"), Decimal("4380")),
        (PaymentOption.NO_UPFRONT, Decimal("0"), Decimal("1"), Decimal("0")),
    ],
)
def test_get_sp_commitment_split(
    payment_option: PaymentOption,
    expected_upfront: Decimal,
    expected_recurring: Decimal,
    expected_total: Decimal,
) -> None:
    sp = _make_sp(payment_option=payment_option, hourly_commitment=Decimal("1"))

    split = get_sp_commitment_split(sp)

    assert split.hourly_commitment == Decimal("1")
    assert split.hourly_upfront_amortization == expected_upfront
    assert split.hourly_recurring_fee == expected_recurring
    assert split.total_upfront == expected_total


def test_get_sp_commitment_split_three_year_partial() -> None:
    sp = _make_sp(
        payment_option=PaymentOption.PARTIAL_UPFRONT,
        term=CommitmentTerm.THREE_YEAR,
        hourly_commitment=Decimal("1"),
    )

    split = get_sp_commitment_split(sp)

    assert split.total_upfront == Decimal("0.5") * Decimal("26280")


def test_payment_option_split_all_upfront_is_exact() -> None:
    upfront, recurring, total = payment_option_split(
        Decimal("0.1"), CommitmentTerm.ONE_YEAR, PaymentOption.ALL_UPFRONT
    )

    assert upfront == Decimal("0.1")
    assert recurring == Decimal("0")
    assert total == Decimal("876")


def test_parquet_round_trip_matches_injected_table(tmp_path: Path) -> None:
    rows = [_ec2_ri_row(PaymentOption.NO_UPFRONT, upfront=0.0, recurring=0.15)]
    path = tmp_path / "aws_commitments.parquet"
    pq.write_table(_commitments_table(rows), path, compression="zstd")

    provider = CommitmentPricingProvider(parquet_path=path)
    ri = _make_ri()
    od_rate = Decimal("0.192")

    rates = provider.get_ri_rates(ri, od_rate=od_rate)
    injected = CommitmentPricingProvider(table=_commitments_table(rows))
    injected_rates = injected.get_ri_rates(ri, od_rate=od_rate)

    assert rates == injected_rates
    assert rates.effective_rate == Decimal("0.15")
    assert rates.hourly_recurring_fee == Decimal("0.15")
    assert rates.normalization_factor == Decimal("8.0")
    assert provider.fallbacks == []

    sp_rates = provider.get_sp_rate(
        _make_sp(),
        service="ec2",
        region="us-east-1",
        usage_component="instance",
        od_rate=Decimal("0.2"),
    )

    assert sp_rates.effective_rate == Decimal("0.2")
    assert provider.fallback_count == 1
    assert provider.fallbacks[0][2].startswith("savings_plan|")


def test_ec2_compute_sp_uses_instance_type_os_and_tenancy() -> None:
    row = {
        **_ec2_sp_row(),
        "offering_type": SavingsPlanOfferingType.COMPUTE.value,
        "effective_rate": 0.132,
    }
    provider = CommitmentPricingProvider(table=_commitments_table([row]))
    sp = _make_sp(offering_type=SavingsPlanOfferingType.COMPUTE)

    rates = provider.get_sp_rate(
        sp,
        service="ec2",
        region="us-east-1",
        usage_component="instance",
        od_rate=Decimal("0.192"),
        instance_type="m5.large",
        operating_system="Linux",
        tenancy="Shared",
    )

    assert rates.effective_rate == Decimal("0.132")
    assert rates.normalization_factor == Decimal("8.0")
    assert provider.fallbacks == []


def test_overrides_skip_parquet_disk_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "aws_commitments.parquet"
    path.write_bytes(b"placeholder")
    calls: list[object] = []

    def _read(file_path: object, *_args: object, **_kwargs: object) -> pa.Table:
        calls.append(file_path)
        raise AssertionError("overrides must not read Parquet from disk")

    monkeypatch.setattr(commitments_pricing.pq, "read_table", _read)

    provider = CommitmentPricingProvider(parquet_path=path)
    ri_rates = provider.get_ri_rates(
        _make_ri(discount_rate=Decimal("0.25")), od_rate=Decimal("0.20")
    )
    sp_rates = provider.get_sp_rate(
        _make_sp(effective_rate=Decimal("0.14")),
        service="ec2",
        region="us-east-1",
        usage_component="instance",
        od_rate=Decimal("0.20"),
        instance_type="m5.large",
    )

    assert calls == []
    assert ri_rates.effective_rate == Decimal("0.15")
    assert sp_rates.effective_rate == Decimal("0.14")
