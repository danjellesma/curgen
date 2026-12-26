"""Reserved Instance coverage for RDS, ElastiCache, OpenSearch and Redshift.

Pins the per-service rules of :func:`curgen.commitments.ri_allocator.ri_covers_row`:

* RDS reservations are engine-scoped. MySQL, PostgreSQL and MariaDB flex across
  sizes inside a DB-instance family and ignore the deployment option, while
  Oracle and SQL Server are tied to the exact class and the exact deployment
  option. Multi-AZ usage is twice as many normalized units as Single-AZ usage.
* ElastiCache reservations flex across node sizes inside a node family for the
  same engine; memcached and redis never cross.
* OpenSearch and Redshift reservations cover exactly the node type they were
  bought for, and never storage or database usage.

The unit tests build :class:`~curgen.commitments.records.HourlyUsageRow` values
directly, so they describe only the matching rule. The allocation tests use the
real bundled ``pricing/aws_commitments.parquet`` with no ``discount_rate`` or
``effective_rate`` overrides and assert the provider never fell back. The last
section runs one scenario through CUR 2.0, FOCUS and Ground Truth and
checks that the three views reconcile to ``< 1e-6``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb
import pytest

from curgen.billing_interval import BillingInterval
from curgen.commitments import (
    CommitmentLedger,
    CommitmentPricingProvider,
    PaymentOption,
    PeriodRIAccumulator,
    ReservedInstanceCommitment,
    RIHourAllocationResult,
    allocate_ris_for_hour,
    ri_covers_row,
    uncovered_to_allocated,
)
from curgen.commitments.adapter import (
    build_interval_line_items,
    build_window_usage_rows,
    instance_type_from_usage_type,
    resolve_ri_on_demand_rates,
)
from curgen.commitments.records import HourlyUsageRow
from curgen.director import FluxDirector
from curgen.focus_files import focus_parquet_files
from curgen.models import OpenSearchState, ResourceState
from curgen.observers.cur2 import CUR2Observer
from curgen.observers.focus import FocusObserver
from curgen.observers.ground_truth import GroundTruthObserver
from curgen.pricing import PricingLoader
from curgen.scenario import ScenarioConfig, resolve_payer_account_ids
from curgen.usage_types import rds_instance

ANCHOR = datetime(2024, 1, 1, tzinfo=UTC)
HOUR_END = ANCHOR + timedelta(hours=1)

ACCOUNT = "123456789012"
OWNER = "111122223333"
LINKED = "444455556666"
PAYER = "999988887777"
OTHER_PAYER = "777766665555"

REGION = "us-east-1"
ZERO = Decimal("0")

#: AWS product code each RI service bills under.
_PRODUCT_CODES: dict[str, str] = {
    "rds": "AmazonRDS",
    "elasticache": "AmazonElastiCache",
    "opensearch": "AmazonES",
    "redshift": "AmazonRedshift",
}

#: CUR usage-type prefix each non-RDS RI service encodes its instance type in.
#: The RDS helper below spells Multi-AZ rows through :func:`rds_instance`.
_USAGE_PREFIXES: dict[str, str] = {
    "elasticache": "NodeUsage:",
    "opensearch": "ESInstance:",
    "redshift": "Node:",
}

#: Engine an RI or row carries by default for the engine-scoped services.
_DEFAULT_ENGINES: dict[str, str] = {"rds": "postgres", "elasticache": "redis"}

#: The cash/amortized conservation identity AWS publishes for Reserved
#: Instances, copied from ``tests/test_commitments_cur2.py``.
_RI_CONSERVATION = """
SELECT
  abs(
    sum(CASE WHEN line_item_line_item_type = 'DiscountedUsage'
             THEN reservation_effective_cost ELSE 0 END)
  + sum(CASE WHEN line_item_line_item_type = 'RIFee'
             THEN reservation_unused_recurring_fee
                  + reservation_unused_amortized_upfront_fee_for_billing_period
             ELSE 0 END)
  - sum(CASE WHEN line_item_line_item_type = 'RIFee'
             THEN line_item_unblended_cost
                  + reservation_amortized_upfront_fee_for_billing_period
             ELSE 0 END)
  ) AS residual
FROM read_parquet('{p}')
"""

#: CUR 2.0's amortized cost, exactly as CUR 2.0 renders it, copied from
#: ``tests/test_commitments_focus.py``.
_CUR2_AMORTIZED = """
SELECT coalesce(sum(
    CASE line_item_line_item_type
      WHEN 'Usage' THEN line_item_unblended_cost
      WHEN 'DiscountedUsage' THEN reservation_effective_cost
      WHEN 'RIFee' THEN coalesce(reservation_unused_recurring_fee, 0)
                      + coalesce(reservation_unused_amortized_upfront_fee_for_billing_period, 0)
      WHEN 'SavingsPlanRecurringFee' THEN coalesce(savings_plan_total_commitment_to_date, 0)
      ELSE 0
    END), 0)
