"""Tests for AWS instance-size normalization (WP-03).

Covers: every published instance-size and metal normalization factor, the
numeric ``metal-<n>xl`` suffix, caller overrides, family/size parsing including
OpenSearch's ``.search`` suffix, the size-flexibility rules per service, and
the RDS Multi-AZ multiplier.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from curgen.commitments import (
    INSTANCE_SIZE_NORMALIZATION_FACTORS,
    METAL_NORMALIZATION_FACTORS,
    ReservedInstanceCommitment,
    RIScope,
    is_size_flexible,
    normalization_factor,
    parse_instance_family_and_size,
    rds_multi_az_multiplier,
    unit_normalization_factor,
)

ANCHOR = datetime(2026, 1, 1, tzinfo=UTC)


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


@pytest.mark.parametrize(("size", "expected"), sorted(INSTANCE_SIZE_NORMALIZATION_FACTORS.items()))
def test_every_published_size_resolves(size: str, expected: Decimal) -> None:
    assert normalization_factor(f"m5.{size}") == expected


@pytest.mark.parametrize(
    ("size", "expected"),
    [
        ("nano", Decimal("0.25")),
        ("micro", Decimal("0.5")),
        ("small", Decimal("1")),
        ("medium", Decimal("2")),
        ("large", Decimal("4")),
        ("xlarge", Decimal("8")),
        ("2xlarge", Decimal("16")),
        ("24xlarge", Decimal("192")),
        ("112xlarge", Decimal("896")),
    ],
)
def test_spot_checked_sizes_resolve(size: str, expected: Decimal) -> None:
    assert normalization_factor(f"c7g.{size}") == expected


@pytest.mark.parametrize(("instance_type", "expected"), sorted(METAL_NORMALIZATION_FACTORS.items()))
def test_every_metal_instance_type_resolves(instance_type: str, expected: Decimal) -> None:
    assert normalization_factor(instance_type) == expected


@pytest.mark.parametrize(
    ("instance_type", "expected"),
    [
        ("x9.metal-24xl", Decimal("192")),
        ("x9.metal-48xl", Decimal("384")),
        ("m7i.metal-24xl", Decimal("192")),
    ],
)
def test_numeric_metal_suffix_is_size_times_eight(instance_type: str, expected: Decimal) -> None:
    assert normalization_factor(instance_type) == expected


def test_unknown_metal_instance_type_raises() -> None:
    with pytest.raises(ValueError, match="no metal normalization factor"):
        normalization_factor("x9.metal")


def test_unknown_size_raises() -> None:
    with pytest.raises(ValueError, match="no normalization factor for size 'gigantic'"):
        normalization_factor("m5.gigantic")


def test_override_wins_even_for_an_unparseable_instance_type() -> None:
    assert normalization_factor("not-an-instance-type", override=Decimal("2.5")) == Decimal("2.5")


@pytest.mark.parametrize("override", [Decimal("0"), Decimal("-1")])
def test_non_positive_override_raises(override: Decimal) -> None:
    with pytest.raises(ValueError, match="override must be positive"):
        normalization_factor("m5.large", override=override)


@pytest.mark.parametrize(
    ("instance_type", "expected"),
    [
        ("m5.large", ("m5", "large")),
        ("db.r5.xlarge", ("db.r5", "xlarge")),
        ("db.r5.2xlarge", ("db.r5", "2xlarge")),
        ("cache.r6g.large", ("cache.r6g", "large")),
        ("cache.t3.micro", ("cache.t3", "micro")),
        ("m6g.large.search", ("m6g", "large")),
        ("ra3.4xlarge", ("ra3", "4xlarge")),
        ("c5.metal", ("c5", "metal")),
        ("m7i.metal-24xl", ("m7i", "metal-24xl")),
    ],
)
def test_parse_instance_family_and_size(instance_type: str, expected: tuple[str, str]) -> None:
    assert parse_instance_family_and_size(instance_type) == expected


@pytest.mark.parametrize("instance_type", ["", "   ", "m5", ".large", "m5."])
def test_parse_rejects_invalid_instance_types(instance_type: str) -> None:
    with pytest.raises(ValueError, match="instance type"):
        parse_instance_family_and_size(instance_type)


def test_ec2_regional_linux_shared_is_size_flexible() -> None:
    assert is_size_flexible(_make_ri()) is True
    # Slots/count are irrelevant to the flexibility rule.
    assert is_size_flexible(_make_ri(count=5)) is True


def test_ec2_zonal_is_not_size_flexible() -> None:
    ri = _make_ri(scope=RIScope.AVAILABILITY_ZONE, availability_zone="us-east-1a")
    assert is_size_flexible(ri) is False


def test_ec2_windows_is_not_size_flexible() -> None:
    assert is_size_flexible(_make_ri(operating_system="Windows")) is False


def test_ec2_dedicated_tenancy_is_not_size_flexible() -> None:
    assert is_size_flexible(_make_ri(tenancy="Dedicated")) is False


@pytest.mark.parametrize("engine", ["mysql", "postgres", "mariadb"])
def test_flexible_rds_engines_are_size_flexible(engine: str) -> None:
    assert is_size_flexible(_make_ri(service="rds", instance_type="db.r5.large", engine=engine))


@pytest.mark.parametrize("engine", ["oracle-ee", "sqlserver-ee"])
def test_non_flexible_rds_engines_are_not_size_flexible(engine: str) -> None:
    assert (
        is_size_flexible(_make_ri(service="rds", instance_type="db.r5.large", engine=engine))
        is False
    )


def test_rds_without_engine_is_not_size_flexible() -> None:
    assert is_size_flexible(_make_ri(service="rds", instance_type="db.r5.large")) is False


@pytest.mark.parametrize(
    ("instance_type", "expected"),
    [
        ("ra3.xlplus", Decimal("8")),
        ("ra3.4xlarge", Decimal("32")),
    ],
)
def test_redshift_node_types_resolve(instance_type: str, expected: Decimal) -> None:
    assert normalization_factor(instance_type) == expected


def test_elasticache_is_size_flexible() -> None:
    ri = _make_ri(service="elasticache", instance_type="cache.r6g.large", engine="redis")
    assert is_size_flexible(ri) is True


@pytest.mark.parametrize(
    ("service", "instance_type"),
    [
        ("opensearch", "m6g.large.search"),
        ("redshift", "ra3.4xlarge"),
    ],
)
def test_exact_node_type_services_are_not_size_flexible(service: str, instance_type: str) -> None:
    assert is_size_flexible(_make_ri(service=service, instance_type=instance_type)) is False


@pytest.mark.parametrize(
    ("service", "instance_type", "multi_az", "expected"),
    [
        ("ec2", "m5.large", False, Decimal("4")),
        ("rds", "db.r5.large", False, Decimal("4")),
        ("rds", "db.r5.large", True, Decimal("8")),
        ("rds", "db.r5.large.tpc1.mem2x", False, Decimal("1")),
        ("rds", "db.r5.large.tpc1.mem2x", True, Decimal("2")),
    ],
)
def test_unit_normalization_factor(
    service: str, instance_type: str, multi_az: bool, expected: Decimal
) -> None:
    assert unit_normalization_factor(service, instance_type, multi_az=multi_az) == expected


def test_unit_normalization_factor_only_swallows_a_missing_factor() -> None:
    with pytest.raises(ValueError):
        normalization_factor("db.r5.large.tpc1.mem2x")
    with pytest.raises(ValueError):
        normalization_factor("")
    with pytest.raises(ValueError):
        normalization_factor("m5")


def test_rds_multi_az_multiplier() -> None:
    assert rds_multi_az_multiplier(True) == Decimal("2")
    assert rds_multi_az_multiplier(False) == Decimal("1")
