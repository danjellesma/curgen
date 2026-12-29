"""Tests for the EC2 Reserved Instance hourly allocator.

Covers the pure per-hour allocator and the billing-period ``RIFee``
accumulator: the empty-RI fast path, regional size flexibility with exact
fractional splits, zonal strict matching and precedence, non-size-flexible
(Windows / Dedicated) matching, cross-account payer sharing and isolation,
one-time ``Fee`` rows on the purchase hour, and the monthly ``RIFee`` totals.

Hypothesis properties assert the two things the allocator exists to guarantee:
quantities and money are conserved exactly across the allocation boundary, and
the result does not depend on the order the usage rows arrive in.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from random import Random
from typing import Any

import pyarrow as pa
import pytest
from hypothesis import given
from hypothesis import strategies as st

from curgen.commitments import (
    CommitmentPricingProvider,
    PaymentOption,
    ReservedInstanceCommitment,
    RIScope,
)
from curgen.commitments.records import AllocatedUsageRow, HourlyUsageRow
from curgen.commitments.ri_allocator import (
    PeriodRIAccumulator,
    RIHourAllocationResult,
    allocate_ris_for_hour,
    ri_covers_row,
)
from tests._hypothesis_profiles import load_ci_profile

load_ci_profile()

ANCHOR = datetime(2026, 3, 1, tzinfo=UTC)
HOUR_END = ANCHOR + timedelta(hours=1)

OWNER = "111122223333"
LINKED = "444455556666"
PAYER = "999988887777"
OTHER_PAYER = "777766665555"

ZERO = Decimal("0")

#: A path that never exists, so a provider falls back without touching the real
#: pricing artifact. Every RI built below either carries a rate override or
#: reads an injected table.
_MISSING_RATES = Path("/nonexistent/commitments")

#: The artifact's exact 18 columns, in schema order.
_ARTIFACT_COLUMNS: tuple[str, ...] = (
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

_FLOAT_COLUMNS = frozenset(
    {"upfront_fee", "recurring_hourly_rate", "effective_rate", "normalization_factor"}
)


def _provider() -> CommitmentPricingProvider:
    """Build a provider that never reads the bundled pricing artifact."""
    return CommitmentPricingProvider(rates_dir=_MISSING_RATES)


def _artifact_table(rows: list[dict[str, object]]) -> pa.Table:
    """Build a Parquet-shaped table with the artifact's exact Arrow types."""
    return pa.table(
        {name: [row.get(name) for row in rows] for name in _ARTIFACT_COLUMNS},
        schema=pa.schema(
            [
                (name, pa.float64() if name in _FLOAT_COLUMNS else pa.string())
                for name in _ARTIFACT_COLUMNS
            ]
        ),
    )


def _artifact_ri_row(**overrides: object) -> dict[str, object]:
    """Build one published EC2 Reserved Instance artifact row."""
    values: dict[str, object] = dict.fromkeys(_ARTIFACT_COLUMNS)
    values.update(
        commitment_family="reserved_instance",
        service="ec2",
        region="us-east-1",
        offering_type="standard",
        lease_contract_length="1yr",
        purchase_option="No Upfront",
        instance_type="m5.large",
        instance_family="m5",
        operating_system="Linux",
        tenancy="Shared",
        usage_component="instance",
        pricing_unit="Hrs",
        upfront_fee=0.0,
        recurring_hourly_rate=0.15,
        effective_rate=0.15,
        normalization_factor=4.0,
    )
    values.update(overrides)
    return values


def _row(
    *,
    resource_id: str = "i-0001",
    instance_type: str = "m5.large",
    quantity: str = "1",
    od_rate: str = "0.192",
    account_id: str = OWNER,
    availability_zone: str | None = "us-east-1a",
    region: str = "us-east-1",
    operating_system: str = "Linux",
    tenancy: str = "Shared",
    usage_type: str | None = None,
    product_code: str = "AmazonEC2",
    is_spot: bool = False,
    interval_idx: int = 0,
    usage_start: datetime = ANCHOR,
) -> HourlyUsageRow:
    """Build one hourly EC2 usage row, with one-line overrides."""
    return HourlyUsageRow(
        usage_start=usage_start,
        usage_end=usage_start + timedelta(hours=1),
        resource_id=resource_id,
        account_id=account_id,
        region=region,
        availability_zone=availability_zone,
        service="ec2",
        product_code=product_code,
        usage_type=usage_type if usage_type is not None else f"BoxUsage:{instance_type}",
        operation="RunInstances",
        quantity=Decimal(quantity),
        od_rate=Decimal(od_rate),
        pricing_unit="Hrs",
        instance_type=instance_type,
        operating_system=operating_system,
        tenancy=tenancy,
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
        "effective_rate": Decimal("0.1"),
    }
    values.update(overrides)
    if overrides.get("discount_rate") is not None:
        # discount_rate and effective_rate are mutually exclusive on the model.
        values.pop("effective_rate", None)
    return ReservedInstanceCommitment(**values)


def _zonal_ri(**overrides: object) -> ReservedInstanceCommitment:
    """Build a valid zonal EC2 Reserved Instance, with one-line overrides."""
    values: dict[str, object] = {
        "scope": RIScope.AVAILABILITY_ZONE,
        "availability_zone": "us-east-1a",
    }
    values.update(overrides)
    return _ri(**values)