FROM read_parquet('{p}')
"""

_TOLERANCE = Decimal("0.000001")


def _ri(service: str, instance_type: str, **overrides: object) -> ReservedInstanceCommitment:
    """Build a valid regional RI for ``service``, with one-line overrides."""
    values: dict[str, object] = {
        "commitment_id": "ri-0000000000000001",
        "arn": f"arn:aws:{service}:{REGION}:{OWNER}:reserved-instances/ri-0000000000000001",
        "subscription_id": "1234567890",
        "owner_account_id": OWNER,
        "service": service,
        "region": REGION,
        "instance_type": instance_type,
        "count": 1,
        "start_time": ANCHOR,
        "end_time": ANCHOR + timedelta(days=365),
    }
    if service == "rds":
        values["engine"] = "postgres"
        values["deployment_option"] = "Multi-AZ"
    elif service == "elasticache":
        values["engine"] = "redis"
    values.update(overrides)
    return ReservedInstanceCommitment(**values)


def _row(
    *,
    service: str = "rds",
    instance_type: str = "db.r5.large",
    usage_type: str | None = None,
    product_code: str | None = None,
    engine: str | None = None,
    multi_az: bool = True,
    quantity: str = "1",
    od_rate: str = "0.5",
    account_id: str = OWNER,
    region: str = REGION,
    is_spot: bool = False,
    resource_id: str = "db-0001",
    interval_idx: int = 0,
    usage_start: datetime = ANCHOR,
) -> HourlyUsageRow:
    """Build one hourly usage row for a non-EC2 RI service."""
    if product_code is None:
        product_code = _PRODUCT_CODES[service]
    if usage_type is None:
        usage_type = (
            rds_instance(instance_type, multi_az=multi_az)
            if service == "rds"
            else f"{_USAGE_PREFIXES[service]}{instance_type}"
        )
    if engine is None:
        engine = _DEFAULT_ENGINES.get(service, "")
    return HourlyUsageRow(
        usage_start=usage_start,
        usage_end=usage_start + timedelta(hours=1),
        resource_id=resource_id,
        account_id=account_id,
        region=region,
        availability_zone=f"{region}a",
        service=service,
        product_code=product_code,
        usage_type=usage_type,
        operation="CreateResource",
        quantity=Decimal(quantity),
        od_rate=Decimal(od_rate),
        pricing_unit="Hrs",
        instance_type=instance_type,
        engine=engine,
        multi_az=multi_az,
        is_spot=is_spot,
        interval_idx=interval_idx,
    )


def _allocate(
    rows: list[HourlyUsageRow],
    ris: list[ReservedInstanceCommitment],
    pricing: CommitmentPricingProvider,
) -> RIHourAllocationResult:
    """Allocate one hour and assert the real pricing artifact never fell back."""
    result = allocate_ris_for_hour(
        rows,
        ris,
        hour_start=ANCHOR,
        hour_end=HOUR_END,
        payer_account_ids={},
        pricing_provider=pricing,
    )
    assert pricing.fallback_count == 0, pricing.fallbacks
    return result


@pytest.fixture()
def pricing() -> CommitmentPricingProvider:
    """A provider over the real bundled commitment pricing artifact."""
    return CommitmentPricingProvider()


# --------------------------------------------------------------------------- #
# A. Pure ``ri_covers_row`` rules
# --------------------------------------------------------------------------- #


def test_rds_multi_az_ri_flexes_across_sizes_and_deployments() -> None:
    ri = _ri("rds", "db.r5.large", engine="postgres", deployment_option="Multi-AZ")

    # Same class, so the deployment option does not restrict a flexible engine.
    assert ri_covers_row(ri, _row(multi_az=True), {}) is True
    assert ri_covers_row(ri, _row(multi_az=False), {}) is True
    # MySQL/PostgreSQL/MariaDB flex across sizes inside the DB-instance family.
    assert (
        ri_covers_row(
            ri,
            _row(
                instance_type="db.r5.xlarge",
                multi_az=False,
                od_rate="1.0",
            ),
            {},
        )
        is True
    )


def test_rds_xlarge_ri_covers_the_shortened_usage_type_spelling() -> None:
    """``InstanceUsage:db.r6g.2xl`` still resolves to the RI's ``db.r6g.2xlarge``."""
    ri = _ri("rds", "db.r6g.2xlarge", engine="postgres", deployment_option="Single-AZ")
    row = _row(
        instance_type="db.r6g.2xlarge",
        usage_type="InstanceUsage:db.r6g.2xl",
        multi_az=False,
    )
    assert instance_type_from_usage_type("rds", row.usage_type) == "db.r6g.2xlarge"
    assert ri_covers_row(ri, row, {}) is True


def test_opensearch_ri_covers_usage_without_the_search_suffix() -> None:
    """``ESInstance:m6g.large`` resolves back to the RI's ``m6g.large.search``."""
    ri = _ri("opensearch", "m6g.large.search")
    row = _row(
        service="opensearch",
        instance_type="m6g.large.search",
        usage_type="ESInstance:m6g.large",
        product_code="AmazonES",
        multi_az=False,
    )
    assert instance_type_from_usage_type("opensearch", row.usage_type) == "m6g.large.search"
    assert ri_covers_row(ri, row, {}) is True


def test_rds_multi_az_usage_type_still_matches_and_resolves_its_od_rate() -> None:
    """A Multi-AZ row is spelled ``Multi-AZUsage:`` and still covered.

    The RI's own on-demand rate is resolved from the same price list call, so
    an instance-item filter that knows only the single-AZ prefix leaves the
    rate unresolved and fails here.
    """
    ri = _ri("rds", "db.r5.large", engine="postgres", deployment_option="Multi-AZ")
    row = _row(multi_az=True, usage_type="Multi-AZUsage:db.r5.large")

    assert instance_type_from_usage_type("rds", row.usage_type) == "db.r5.large"
    assert ri_covers_row(ri, row, {}) is True

    ledger = CommitmentLedger()
    ledger.add(ri)
    loader = PricingLoader()
    rates = resolve_ri_on_demand_rates(ledger, loader)

    multi_az_instance = loader.price_rds(
        engine="postgres",
        db_instance_class="db.r5.large",
        allocated_storage=20,
        storage_type="gp2",
        multi_az=True,
        region=REGION,
    )[0]
    single_az_instance = loader.price_rds(
        engine="postgres",
        db_instance_class="db.r5.large",
        allocated_storage=20,
        storage_type="gp2",
        multi_az=False,
        region=REGION,
    )[0]
    assert rates[ri.commitment_id] == multi_az_instance.rate
    assert rates[ri.commitment_id] == single_az_instance.rate * 2


def test_rds_multi_az_ri_does_not_cover_other_engines_regions_accounts_or_usage() -> None:
    ri = _ri("rds", "db.r5.large", engine="postgres", deployment_option="Multi-AZ")
    payer_account_ids = {OWNER: PAYER, LINKED: OTHER_PAYER}

    assert ri_covers_row(ri, _row(engine="mysql"), {}) is False
    assert ri_covers_row(ri, _row(region="us-west-2"), {}) is False
    assert ri_covers_row(ri, _row(account_id=LINKED), payer_account_ids) is False
    assert ri_covers_row(ri, _row(is_spot=True), {}) is False
    assert ri_covers_row(ri, _row(usage_type="RDS:GP3-Storage", instance_type=""), {}) is False
    assert ri_covers_row(ri, _row(usage_type="RDS:GP3-PIOPS", instance_type=""), {}) is False
    assert (
        ri_covers_row(ri, _row(usage_type="RDS:ChargedBackupUsage", instance_type=""), {}) is False
    )