def _allocate(
    rows: list[HourlyUsageRow],
    ris: list[ReservedInstanceCommitment],
    *,
    hour_start: datetime = ANCHOR,
    hour_end: datetime = HOUR_END,
    payer_account_ids: dict[str, str] | None = None,
    pricing_provider: CommitmentPricingProvider | None = None,
    ri_od_rates: dict[str, Decimal] | None = None,
) -> RIHourAllocationResult:
    """Run the allocator with test defaults."""
    return allocate_ris_for_hour(
        rows,
        ris,
        hour_start=hour_start,
        hour_end=hour_end,
        payer_account_ids=payer_account_ids if payer_account_ids is not None else {},
        pricing_provider=pricing_provider if pricing_provider is not None else _provider(),
        ri_od_rates=ri_od_rates,
    )


# --------------------------------------------------------------------------- #
# Fast path
# --------------------------------------------------------------------------- #


def test_empty_active_ris_returns_rows_untouched() -> None:
    rows = [_row(resource_id="i-1"), _row(resource_id="i-2", instance_type="m5.xlarge")]

    result = allocate_ris_for_hour(
        rows,
        [],
        hour_start=ANCHOR,
        hour_end=HOUR_END,
        payer_account_ids={},
        pricing_provider=_provider(),
    )

    assert result.allocated_rows == []
    assert result.upfront_fee_rows == []
    assert result.ri_tallies == []
    assert result.remaining_uncovered == rows
    assert result.remaining_uncovered[0] is rows[0]


# --------------------------------------------------------------------------- #
# Size flexibility
# --------------------------------------------------------------------------- #


def test_two_large_reservations_cover_one_xlarge() -> None:
    ri = _ri(count=2, effective_rate=Decimal("0.1"))

    result = _allocate([_row(instance_type="m5.xlarge", od_rate="0.384")], [ri])

    assert len(result.allocated_rows) == 1
    covered = result.allocated_rows[0]
    assert covered.line_item_type == "DiscountedUsage"
    assert covered.pricing_term == "Reserved"
    assert covered.quantity == Decimal("1")
    assert covered.unblended_rate == ZERO
    assert covered.unblended_cost == ZERO
    assert covered.public_on_demand_rate == Decimal("0.384")
    assert covered.public_on_demand_cost == Decimal("0.384")
    assert covered.effective_cost == Decimal("0.2")
    assert covered.normalization_factor == Decimal("8")
    assert covered.normalized_usage_amount == Decimal("8")
    assert covered.commitment_id == ri.commitment_id
    assert covered.commitment_arn == ri.arn
    assert covered.commitment_family == "reserved_instance"
    assert covered.subscription_id == ri.subscription_id
    assert covered.offering_class == "standard"
    assert covered.lease_contract_length == "1yr"
    assert covered.purchase_option == "No Upfront"
    assert covered.commitment_start_time == ri.start_time
    assert covered.commitment_end_time == ri.end_time
    assert covered.commitment_region == "us-east-1"
    assert covered.commitment_availability_zone is None
    assert covered.commitment_instance_family == "m5"
    assert covered.ri_recurring_fee_for_usage == Decimal("0.2")
    assert covered.ri_amortized_upfront_cost_for_usage == ZERO
    assert result.remaining_uncovered == []

    tally = result.ri_tallies[0]
    assert tally.reserved_units == Decimal("2")
    assert tally.reserved_normalized_units == Decimal("8")
    assert tally.used_normalized_units == Decimal("8")
    assert tally.unused_normalized_units == ZERO
    assert tally.unused_units == ZERO
    assert tally.total_recurring_fee == Decimal("0.2")
    assert tally.used_recurring_fee == Decimal("0.2")
    assert tally.unused_recurring_fee == ZERO


def test_xlarge_reservation_leaves_half_a_large_uncovered() -> None:
    # One m5.xlarge reservation is 8 normalized units; the hour needs 12
    # (4 for m5.large + 8 for m5.xlarge). The m5.large row sorts first, so it is
    # covered whole and the m5.xlarge row is split 0.5 / 0.5.
    ri = _ri(instance_type="m5.xlarge", effective_rate=Decimal("0.1"))
    rows = [
        _row(resource_id="i-0001", instance_type="m5.large", od_rate="0.192", interval_idx=0),
        _row(resource_id="i-0002", instance_type="m5.xlarge", od_rate="0.384", interval_idx=1),
    ]

    result = _allocate(rows, [ri])

    assert [covered.quantity for covered in result.allocated_rows] == [
        Decimal("1"),
        Decimal("0.5"),
    ]
    assert [covered.instance_type for covered in result.allocated_rows] == [
        "m5.large",
        "m5.xlarge",
    ]
    assert [covered.normalized_usage_amount for covered in result.allocated_rows] == [
        Decimal("4"),
        Decimal("4"),
    ]
    # 0.0125 per normalized unit: 4 units then the exact remainder of the total.
    assert [covered.effective_cost for covered in result.allocated_rows] == [
        Decimal("0.05"),
        Decimal("0.05"),
    ]
    assert result.allocated_rows[1].public_on_demand_cost == Decimal("0.192")

    assert len(result.remaining_uncovered) == 1
    remainder = result.remaining_uncovered[0]
    assert remainder.resource_id == "i-0002"
    assert remainder.instance_type == "m5.xlarge"
    assert remainder.quantity == Decimal("0.5")
    assert remainder.usage_type == "BoxUsage:m5.xlarge"
    assert remainder.interval_idx == 1

    tally = result.ri_tallies[0]
    assert tally.used_normalized_units == Decimal("8")
    assert tally.unused_normalized_units == ZERO
    assert (
        sum((covered.effective_cost for covered in result.allocated_rows), start=ZERO)
        == tally.total_recurring_fee
    )


def test_partial_utilization_reports_unused_units() -> None:
    ri = _ri(count=2, effective_rate=Decimal("0.1"))

    result = _allocate([_row(instance_type="m5.large", od_rate="0.192")], [ri])

    tally = result.ri_tallies[0]
    assert tally.reserved_normalized_units == Decimal("8")
    assert tally.used_normalized_units == Decimal("4")
    assert tally.unused_normalized_units == Decimal("4")
    # Unused quantity is expressed in reservations of the RI's own size.
    assert tally.unused_units == Decimal("1")
    assert tally.total_recurring_fee == Decimal("0.2")
    assert tally.used_recurring_fee == Decimal("0.1")
    assert tally.unused_recurring_fee == Decimal("0.1")


def test_size_flexibility_stays_within_the_instance_family() -> None:
    ri = _ri(instance_type="m5.large")

    assert ri_covers_row(ri, _row(instance_type="m5.2xlarge"), {}) is True
    assert ri_covers_row(ri, _row(instance_type="c5.large"), {}) is False


def test_metal_ri_covers_its_full_normalized_equivalence_of_smaller_instances() -> None:
    """One m5.metal RI is 192 units: 48 m5.large (4 units each), not 24."""
    ri = _ri(instance_type="m5.metal", effective_rate=Decimal("0.1"))
    rows = [
        _row(
            resource_id=f"i-{index:04d}",
            instance_type="m5.large",
            od_rate="0.192",
            interval_idx=index,
        )
        for index in range(49)
    ]

    result = _allocate(rows, [ri])

    assert len(result.allocated_rows) == 48
    assert len(result.remaining_uncovered) == 1
    assert all(covered.normalization_factor == Decimal("4") for covered in result.allocated_rows)
    assert all(covered.normalized_usage_amount == Decimal("4") for covered in result.allocated_rows)
    tally = result.ri_tallies[0]
    assert tally.reserved_normalized_units == Decimal("192")
    assert tally.used_normalized_units == Decimal("192")
    assert tally.unused_normalized_units == ZERO


# --------------------------------------------------------------------------- #
# Scope and platform
# --------------------------------------------------------------------------- #


def test_zonal_ri_requires_matching_zone_and_exact_instance_type() -> None:
    ri = _zonal_ri(instance_type="m5.large", availability_zone="us-east-1a")
    rows = [
        _row(resource_id="i-0001", instance_type="m5.large", availability_zone="us-east-1a"),
        _row(resource_id="i-0002", instance_type="m5.large", availability_zone="us-east-1b"),
        _row(resource_id="i-0003", instance_type="m5.xlarge", availability_zone="us-east-1a"),
    ]

    result = _allocate(rows, [ri])

    assert [covered.resource_id for covered in result.allocated_rows] == ["i-0001"]
    assert [row.resource_id for row in result.remaining_uncovered] == ["i-0002", "i-0003"]
    assert result.allocated_rows[0].commitment_availability_zone == "us-east-1a"


def test_zonal_ri_is_allocated_before_regional_ri() -> None:
    zonal = _zonal_ri(commitment_id="ri-zonal", instance_type="m5.large")
    regional = _ri(commitment_id="ri-regional", instance_type="m5.large")

    result = _allocate([_row(instance_type="m5.large")], [regional, zonal])

    assert [covered.commitment_id for covered in result.allocated_rows] == ["ri-zonal"]
    tallies = {tally.commitment_id: tally for tally in result.ri_tallies}
    assert tallies["ri-zonal"].used_normalized_units == Decimal("4")
    assert tallies["ri-regional"].used_normalized_units == ZERO
    assert tallies["ri-regional"].unused_normalized_units == Decimal("4")


@pytest.mark.parametrize("platform", [{"operating_system": "Windows"}, {"tenancy": "Dedicated"}])
def test_regional_windows_or_dedicated_ri_covers_only_its_exact_size(
    platform: dict[str, str],
) -> None:
    ri = _ri(instance_type="m5.large", **platform)
    rows = [
        _row(resource_id="i-0001", instance_type="m5.large", **platform),
        _row(resource_id="i-0002", instance_type="m5.xlarge", **platform),
    ]

    result = _allocate(rows, [ri])

    assert [covered.resource_id for covered in result.allocated_rows] == ["i-0001"]
    assert [row.resource_id for row in result.remaining_uncovered] == ["i-0002"]


@pytest.mark.parametrize(
    "platform",
    [
        {"operating_system": "RHEL"},
        {"operating_system": "SUSE"},
        {"tenancy": "Host"},
    ],
)
def test_every_non_linux_or_non_shared_ri_is_not_size_flexible(
    platform: dict[str, str],
) -> None:
    ri = _ri(instance_type="m5.large", **platform)

    assert ri_covers_row(ri, _row(instance_type="m5.large", **platform), {}) is True
    assert ri_covers_row(ri, _row(instance_type="m5.xlarge", **platform), {}) is False


def test_operating_system_and_tenancy_must_match() -> None:
    linux = _ri(instance_type="m5.large")
    shared = _ri(commitment_id="ri-dedicated", instance_type="m5.large", tenancy="Dedicated")

    assert ri_covers_row(linux, _row(operating_system="Windows"), {}) is False
    assert ri_covers_row(linux, _row(tenancy="Dedicated"), {}) is False
    assert ri_covers_row(shared, _row(), {}) is False
    assert ri_covers_row(shared, _row(tenancy="Dedicated"), {}) is True