@pytest.mark.parametrize("engine", ["oracle-ee", "sqlserver-ee"])
def test_non_flexible_rds_ri_requires_the_exact_class_and_deployment_option(
    engine: str,
) -> None:
    ri = _ri("rds", "db.r5.xlarge", engine=engine, deployment_option="Single-AZ")

    assert (
        ri_covers_row(
            ri,
            _row(instance_type="db.r5.xlarge", engine=engine, multi_az=False),
            {},
        )
        is True
    )
    assert (
        ri_covers_row(
            ri,
            _row(instance_type="db.r5.large", engine=engine, multi_az=False),
            {},
        )
        is False
    )
    assert (
        ri_covers_row(
            ri,
            _row(instance_type="db.r5.xlarge", engine=engine, multi_az=True),
            {},
        )
        is False
    )


def test_elasticache_ri_flexes_within_engine_but_not_across_engines() -> None:
    redis = _ri("elasticache", "cache.r6g.large", engine="redis")
    memcached = _ri("elasticache", "cache.r6g.large", engine="memcached", commitment_id="ri-mc")

    redis_xlarge = _row(
        service="elasticache",
        instance_type="cache.r6g.xlarge",
        engine="redis",
        multi_az=False,
    )
    redis_large = _row(
        service="elasticache",
        instance_type="cache.r6g.large",
        engine="redis",
        multi_az=False,
    )
    memcached_row = _row(
        service="elasticache",
        instance_type="cache.r6g.large",
        engine="memcached",
        multi_az=False,
    )

    assert ri_covers_row(redis, redis_xlarge, {}) is True
    assert ri_covers_row(redis, redis_large, {}) is True
    assert ri_covers_row(redis, memcached_row, {}) is False
    assert ri_covers_row(memcached, memcached_row, {}) is True
    assert ri_covers_row(memcached, redis_large, {}) is False

    storage = _row(
        service="elasticache",
        product_code="AmazonES",
        usage_type="ES:GP3-Storage",
        instance_type="",
        engine="",
    )
    assert ri_covers_row(redis, storage, {}) is False
    assert ri_covers_row(memcached, storage, {}) is False


def test_opensearch_ri_covers_only_the_exact_node_type() -> None:
    ri = _ri("opensearch", "m6g.large.search")

    assert ri_covers_row(ri, _row(service="opensearch", instance_type="m6g.large.search"), {}) is (
        True
    )
    assert (
        ri_covers_row(ri, _row(service="opensearch", instance_type="m6g.xlarge.search"), {})
        is False
    )
    assert (
        ri_covers_row(
            ri,
            _row(
                service="opensearch",
                usage_type="ES:GP3-Storage",
                instance_type="",
            ),
            {},
        )
        is False
    )


def test_redshift_ri_covers_only_the_exact_node_type() -> None:
    ri = _ri("redshift", "ra3.4xlarge")

    assert ri_covers_row(ri, _row(service="redshift", instance_type="ra3.4xlarge"), {}) is True
    assert ri_covers_row(ri, _row(service="redshift", instance_type="ra3.xlplus"), {}) is False
    assert ri_covers_row(ri, _row(service="rds", instance_type="db.r5.large"), {}) is False


# --------------------------------------------------------------------------- #
# B. Allocation math against the real pricing artifact
# --------------------------------------------------------------------------- #


def test_multi_az_rds_ri_covers_one_multi_az_row(pricing: CommitmentPricingProvider) -> None:
    ri = _ri(
        "rds",
        "db.r5.large",
        engine="postgres",
        deployment_option="Multi-AZ",
        payment_option=PaymentOption.PARTIAL_UPFRONT,
    )

    result = _allocate([_row(multi_az=True)], [ri], pricing)

    assert len(result.allocated_rows) == 1
    covered = result.allocated_rows[0]
    assert covered.quantity == Decimal("1")
    assert covered.normalization_factor == Decimal("8")
    assert covered.normalized_usage_amount == Decimal("8")
    assert result.remaining_uncovered == []

    tally = result.ri_tallies[0]
    assert tally.reserved_normalized_units == Decimal("8")
    assert tally.used_normalized_units == Decimal("8")
    assert tally.unused_normalized_units == ZERO
    assert tally.unused_units == ZERO


def test_multi_az_rds_ri_covers_two_single_az_rows(
    pricing: CommitmentPricingProvider,
) -> None:
    ri = _ri(
        "rds",
        "db.r5.large",
        engine="postgres",
        deployment_option="Multi-AZ",
        payment_option=PaymentOption.NO_UPFRONT,
    )
    rows = [
        _row(resource_id="db-0001", multi_az=False, interval_idx=0),
        _row(resource_id="db-0002", multi_az=False, interval_idx=1),
    ]

    result = _allocate(rows, [ri], pricing)

    assert [covered.quantity for covered in result.allocated_rows] == [Decimal("1"), Decimal("1")]
    assert sum(
        (covered.normalized_usage_amount or ZERO for covered in result.allocated_rows), ZERO
    ) == Decimal("8")
    assert result.remaining_uncovered == []
    assert result.ri_tallies[0].unused_normalized_units == ZERO


def test_multi_az_large_rds_ri_covers_a_single_az_xlarge_row(
    pricing: CommitmentPricingProvider,
) -> None:
    ri = _ri(
        "rds",
        "db.r5.large",
        engine="postgres",
        deployment_option="Multi-AZ",
        payment_option=PaymentOption.NO_UPFRONT,
    )
    row = _row(instance_type="db.r5.xlarge", multi_az=False, od_rate="1.0")

    result = _allocate([row], [ri], pricing)

    assert len(result.allocated_rows) == 1
    assert result.allocated_rows[0].quantity == Decimal("1")
    assert result.allocated_rows[0].normalized_usage_amount == Decimal("8")
    assert result.remaining_uncovered == []
    assert result.ri_tallies[0].unused_normalized_units == ZERO