def test_spot_zero_quantity_and_non_box_usage_rows_are_ineligible() -> None:
    ri = _ri(instance_type="m5.large")

    assert ri_covers_row(ri, _row(is_spot=True), {}) is False
    assert ri_covers_row(ri, _row(quantity="0"), {}) is False
    assert ri_covers_row(ri, _row(usage_type="EBS:VolumeUsage.gp3"), {}) is False
    assert ri_covers_row(ri, _row(product_code="AmazonECS"), {}) is False
    assert ri_covers_row(ri, _row(region="us-west-2"), {}) is False


# --------------------------------------------------------------------------- #
# Cross-account sharing
# --------------------------------------------------------------------------- #


def test_owner_account_is_covered_before_shared_linked_account() -> None:
    ri = _ri(instance_type="m5.large", count=1)
    rows = [
        _row(resource_id="i-0001", account_id=LINKED, interval_idx=0),
        _row(resource_id="i-0002", account_id=OWNER, interval_idx=1),
    ]

    result = _allocate(rows, [ri], payer_account_ids={OWNER: PAYER, LINKED: PAYER})

    assert [covered.account_id for covered in result.allocated_rows] == [OWNER]
    assert [row.account_id for row in result.remaining_uncovered] == [LINKED]


def test_shared_payer_account_is_covered_after_the_owner() -> None:
    ri = _ri(instance_type="m5.large", count=2)
    rows = [
        _row(resource_id="i-0001", account_id=LINKED, interval_idx=0),
        _row(resource_id="i-0002", account_id=OWNER, interval_idx=1),
    ]

    result = _allocate(rows, [ri], payer_account_ids={OWNER: PAYER, LINKED: PAYER})

    assert [covered.account_id for covered in result.allocated_rows] == [OWNER, LINKED]
    assert result.remaining_uncovered == []


def test_sharing_disabled_isolates_linked_accounts() -> None:
    ri = _ri(instance_type="m5.large", count=2, sharing_enabled=False)
    rows = [
        _row(resource_id="i-0001", account_id=LINKED, interval_idx=0),
        _row(resource_id="i-0002", account_id=OWNER, interval_idx=1),
    ]

    result = _allocate(rows, [ri], payer_account_ids={OWNER: PAYER, LINKED: PAYER})

    assert [covered.account_id for covered in result.allocated_rows] == [OWNER]
    assert [row.account_id for row in result.remaining_uncovered] == [LINKED]


def test_different_payer_accounts_are_not_shared() -> None:
    ri = _ri(instance_type="m5.large", count=2)
    rows = [_row(resource_id="i-0001", account_id=LINKED)]

    result = _allocate(rows, [ri], payer_account_ids={OWNER: PAYER, LINKED: OTHER_PAYER})

    assert result.allocated_rows == []
    assert [row.account_id for row in result.remaining_uncovered] == [LINKED]


def test_accounts_missing_from_the_payer_map_are_their_own_payer() -> None:
    ri = _ri(instance_type="m5.large", count=2)
    rows = [_row(resource_id="i-0001", account_id=LINKED)]

    result = _allocate(rows, [ri])

    assert result.allocated_rows == []
    assert len(result.remaining_uncovered) == 1


# --------------------------------------------------------------------------- #
# Fee rows
# --------------------------------------------------------------------------- #


def test_all_upfront_purchase_emits_one_fee_row() -> None:
    ri = _ri(
        count=2,
        payment_option=PaymentOption.ALL_UPFRONT,
        effective_rate=Decimal("0.1"),
    )

    result = _allocate([_row()], [ri])

    assert len(result.upfront_fee_rows) == 1
    fee = result.upfront_fee_rows[0]
    assert fee.line_item_type == "Fee"
    assert fee.pricing_term == "Reserved"
    assert fee.product_code == "AmazonEC2"
    assert fee.service == "ec2"
    assert fee.unblended_cost == Decimal("2") * Decimal("0.1") * Decimal("8760")
    assert fee.ri_upfront_value == fee.unblended_cost
    assert fee.ri_number_of_reservations == 2
    assert fee.usage_start == ANCHOR
    assert fee.usage_end == HOUR_END
    assert fee.commitment_id == ri.commitment_id
    assert fee.commitment_family == "reserved_instance"
    assert fee.commitment_start_time == ri.start_time
    assert fee.commitment_end_time == ri.end_time


def test_partial_upfront_purchase_fee_is_half_the_effective_rate() -> None:
    ri = _ri(
        count=1,
        payment_option=PaymentOption.PARTIAL_UPFRONT,
        effective_rate=Decimal("0.1"),
    )

    result = _allocate([_row()], [ri])

    fee = result.upfront_fee_rows[0]
    assert fee.unblended_cost == Decimal("0.05") * Decimal("8760")
    assert fee.ri_upfront_value == fee.unblended_cost
    # The other half of the effective rate is the hourly recurring charge.
    assert result.ri_tallies[0].total_recurring_fee == Decimal("0.05")


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"payment_option": PaymentOption.NO_UPFRONT}, id="no-upfront"),
        pytest.param(
            {"is_baseline": True, "payment_option": PaymentOption.ALL_UPFRONT}, id="baseline"
        ),
    ],
)
def test_fee_row_is_omitted_for_no_upfront_and_baseline(overrides: dict[str, object]) -> None:
    ri = _ri(**overrides)

    result = _allocate([_row()], [ri])

    assert result.upfront_fee_rows == []