def test_two_single_az_mysql_reservations_cover_one_multi_az_row(
    pricing: CommitmentPricingProvider,
) -> None:
    ri = _ri(
        "rds",
        "db.r5.large",
        engine="mysql",
        deployment_option="Single-AZ",
        count=2,
        payment_option=PaymentOption.NO_UPFRONT,
    )
    row = _row(engine="mysql", multi_az=True, od_rate="1.0")

    result = _allocate([row], [ri], pricing)

    assert len(result.allocated_rows) == 1
    assert result.allocated_rows[0].quantity == Decimal("1")
    assert result.allocated_rows[0].normalized_usage_amount == Decimal("8")
    assert result.remaining_uncovered == []

    tally = result.ri_tallies[0]
    assert tally.reserved_normalized_units == Decimal("8")
    assert tally.unused_normalized_units == ZERO


def test_elasticache_reservations_cover_nodes_by_count_and_size(
    pricing: CommitmentPricingProvider,
) -> None:
    one_node = _ri("elasticache", "cache.r6g.large", count=1)
    one_node_row = _row(
        service="elasticache",
        instance_type="cache.r6g.large",
        engine="redis",
        multi_az=False,
        quantity="1",
    )
    single = _allocate([one_node_row], [one_node], pricing)

    assert [covered.quantity for covered in single.allocated_rows] == [Decimal("1")]
    assert single.remaining_uncovered == []

    two_nodes = _ri("elasticache", "cache.r6g.large", count=2, commitment_id="ri-two")
    two_node_row = _row(
        service="elasticache",
        instance_type="cache.r6g.large",
        engine="redis",
        multi_az=False,
        quantity="2",
    )
    pair = _allocate([two_node_row], [two_nodes], pricing)

    assert [covered.quantity for covered in pair.allocated_rows] == [Decimal("2")]
    assert pair.remaining_uncovered == []

    xlarge_row = _row(
        service="elasticache",
        instance_type="cache.r6g.xlarge",
        engine="redis",
        multi_az=False,
        quantity="1",
        od_rate="0.4",
    )
    xlarge = _allocate([xlarge_row], [two_nodes], pricing)

    assert [covered.quantity for covered in xlarge.allocated_rows] == [Decimal("1")]
    assert xlarge.allocated_rows[0].normalization_factor == Decimal("8")
    assert xlarge.remaining_uncovered == []


def test_opensearch_reservations_cover_data_nodes_by_count(
    pricing: CommitmentPricingProvider,
) -> None:
    two_ris = _ri(
        "opensearch", "m6g.large.search", count=2, payment_option=PaymentOption.ALL_UPFRONT
    )
    two_nodes = _row(service="opensearch", instance_type="m6g.large.search", quantity="2")

    result = _allocate([two_nodes], [two_ris], pricing)

    assert [covered.quantity for covered in result.allocated_rows] == [Decimal("2")]
    assert result.remaining_uncovered == []

    one_ri = _ri(
        "opensearch",
        "m6g.large.search",
        count=1,
        commitment_id="ri-one",
        payment_option=PaymentOption.NO_UPFRONT,
    )
    partial = _allocate([two_nodes], [one_ri], pricing)

    assert [covered.quantity for covered in partial.allocated_rows] == [Decimal("1")]
    assert [row.quantity for row in partial.remaining_uncovered] == [Decimal("1")]


def test_redshift_reservations_cover_nodes_by_count(
    pricing: CommitmentPricingProvider,
) -> None:
    ri = _ri("redshift", "ra3.4xlarge", count=2, payment_option=PaymentOption.PARTIAL_UPFRONT)
    row = _row(service="redshift", instance_type="ra3.4xlarge", quantity="2")

    result = _allocate([row], [ri], pricing)

    assert [covered.quantity for covered in result.allocated_rows] == [Decimal("2")]
    assert result.allocated_rows[0].normalization_factor == Decimal("32")
    assert result.remaining_uncovered == []


def test_rds_storage_iops_and_backup_rows_stay_uncovered(
    pricing: CommitmentPricingProvider,
) -> None:
    ri = _ri(
        "rds",
        "db.r5.large",
        engine="postgres",
        deployment_option="Multi-AZ",
        payment_option=PaymentOption.NO_UPFRONT,
    )
    instance = _row(resource_id="db-0001", interval_idx=0)
    storage = _row(
        resource_id="db-0001",
        usage_type="RDS:GP3-Storage",
        instance_type="",
        quantity="0.137",
        od_rate="0.115",
        interval_idx=1,
    )
    iops = _row(
        resource_id="db-0001",
        usage_type="RDS:GP3-PIOPS",
        instance_type="",
        quantity="3000",
        od_rate="0.02",
        interval_idx=2,
    )
    backup = _row(
        resource_id="db-0001",
        usage_type="RDS:ChargedBackupUsage",
        instance_type="",
        quantity="100",
        od_rate="0.095",
        interval_idx=3,
    )

    result = _allocate([instance, storage, iops, backup], [ri], pricing)

    assert [covered.usage_type for covered in result.allocated_rows] == [
        "Multi-AZUsage:db.r5.large"
    ]
    assert [row.usage_type for row in result.remaining_uncovered] == [
        "RDS:GP3-Storage",
        "RDS:GP3-PIOPS",
        "RDS:ChargedBackupUsage",
    ]
    assert {uncovered_to_allocated(row).line_item_type for row in result.remaining_uncovered} == {
        "Usage"
    }


def test_period_accumulator_derives_multi_az_normalization(
    pricing: CommitmentPricingProvider,
) -> None:
    ri = _ri(
        "rds",
        "db.r5.large",
        engine="postgres",
        deployment_option="Multi-AZ",
        count=2,
        payment_option=PaymentOption.PARTIAL_UPFRONT,
    )
    rates = pricing.get_ri_rates(ri, od_rate=Decimal("0.5"))
    hours = 4
    accumulator = PeriodRIAccumulator(
        period_start=ANCHOR,
        period_end=ANCHOR + timedelta(days=31),
    )
    allocated_total = ZERO

    for hour in range(hours):
        start = ANCHOR + timedelta(hours=hour)
        row = replace(_row(multi_az=True), usage_start=start, usage_end=start + timedelta(hours=1))
        result = allocate_ris_for_hour(
            [row],
            [ri],
            hour_start=start,
            hour_end=start + timedelta(hours=1),
            payer_account_ids={},
            pricing_provider=pricing,
        )
        allocated_total += sum(
            (covered.effective_cost for covered in result.allocated_rows), start=ZERO
        )
        for tally in result.ri_tallies:
            accumulator.record(ri, tally, total_upfront_per_unit=rates.total_upfront)

    assert pricing.fallback_count == 0, pricing.fallbacks

    fee = accumulator.finalize()[0]
    assert fee.ri_normalized_units_per_reservation == Decimal(hours) * Decimal("8")
    assert fee.ri_total_reserved_normalized_units == (
        Decimal(hours) * Decimal("8") * Decimal(ri.count)
    )
    # The published hourly upfront amortization is a repeating decimal once
    # divided by the term, so the summed identity is exact only to Decimal
    # context precision rather than digit-for-digit.
    amortized_side = (
        allocated_total
        + fee.ri_unused_recurring_fee
        + fee.ri_unused_amortized_upfront_fee_for_billing_period
    )
    billed_side = fee.unblended_cost + fee.ri_amortized_upfront_fee_for_billing_period
    assert abs(amortized_side - billed_side) < Decimal("1e-20")


def test_specialized_rds_class_with_discount_rate_allocates_one_to_one(
    pricing: CommitmentPricingProvider,
) -> None:
    ri = _ri(
        "rds",
        "db.r5.large.tpc1.mem2x",
        engine="oracle-ee",
        deployment_option="Single-AZ",
        discount_rate=Decimal("0.4"),
    )
    row = _row(
        instance_type="db.r5.large.tpc1.mem2x",
        engine="oracle-ee",
        multi_az=False,
    )

    result = _allocate([row], [ri], pricing)

    assert len(result.allocated_rows) == 1
    assert result.allocated_rows[0].quantity == Decimal("1")
    assert result.allocated_rows[0].normalized_usage_amount == Decimal("1")
    assert result.remaining_uncovered == []
    assert result.ri_tallies[0].used_normalized_units == Decimal("1")


# --------------------------------------------------------------------------- #
# C. Adapter propagation of the dedicated-master node type
# --------------------------------------------------------------------------- #


def test_opensearch_dedicated_masters_keep_their_own_node_type() -> None:
    """Data and master line items must each carry the node type they bill."""
    key = (
        ResourceState.ACTIVE,
        OpenSearchState.ACTIVE,
        ACCOUNT,
        REGION,
        "m6g.large.search",
        2,
        100,
        "gp3",
        True,
        "m6g.xlarge.search",
        3,
    )
    interval = BillingInterval(
        resource_id="domain-1",
        resource_type="opensearch",
        account_id=ACCOUNT,
        region=REGION,
        start_time=ANCHOR,
        end_time=HOUR_END,
        key=key,
        is_billable=True,
    )
    loader = PricingLoader()

    items = build_interval_line_items([interval], loader)
    rows = build_window_usage_rows(
        items,
        loader,
        window_start=ANCHOR,
        window_end=HOUR_END,
    )

    emitted = {
        (row.usage_type, row.instance_type): row.quantity
        for row in rows
        if row.usage_type.startswith("ESInstance:")
    }
    assert emitted == {
        ("ESInstance:m6g.large", "m6g.large.search"): Decimal("2"),
        ("ESInstance:m6g.xlarge", "m6g.xlarge.search"): Decimal("3"),
    }


# --------------------------------------------------------------------------- #
# D. End-to-end 3-way reconciliation
# --------------------------------------------------------------------------- #


def _dataset_glob(out: Path, dataset: str) -> str:
    """The Parquet glob for one run's CUR 2.0 or FOCUS partitions."""
    if dataset == "cur2":
        return str(out / "cur2" / "data" / "BILLING_PERIOD=*" / "curgen-cur2-00001.zstd.parquet")
    return str(out / "focus" / "data" / "BILLING_PERIOD=*" / "*.parquet")


def _connect() -> duckdb.DuckDBPyConnection:
    """A UTC DuckDB connection."""
    con = duckdb.connect()
    con.execute("SET TimeZone='UTC'")
    return con


def _one(con: duckdb.DuckDBPyConnection, sql: str) -> tuple[Any, ...]:
    """Run ``sql`` and return its single row, asserting there is one."""
    row = con.execute(sql).fetchone()
    assert row is not None, sql
    return row


def _scalar(out: Path, sql: str, *, dataset: str = "cur2") -> Any:
    """Run one scalar query over a run's FOCUS or CUR 2.0 partitions."""
    con = _connect()
    glob = _dataset_glob(out, dataset)
    try:
        return _one(con, sql.format(p=glob))[0]
    finally:
        con.close()


def _rows(out: Path, sql: str, *, dataset: str = "cur2") -> list[tuple[Any, ...]]:
    """Run one query over a run's FOCUS or CUR 2.0 partitions."""
    con = _connect()
    glob = _dataset_glob(out, dataset)
    try:
        return con.execute(sql.format(p=glob)).fetchall()
    finally:
        con.close()


def _totals(out: Path, glob_suffix: str = "") -> tuple[Decimal, Decimal, Decimal]:
    """FOCUS's three cost bases over one partition set."""
    full = _dataset_glob(out, "focus")
    glob = (
        full.replace("BILLING_PERIOD=*", f"BILLING_PERIOD={glob_suffix}") if glob_suffix else full
    )
    con = _connect()
    try:
        billed, effective, listed = _one(
            con,
            f"SELECT sum(BilledCost), sum(EffectiveCost), sum(ListCost) FROM read_parquet('{glob}')",
        )
    finally:
        con.close()
    return Decimal(str(billed)), Decimal(str(effective)), Decimal(str(listed))