def test_fee_row_is_omitted_outside_the_purchase_hour() -> None:
    ri = _ri(payment_option=PaymentOption.ALL_UPFRONT, start_time=ANCHOR - timedelta(hours=5))

    result = _allocate([_row()], [ri])

    assert result.upfront_fee_rows == []


# --------------------------------------------------------------------------- #
# Non-EC2 services
# --------------------------------------------------------------------------- #


def test_non_ec2_reservations_do_not_match_ec2_usage() -> None:
    ri = _ri(service="rds", instance_type="db.r5.xlarge", operating_system=None, tenancy=None)
    row = _row(instance_type="db.r5.xlarge")

    assert ri_covers_row(ri, row, {}) is False

    result = _allocate([row], [ri])

    assert result.allocated_rows == []
    assert len(result.remaining_uncovered) == 1
    tally = result.ri_tallies[0]
    assert tally.used_normalized_units == ZERO
    assert tally.unused_recurring_fee == tally.total_recurring_fee


def test_non_ec2_purchase_fee_uses_the_service_product_code() -> None:
    ri = _ri(
        service="rds",
        instance_type="db.r5.xlarge",
        operating_system=None,
        tenancy=None,
        payment_option=PaymentOption.ALL_UPFRONT,
    )

    result = _allocate([], [ri])

    assert result.upfront_fee_rows[0].product_code == "AmazonRDS"


# --------------------------------------------------------------------------- #
# On-demand rate resolution
# --------------------------------------------------------------------------- #


def test_ri_od_rate_override_wins_over_row_rates() -> None:
    ri = _ri(discount_rate=Decimal("0.5"))
    row = _row(instance_type="m5.large", od_rate="0.192")

    result = _allocate([row], [ri], ri_od_rates={ri.commitment_id: Decimal("0.4")})

    tally = result.ri_tallies[0]
    assert tally.total_recurring_fee == Decimal("0.2")
    assert result.allocated_rows[0].effective_cost == Decimal("0.2")


def test_fallback_rate_is_rescaled_by_normalization_factor() -> None:
    # The RI is bought for m5.large (4 normalized units) and only an m5.xlarge
    # row exists, so the on-demand rate is scaled by 4/8 before the discount is
    # applied: 0.384 * 0.5 * (4/8) == 0.096 per reservation hour.
    ri = _ri(instance_type="m5.large", discount_rate=Decimal("0.5"))
    row = _row(instance_type="m5.xlarge", od_rate="0.384")

    result = _allocate([row], [ri])

    tally = result.ri_tallies[0]
    assert tally.total_recurring_fee == Decimal("0.096")
    assert tally.used_normalized_units == Decimal("4")
    assert tally.unused_normalized_units == ZERO
    assert result.allocated_rows[0].effective_cost == Decimal("0.096")
    assert result.remaining_uncovered[0].quantity == Decimal("0.5")


def test_exact_instance_type_rate_wins_over_rescaling() -> None:
    ri = _ri(instance_type="m5.large", discount_rate=Decimal("0.5"))
    rows = [
        _row(resource_id="i-0001", instance_type="m5.large", od_rate="0.192", interval_idx=0),
        _row(resource_id="i-0002", instance_type="m5.xlarge", od_rate="0.384", interval_idx=1),
    ]

    result = _allocate(rows, [ri])

    assert result.ri_tallies[0].total_recurring_fee == Decimal("0.096")


def test_artifact_rates_drive_the_hour() -> None:
    provider = CommitmentPricingProvider(table=_artifact_table([_artifact_ri_row()]))
    ri = _ri(effective_rate=None)

    result = _allocate(
        [_row(instance_type="m5.large", od_rate="0.192")], [ri], pricing_provider=provider
    )

    covered = result.allocated_rows[0]
    assert covered.effective_cost == Decimal("0.15")
    assert covered.ri_recurring_fee_for_usage == Decimal("0.15")
    assert covered.ri_amortized_upfront_cost_for_usage == ZERO
    assert provider.fallbacks == []


def test_published_normalization_factor_wins_over_the_size_table() -> None:
    # A published factor of 8 turns the m5.large reservation into 8 normalized
    # units, so the whole m5.xlarge row is covered instead of half of it.
    provider = CommitmentPricingProvider(
        table=_artifact_table([_artifact_ri_row(normalization_factor=8.0)])
    )
    ri = _ri(effective_rate=None)

    result = _allocate(
        [_row(instance_type="m5.xlarge", od_rate="0.384")], [ri], pricing_provider=provider
    )

    assert result.ri_tallies[0].reserved_normalized_units == Decimal("8")
    assert result.allocated_rows[0].quantity == Decimal("1")
    assert result.remaining_uncovered == []


def test_no_matching_usage_prices_the_reservation_at_zero() -> None:
    ri = _ri(discount_rate=Decimal("0.5"))

    result = _allocate([], [ri])

    tally = result.ri_tallies[0]
    assert tally.total_recurring_fee == ZERO
    assert tally.unused_normalized_units == Decimal("4")
    assert tally.unused_units == Decimal("1")


# --------------------------------------------------------------------------- #
# Billing-period accumulator
# --------------------------------------------------------------------------- #