def _cur2_totals(out: Path, glob_suffix: str = "") -> tuple[Decimal, Decimal, Decimal]:
    """CUR 2.0's cash, amortized and public-on-demand totals over one partition set."""
    full = _dataset_glob(out, "cur2")
    glob = (
        full.replace("BILLING_PERIOD=*", f"BILLING_PERIOD={glob_suffix}") if glob_suffix else full
    )
    con = _connect()
    try:
        billed = _one(con, f"SELECT sum(line_item_unblended_cost) FROM read_parquet('{glob}')")[0]
        amortized = _one(con, _CUR2_AMORTIZED.format(p=glob))[0]
        listed = _one(
            con, f"SELECT sum(pricing_public_on_demand_cost) FROM read_parquet('{glob}')"
        )[0]
    finally:
        con.close()
    return Decimal(str(billed)), Decimal(str(amortized)), Decimal(str(listed))


def _assert_three_basis_reconciles(out: Path) -> None:
    """Assert BilledCost/EffectiveCost/ListCost match CUR 2.0 per month and overall."""
    focus_billed, focus_effective, focus_listed = _totals(out)
    cur2_billed, cur2_amortized, cur2_listed = _cur2_totals(out)
    assert abs(focus_billed - cur2_billed) < _TOLERANCE, (focus_billed, cur2_billed)
    assert abs(focus_effective - cur2_amortized) < _TOLERANCE, (focus_effective, cur2_amortized)
    assert abs(focus_listed - cur2_listed) < _TOLERANCE, (focus_listed, cur2_listed)

    for path in focus_parquet_files(out):
        partition = path.parent.name.split("=", 1)[1]
        month_focus = _totals(out, partition)
        month_cur2 = _cur2_totals(out, partition)
        for got, expected, label in zip(
            month_focus, month_cur2, ("BilledCost", "EffectiveCost", "ListCost"), strict=True
        ):
            assert abs(got - expected) < _TOLERANCE, (partition, label, got, expected)

    # Billing and pricing currencies are both USD, so the pricing-currency
    # effective cost must agree with the effective cost it mirrors.
    drift = _scalar(
        out,
        "SELECT abs(sum(EffectiveCost) - sum(PricingCurrencyEffectiveCost)) FROM read_parquet('{p}')",
        dataset="focus",
    )
    assert Decimal(str(drift)) < _TOLERANCE


def _gt_records(out: Path) -> list[dict[str, Any]]:
    """Read every ground truth JSONL record of a run, in write order."""
    records: list[dict[str, Any]] = []
    for path in sorted((out / "ground_truth").glob("*.jsonl")):
        for line in path.read_text().splitlines():
            if line.strip():
                records.append(json.loads(line))
    return records


def _checkpoints(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return only the hourly checkpoint records."""
    return [r for r in records if r.get("event_type") == "hourly_checkpoint"]


def _scenario() -> ScenarioConfig:
    """One mixed RI scenario: EC2, RDS, ElastiCache, OpenSearch and Redshift."""
    commitments = [
        {
            "type": "reserved_instance",
            "service": "ec2",
            "region": REGION,
            "instance_type": "m5.large",
            "count": 1,
            "payment_option": "No Upfront",
            "term": "1yr",
            "name": "ec2-ri",
        },
        {
            "type": "reserved_instance",
            "service": "rds",
            "region": REGION,
            "instance_type": "db.r5.large",
            "engine": "postgres",
            "deployment_option": "Multi-AZ",
            "count": 1,
            "payment_option": "Partial Upfront",
            "term": "1yr",
            "name": "rds-ri",
        },
        {
            "type": "reserved_instance",
            "service": "elasticache",
            "region": REGION,
            "instance_type": "cache.r6g.large",
            "engine": "redis",
            "count": 1,
            "payment_option": "No Upfront",
            "term": "1yr",
            "name": "cache-ri",
        },
        {
            "type": "reserved_instance",
            "service": "opensearch",
            "region": REGION,
            "instance_type": "m6g.large.search",
            "count": 2,
            "payment_option": "All Upfront",
            "term": "1yr",
            "name": "os-ri",
        },
        {
            "type": "reserved_instance",
            "service": "redshift",
            "region": REGION,
            "instance_type": "ra3.4xlarge",
            "count": 2,
            "payment_option": "Partial Upfront",
            "term": "1yr",
            "name": "rs-ri",
        },
        {
            "type": "reserved_instance",
            "service": "rds",
            "region": REGION,
            "instance_type": "db.r5.large",
            "engine": "postgres",
            "deployment_option": "Multi-AZ",
            "count": 1,
            "payment_option": "All Upfront",
            "term": "1yr",
            "start_hour": 4,
            "name": "rds-ri-mid",
        },
    ]
    events = [
        {"hour": 0, "action": "launch_instances", "count": 1, "instance_type": "m5.large"},
        {
            "hour": 0,
            "action": "create_rds_instances",
            "count": 1,
            "engine": "postgres",
            "db_instance_class": "db.r5.large",
            "allocated_storage": 100,
            "storage_type": "gp3",
            "multi_az": True,
        },
        {
            "hour": 0,
            "action": "create_elasticache_clusters",
            "count": 1,
            "engine": "redis",
            "node_type": "cache.r6g.large",
            "num_cache_nodes": 1,
        },
        {
            "hour": 0,
            "action": "create_opensearch_domains",
            "count": 1,
            "instance_type": "m6g.large.search",
            "instance_count": 2,
            "ebs_volume_size": 100,
            "ebs_volume_type": "gp3",
        },
        {
            "hour": 0,
            "action": "create_redshift_clusters",
            "count": 1,
            "node_type": "ra3.4xlarge",
            "number_of_nodes": 2,
        },
    ]
    return ScenarioConfig.model_validate(
        {
            "scenario_name": "commitments-db-ri",
            "company": "Test Corp",
            "seed": 42,
            "simulation": {
                "start_date": "2024-01-01T00:00:00",
                "duration_hours": 8,
                "accounts": [{"id": ACCOUNT, "name": "Production", "regions": [REGION]}],
            },
            "commitments": commitments,
            "scripted_events": events,
        }
    )


@dataclass(frozen=True)
class _ReconciledRun:
    """One finished 3-observer run and the providers it shared."""

    output: Path
    provider: CommitmentPricingProvider
    loader: PricingLoader


@pytest.fixture(scope="module")
def reconciled_run(tmp_path_factory: pytest.TempPathFactory) -> _ReconciledRun:
    """Run the mixed scenario once with a single shared pricing provider."""
    out = tmp_path_factory.mktemp("reconciled")
    scenario = _scenario()
    provider = CommitmentPricingProvider()
    director = FluxDirector(scenario=scenario, output_dir=out)
    director.add_observer(
        CUR2Observer(
            out,
            director.world,
            director.pricing_loader,
            director.interval_ledger,
            scenario,
            commitment_ledger=director.commitment_ledger,
            commitment_pricing=provider,
        )
    )
    director.add_observer(
        FocusObserver(
            out,
            director.world,
            director.pricing_loader,
            director.interval_ledger,
            scenario,
            commitment_ledger=director.commitment_ledger,
            commitment_pricing=provider,
        )
    )
    director.add_observer(
        GroundTruthObserver(
            out,
            director.world,
            director.pricing_loader,
            commitment_ledger=director.commitment_ledger,
            payer_account_ids=resolve_payer_account_ids(scenario.simulation.accounts),
            commitment_pricing=provider,
        )
    )
    director.run()
    return _ReconciledRun(output=out, provider=provider, loader=director.pricing_loader)


def test_no_pricing_fallback_was_used(reconciled_run: _ReconciledRun) -> None:
    assert reconciled_run.provider.fallback_count == 0, reconciled_run.provider.fallbacks
    assert reconciled_run.loader.fallback_count == 0


def test_ri_conservation_holds_per_product_code(reconciled_run: _ReconciledRun) -> None:
    overall = _scalar(reconciled_run.output, _RI_CONSERVATION)
    assert float(overall) < 1e-6

    per_product = _rows(
        reconciled_run.output,
        """
        SELECT line_item_product_code, abs(
          sum(CASE WHEN line_item_line_item_type = 'DiscountedUsage'
                   THEN reservation_effective_cost ELSE 0 END)
        + sum(CASE WHEN line_item_line_item_type = 'RIFee'
                   THEN reservation_unused_recurring_fee
                        + reservation_unused_amortized_upfront_fee_for_billing_period
                   ELSE 0 END)
        - sum(CASE WHEN line_item_line_item_type = 'RIFee'
                   THEN line_item_unblended_cost
                        + reservation_amortized_upfront_fee_for_billing_period
                   ELSE 0 END))
        FROM read_parquet('{p}') GROUP BY 1 ORDER BY 1
        """,
    )
    assert {row[0] for row in per_product} == {
        "AmazonEC2",
        "AmazonRDS",
        "AmazonElastiCache",
        "AmazonES",
        "AmazonRedshift",
    }
    for product_code, residual in per_product:
        assert float(residual) < 1e-6, (product_code, residual)


def test_discounted_usage_exists_for_every_ri_service(reconciled_run: _ReconciledRun) -> None:
    covered_products = {
        row[0]
        for row in _rows(
            reconciled_run.output,
            """
            SELECT DISTINCT line_item_product_code FROM read_parquet('{p}')
            WHERE line_item_line_item_type = 'DiscountedUsage'
            """,
        )
    }
    assert covered_products == {
        "AmazonEC2",
        "AmazonRDS",
        "AmazonElastiCache",
        "AmazonES",
        "AmazonRedshift",
    }


def test_storage_iops_and_backup_rows_are_usage(reconciled_run: _ReconciledRun) -> None:
    usage_types = {
        row[0]
        for row in _rows(
            reconciled_run.output,
            """
            SELECT DISTINCT line_item_usage_type FROM read_parquet('{p}')
            WHERE (line_item_product_code = 'AmazonRDS'
                   AND line_item_usage_type IN (
                       'RDS:Multi-AZ-GP3-Storage',
                       'RDS:Multi-AZ-GP3-PIOPS',
                       'RDS:ChargedBackupUsage'))
               OR (line_item_product_code = 'AmazonES'
                   AND line_item_usage_type = 'ES:GP3-Storage')
            """,
        )
    }
    # PIOPS at the gp3 baseline and backup inside the free allowance have zero
    # usage in this scenario, so they write no rows.
    assert usage_types == {
        "RDS:Multi-AZ-GP3-Storage",
        "ES:GP3-Storage",
    }

    line_item_types = {
        row[0]
        for row in _rows(
            reconciled_run.output,
            """
            SELECT DISTINCT line_item_line_item_type FROM read_parquet('{p}')
            WHERE (line_item_product_code = 'AmazonRDS'
                   AND line_item_usage_type IN (
                       'RDS:Multi-AZ-GP3-Storage',
                       'RDS:Multi-AZ-GP3-PIOPS',
                       'RDS:ChargedBackupUsage'))
               OR (line_item_product_code = 'AmazonES'
                   AND line_item_usage_type = 'ES:GP3-Storage')
            """,
        )
    }
    assert line_item_types == {"Usage"}


def test_focus_reconciles_with_cur2_on_all_three_bases(reconciled_run: _ReconciledRun) -> None:
    _assert_three_basis_reconciles(reconciled_run.output)


def test_ground_truth_totals_reconcile_with_cur2(reconciled_run: _ReconciledRun) -> None:
    checkpoints = _checkpoints(_gt_records(reconciled_run.output))
    assert checkpoints

    gt_on_demand = sum(float(checkpoint["total_on_demand_cost"]) for checkpoint in checkpoints)
    gt_amortized = sum(float(checkpoint["total_amortized_cost"]) for checkpoint in checkpoints)
    gt_billed = sum(float(checkpoint["total_billed_cost"]) for checkpoint in checkpoints)

    cur_billed, cur_amortized, cur_on_demand = _cur2_totals(reconciled_run.output)

    assert abs(gt_on_demand - float(cur_on_demand)) < 1e-6
    assert abs(gt_amortized - float(cur_amortized)) < 1e-6
    assert abs(gt_billed - float(cur_billed)) < 1e-6


def test_focus_reports_the_mid_run_ri_as_unused_and_as_a_purchase(
    reconciled_run: _ReconciledRun,
) -> None:
    unused = _scalar(
        reconciled_run.output,
        """
        SELECT count(*) FROM read_parquet('{p}')
        WHERE CommitmentDiscountStatus = 'Unused'
          AND CommitmentDiscountName = 'rds-ri-mid'
        """,
        dataset="focus",
    )
    assert unused > 0

    purchases = _rows(
        reconciled_run.output,
        """
        SELECT ChargeFrequency FROM read_parquet('{p}')
        WHERE ChargeCategory = 'Purchase'
          AND CommitmentDiscountName = 'rds-ri-mid'
        """,
        dataset="focus",
    )
    assert [row[0] for row in purchases] == ["One-Time"]


def test_stopped_rds_instance_does_not_use_rds_reserved_instance(tmp_path: Path) -> None:
    """A stopped RDS instance has no instance-hour usage, so its RI stays unused."""
    out = tmp_path / "rds-stopped-ri"
    scenario = ScenarioConfig.model_validate(
        {
            "scenario_name": "rds-stopped-ri",
            "company": "Test Corp",
            "seed": 42,
            "simulation": {
                "start_date": "2024-01-01T00:00:00",
                "duration_hours": 6,
                "accounts": [{"id": ACCOUNT, "name": "Production", "regions": [REGION]}],
            },
            "commitments": [
                {
                    "type": "reserved_instance",
                    "service": "rds",
                    "region": REGION,
                    "instance_type": "db.r5.large",
                    "engine": "postgres",
                    "deployment_option": "Multi-AZ",
                    "count": 1,
                    "payment_option": "No Upfront",
                    "term": "1yr",
                    "name": "rds-ri",
                }
            ],
            "scripted_events": [
                {
                    "hour": 0,
                    "action": "create_rds_instances",
                    "count": 1,
                    "engine": "postgres",
                    "db_instance_class": "db.r5.large",
                    "allocated_storage": 100,
                    "storage_type": "gp3",
                    "iops": 4000,
                    "multi_az": True,
                    "tags": {"Svc": "rds"},
                },
                {"hour": 2, "action": "stop_rds_instances", "selector": "tag:Svc=rds"},
            ],
        }
    )
    provider = CommitmentPricingProvider()
    director = FluxDirector(scenario=scenario, output_dir=out)
    director.add_observer(
        CUR2Observer(
            out,
            director.world,
            director.pricing_loader,
            director.interval_ledger,
            scenario,
            commitment_ledger=director.commitment_ledger,
            commitment_pricing=provider,
        )
    )
    director.add_observer(
        FocusObserver(
            out,
            director.world,
            director.pricing_loader,
            director.interval_ledger,
            scenario,
            commitment_ledger=director.commitment_ledger,
            commitment_pricing=provider,
        )
    )
    director.add_observer(
        GroundTruthObserver(
            out,
            director.world,
            director.pricing_loader,
            commitment_ledger=director.commitment_ledger,
            payer_account_ids=resolve_payer_account_ids(scenario.simulation.accounts),
            commitment_pricing=provider,
        )
    )
    director.run()
    assert provider.fallback_count == 0, provider.fallbacks

    cur_rows = _rows(
        out,
        """
        SELECT EXTRACT(hour FROM line_item_usage_start_date)::INTEGER,
               line_item_line_item_type,
               line_item_usage_type
        FROM read_parquet('{p}')
        WHERE line_item_product_code = 'AmazonRDS'
        ORDER BY 1, 2, 3
        """,
    )
    discounted = [
        (hour, usage_type) for hour, kind, usage_type in cur_rows if kind == "DiscountedUsage"
    ]
    assert discounted == [(1, "Multi-AZUsage:db.r5.large")]

    instance_rows = [
        (hour, kind, usage_type)
        for hour, kind, usage_type in cur_rows
        if any(prefix in usage_type for prefix in ("InstanceUsage:", "Multi-AZUsage:"))
    ]
    assert instance_rows == [(1, "DiscountedUsage", "Multi-AZUsage:db.r5.large")]

    usage_rows = [(hour, usage_type) for hour, kind, usage_type in cur_rows if kind == "Usage"]
    assert {hour for hour, _ in usage_rows} == {1, 2, 3, 4, 5}
    assert {usage_type for _, usage_type in usage_rows} == {
        "RDS:Multi-AZ-GP3-Storage",
        "RDS:Multi-AZ-GP3-PIOPS",
    }

    unused = _scalar(
        out,
        """
        SELECT CAST(reservation_unused_normalized_unit_quantity AS DOUBLE)
        FROM read_parquet('{p}')
        WHERE line_item_line_item_type = 'RIFee'
          AND line_item_product_code = 'AmazonRDS'
        """,
    )
    total = _scalar(
        out,
        """
        SELECT CAST(reservation_total_reserved_normalized_units AS DOUBLE)
        FROM read_parquet('{p}')
        WHERE line_item_line_item_type = 'RIFee'
          AND line_item_product_code = 'AmazonRDS'
        """,
    )
    assert unused == pytest.approx(40.0)
    assert total == pytest.approx(48.0)

    focus_statuses = _rows(
        out,
        """
        SELECT EXTRACT(hour FROM ChargePeriodStart)::INTEGER,
               CommitmentDiscountStatus,
               CAST(CommitmentDiscountQuantity AS DOUBLE)
        FROM read_parquet('{p}')
        WHERE CommitmentDiscountName = 'rds-ri'
          AND CommitmentDiscountStatus IS NOT NULL
        ORDER BY 1
        """,
        dataset="focus",
    )
    assert focus_statuses == [
        (0, "Unused", 8.0),
        (1, "Used", 8.0),
        (2, "Unused", 8.0),
        (3, "Unused", 8.0),
        (4, "Unused", 8.0),
        (5, "Unused", 8.0),
    ]
    _assert_three_basis_reconciles(out)