def _accumulate_hours(
    ri: ReservedInstanceCommitment,
    hours: int,
    *,
    rows_per_hour: list[HourlyUsageRow] | None = None,
    total_upfront_per_unit: Decimal = ZERO,
    period_start: datetime = ANCHOR,
    period_end: datetime = ANCHOR + timedelta(days=31),
    pricing_provider: CommitmentPricingProvider | None = None,
) -> tuple[PeriodRIAccumulator, Decimal]:
    """Run ``hours`` of allocation for one RI and feed the accumulator."""
    accumulator = PeriodRIAccumulator(period_start=period_start, period_end=period_end)
    provider = pricing_provider if pricing_provider is not None else _provider()
    allocated_total = ZERO
    for hour in range(hours):
        start = ANCHOR + timedelta(hours=hour)
        end = start + timedelta(hours=1)
        base = rows_per_hour if rows_per_hour is not None else [_row(instance_type="m5.xlarge")]
        rows = [replace(row, usage_start=start, usage_end=end) for row in base]
        result = allocate_ris_for_hour(
            rows,
            [ri],
            hour_start=start,
            hour_end=end,
            payer_account_ids={},
            pricing_provider=provider,
        )
        allocated_total += sum((row.effective_cost for row in result.allocated_rows), start=ZERO)
        for tally in result.ri_tallies:
            accumulator.record(ri, tally, total_upfront_per_unit=total_upfront_per_unit)
    return accumulator, allocated_total


def test_period_accumulator_emits_one_rifee_per_ri() -> None:
    ri = _ri(
        count=2,
        payment_option=PaymentOption.PARTIAL_UPFRONT,
        effective_rate=Decimal("0.1"),
    )

    accumulator, allocated_total = _accumulate_hours(
        ri, 3, total_upfront_per_unit=Decimal("0.05") * Decimal("8760")
    )
    fee_rows = accumulator.finalize()

    assert len(fee_rows) == 1
    fee = fee_rows[0]
    assert fee.line_item_type == "RIFee"
    assert fee.pricing_term == "Reserved"
    assert fee.product_code == "AmazonEC2"
    assert fee.commitment_id == ri.commitment_id
    assert fee.usage_start == ANCHOR
    assert fee.usage_end == ANCHOR + timedelta(hours=3)
    assert fee.unblended_cost == Decimal("0.3")
    assert fee.ri_amortized_upfront_fee_for_billing_period == Decimal("0.3")
    assert fee.ri_number_of_reservations == 2
    assert fee.ri_units_per_reservation == Decimal("3")
    assert fee.ri_normalized_units_per_reservation == Decimal("12")
    assert fee.ri_total_reserved_units == Decimal("6")
    assert fee.ri_total_reserved_normalized_units == Decimal("24")
    assert fee.ri_unused_quantity == ZERO
    assert fee.ri_unused_normalized_unit_quantity == ZERO
    assert fee.ri_unused_recurring_fee == ZERO
    assert fee.ri_unused_amortized_upfront_fee_for_billing_period == ZERO
    assert fee.ri_upfront_value == Decimal("2") * Decimal("438")

    assert (
        allocated_total
        + fee.ri_unused_recurring_fee
        + fee.ri_unused_amortized_upfront_fee_for_billing_period
        == fee.unblended_cost + fee.ri_amortized_upfront_fee_for_billing_period
    )
    assert allocated_total == Decimal("0.6")


def test_period_accumulator_reports_unused_capacity() -> None:
    ri = _ri(count=2, effective_rate=Decimal("0.1"))

    accumulator, allocated_total = _accumulate_hours(
        ri, 4, rows_per_hour=[_row(instance_type="m5.large")]
    )
    fee = accumulator.finalize()[0]

    assert allocated_total == Decimal("0.4")
    assert fee.unblended_cost == Decimal("0.8")
    assert fee.ri_unused_recurring_fee == Decimal("0.4")
    assert fee.ri_unused_quantity == Decimal("4")
    assert fee.ri_unused_normalized_unit_quantity == Decimal("16")
    assert fee.ri_total_reserved_units == Decimal("8")
    assert fee.ri_total_reserved_normalized_units == Decimal("32")
    assert allocated_total + fee.ri_unused_recurring_fee == fee.unblended_cost


def test_period_accumulator_ignores_hours_outside_the_period() -> None:
    ri = _ri(count=1, effective_rate=Decimal("0.1"))
    period_start = ANCHOR + timedelta(hours=1)
    accumulator = PeriodRIAccumulator(
        period_start=period_start, period_end=period_start + timedelta(hours=2)
    )

    outside = allocate_ris_for_hour(
        [_row(usage_start=ANCHOR)],
        [ri],
        hour_start=ANCHOR,
        hour_end=ANCHOR + timedelta(hours=1),
        payer_account_ids={},
        pricing_provider=_provider(),
    )
    inside = allocate_ris_for_hour(
        [_row(usage_start=period_start)],
        [ri],
        hour_start=period_start,
        hour_end=period_start + timedelta(hours=1),
        payer_account_ids={},
        pricing_provider=_provider(),
    )

    accumulator.record(ri, outside.ri_tallies[0], total_upfront_per_unit=ZERO)
    accumulator.record(ri, inside.ri_tallies[0], total_upfront_per_unit=ZERO)

    fee = accumulator.finalize()[0]
    assert fee.usage_start == period_start
    assert fee.usage_end == period_start + timedelta(hours=1)
    assert fee.ri_units_per_reservation == Decimal("1")
    assert fee.unblended_cost == Decimal("0.1")


def test_period_accumulator_keeps_the_first_tally_for_a_repeated_hour() -> None:
    ri = _ri(count=1, effective_rate=Decimal("0.1"))
    accumulator = PeriodRIAccumulator(period_start=ANCHOR, period_end=ANCHOR + timedelta(hours=2))
    result = allocate_ris_for_hour(
        [_row()],
        [ri],
        hour_start=ANCHOR,
        hour_end=HOUR_END,
        payer_account_ids={},
        pricing_provider=_provider(),
    )
    tally = result.ri_tallies[0]

    accumulator.record(ri, tally, total_upfront_per_unit=ZERO)
    accumulator.record(ri, tally, total_upfront_per_unit=ZERO)

    fee = accumulator.finalize()[0]
    assert fee.ri_units_per_reservation == Decimal("1")
    assert fee.unblended_cost == Decimal("0.1")
    assert fee.ri_total_reserved_units == Decimal("1")


def test_period_accumulator_rejects_a_mismatched_tally() -> None:
    ri = _ri()
    other = _ri(commitment_id="ri-0000000000000002")
    accumulator = PeriodRIAccumulator(period_start=ANCHOR, period_end=ANCHOR + timedelta(hours=1))
    result = allocate_ris_for_hour(
        [_row()],
        [other],
        hour_start=ANCHOR,
        hour_end=HOUR_END,
        payer_account_ids={},
        pricing_provider=_provider(),
    )

    with pytest.raises(ValueError, match="cannot be recorded against"):
        accumulator.record(ri, result.ri_tallies[0], total_upfront_per_unit=ZERO)


def test_period_accumulator_sorts_rifee_rows_deterministically() -> None:
    later = _ri(
        commitment_id="ri-bbb",
        start_time=ANCHOR + timedelta(hours=1),
        end_time=ANCHOR + timedelta(days=365),
    )
    earlier = _ri(commitment_id="ri-aaa", start_time=ANCHOR)
    accumulator = PeriodRIAccumulator(period_start=ANCHOR, period_end=ANCHOR + timedelta(hours=4))

    for ri in (later, earlier):
        for hour in range(2):
            start = ANCHOR + timedelta(hours=hour)
            result = allocate_ris_for_hour(
                [_row(usage_start=start)],
                [ri],
                hour_start=start,
                hour_end=start + timedelta(hours=1),
                payer_account_ids={},
                pricing_provider=_provider(),
            )
            accumulator.record(ri, result.ri_tallies[0], total_upfront_per_unit=ZERO)

    fee_rows = accumulator.finalize()
    assert [fee.commitment_id for fee in fee_rows] == ["ri-aaa", "ri-bbb"]


def test_period_accumulator_requires_a_forward_period() -> None:
    with pytest.raises(ValueError, match="period_end must be after period_start"):
        PeriodRIAccumulator(period_start=ANCHOR, period_end=ANCHOR)


# --------------------------------------------------------------------------- #
# Hypothesis properties
# --------------------------------------------------------------------------- #

_INSTANCE_TYPES = ("m5.large", "m5.xlarge", "m5.2xlarge", "c5.large")
_QUANTITIES = (Decimal("0.5"), Decimal("1"), Decimal("2"), Decimal("3"))
_OD_RATES = (Decimal("0.096"), Decimal("0.192"), Decimal("0.384"))
_ACCOUNTS = (OWNER, LINKED)
_AZS = ("us-east-1a", "us-east-1b")
_PAYER_MAP = {OWNER: PAYER, LINKED: PAYER}


@st.composite
def _usage_rows(draw: Any, max_rows: int = 4) -> list[HourlyUsageRow]:
    """Generate a deterministic-ordered list of hourly EC2 usage rows."""
    count = draw(st.integers(min_value=0, max_value=max_rows))
    rows: list[HourlyUsageRow] = []
    for index in range(count):
        rows.append(
            _row(
                resource_id=f"i-{index:04d}",
                instance_type=draw(st.sampled_from(_INSTANCE_TYPES)),
                quantity=str(draw(st.sampled_from(_QUANTITIES))),
                od_rate=str(draw(st.sampled_from(_OD_RATES))),
                account_id=draw(st.sampled_from(_ACCOUNTS)),
                availability_zone=draw(st.sampled_from(_AZS)),
                interval_idx=index,
            )
        )
    return rows


@st.composite
def _reserved_instances(draw: Any, max_ris: int = 2) -> list[ReservedInstanceCommitment]:
    """Generate up to two active Reserved Instances over the EC2 instance types."""
    count = draw(st.integers(min_value=0, max_value=max_ris))
    ris: list[ReservedInstanceCommitment] = []
    for index in range(count):
        commitment_id = f"ri-{index:016x}"
        overrides: dict[str, object] = {
            "commitment_id": commitment_id,
            "arn": f"arn:aws:ec2:us-east-1:{OWNER}:reserved-instances/{commitment_id}",
            "instance_type": draw(st.sampled_from(_INSTANCE_TYPES)),
            "owner_account_id": draw(st.sampled_from(_ACCOUNTS)),
            "count": draw(st.integers(min_value=1, max_value=3)),
            "payment_option": draw(
                st.sampled_from(
                    [p for p in PaymentOption if p is not PaymentOption.HEAVY_UTILIZATION]
                )
            ),
            "effective_rate": draw(st.sampled_from((Decimal("0.05"), Decimal("0.1")))),
        }
        if draw(st.booleans()):
            overrides["scope"] = RIScope.AVAILABILITY_ZONE
            overrides["availability_zone"] = draw(st.sampled_from(_AZS))
        ris.append(_ri(**overrides))
    return ris


def _canonical_allocated(rows: list[AllocatedUsageRow]) -> list[tuple[object, ...]]:
    """Order-independent rendering of allocated rows for comparison."""
    return sorted(
        (
            row.resource_id,
            row.instance_type,
            row.interval_idx,
            row.quantity,
            row.effective_cost,
            row.commitment_id,
        )
        for row in rows
    )


def _canonical_remaining(rows: list[HourlyUsageRow]) -> list[tuple[object, ...]]:
    """Order-independent rendering of uncovered rows for comparison."""
    return sorted(
        (row.resource_id, row.instance_type, row.interval_idx, row.quantity) for row in rows
    )


@given(rows=_usage_rows(), ris=_reserved_instances())
def test_property_each_resource_keeps_its_quantity(
    rows: list[HourlyUsageRow], ris: list[ReservedInstanceCommitment]
) -> None:
    """Checked per resource: a total would hide coverage moved between resources."""
    result = _allocate(rows, ris, payer_account_ids=_PAYER_MAP)

    split = [*result.allocated_rows, *result.remaining_uncovered]
    billed: dict[str, Decimal] = {}
    for row in split:
        billed[row.resource_id] = billed.get(row.resource_id, ZERO) + row.quantity

    assert all(row.quantity > ZERO for row in split)
    assert billed == {row.resource_id: row.quantity for row in rows}


@given(rows=_usage_rows(), ris=_reserved_instances())
def test_property_covered_rows_carry_exactly_the_used_fee_of_their_ri(
    rows: list[HourlyUsageRow], ris: list[ReservedInstanceCommitment]
) -> None:
    """Checked per reservation: a total would hide a fee charged to the wrong one."""
    result = _allocate(rows, ris, payer_account_ids=_PAYER_MAP)

    assert {row.commitment_id for row in result.allocated_rows} <= {ri.commitment_id for ri in ris}
    for tally in result.ri_tallies:
        charged = sum(
            (
                row.effective_cost
                for row in result.allocated_rows
                if row.commitment_id == tally.commitment_id
            ),
            start=ZERO,
        )
        assert charged == tally.used_recurring_fee + tally.used_amortized_upfront_fee


@given(rows=_usage_rows(), ris=_reserved_instances())
def test_property_normalized_units_conserve(
    rows: list[HourlyUsageRow], ris: list[ReservedInstanceCommitment]
) -> None:
    result = _allocate(rows, ris, payer_account_ids=_PAYER_MAP)

    assert len(result.ri_tallies) == len(ris)
    for tally in result.ri_tallies:
        assert (
            tally.used_normalized_units + tally.unused_normalized_units
            == tally.reserved_normalized_units
        )
        assert tally.used_recurring_fee + tally.unused_recurring_fee == tally.total_recurring_fee
        assert (
            tally.used_amortized_upfront_fee + tally.unused_amortized_upfront_fee
            == tally.total_amortized_upfront_fee
        )
        assert tally.used_normalized_units >= ZERO
        assert tally.unused_normalized_units >= ZERO


@given(rows=_usage_rows(), ris=_reserved_instances())
def test_property_period_accounting_conservation(
    rows: list[HourlyUsageRow], ris: list[ReservedInstanceCommitment]
) -> None:
    hours = 3
    by_id = {ri.commitment_id: ri for ri in ris}
    accumulator = PeriodRIAccumulator(period_start=ANCHOR, period_end=ANCHOR + timedelta(days=31))
    allocated_total = ZERO

    for hour in range(hours):
        start = ANCHOR + timedelta(hours=hour)
        end = start + timedelta(hours=1)
        hour_rows = [replace(row, usage_start=start, usage_end=end) for row in rows]
        result = allocate_ris_for_hour(
            hour_rows,
            ris,
            hour_start=start,
            hour_end=end,
            payer_account_ids=_PAYER_MAP,
            pricing_provider=_provider(),
        )
        allocated_total += sum((row.effective_cost for row in result.allocated_rows), start=ZERO)
        for tally in result.ri_tallies:
            accumulator.record(
                by_id[tally.commitment_id], tally, total_upfront_per_unit=Decimal("876")
            )

    fee_rows = accumulator.finalize()
    unused_recurring = sum((fee.ri_unused_recurring_fee or ZERO for fee in fee_rows), start=ZERO)
    unused_upfront = sum(
        (fee.ri_unused_amortized_upfront_fee_for_billing_period or ZERO for fee in fee_rows),
        start=ZERO,
    )
    billed = sum((fee.unblended_cost for fee in fee_rows), start=ZERO)
    amortized = sum(
        (fee.ri_amortized_upfront_fee_for_billing_period or ZERO for fee in fee_rows), start=ZERO
    )

    assert allocated_total + unused_recurring + unused_upfront == billed + amortized


@given(rows=_usage_rows(), ris=_reserved_instances(), shuffle_seed=st.integers(0, 2**16))
def test_property_order_invariance(
    rows: list[HourlyUsageRow],
    ris: list[ReservedInstanceCommitment],
    shuffle_seed: int,
) -> None:
    baseline = _allocate(rows, ris, payer_account_ids=_PAYER_MAP)

    shuffled = list(rows)
    Random(shuffle_seed).shuffle(shuffled)
    other = _allocate(shuffled, ris, payer_account_ids=_PAYER_MAP)

    assert _canonical_allocated(other.allocated_rows) == _canonical_allocated(
        baseline.allocated_rows
    )
    assert _canonical_remaining(other.remaining_uncovered) == _canonical_remaining(
        baseline.remaining_uncovered
    )
    assert other.ri_tallies == baseline.ri_tallies
    assert other.upfront_fee_rows == baseline.upfront_fee_rows
