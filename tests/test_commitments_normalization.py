"""Tests for AWS instance-size normalization.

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
    unit_normalization_factor,
)

ANCHOR = datetime(2026, 1, 1, tzinfo=UTC)

EXPECTED_METAL_NORMALIZATION_FACTORS: dict[str, Decimal] = {
    "c5.metal": Decimal("192"),
    "m5.metal": Decimal("192"),
    "r5.metal": Decimal("192"),
    "c5n.metal": Decimal("144"),
    "m5n.metal": Decimal("192"),
    "r5n.metal": Decimal("192"),
    "c6i.metal": Decimal("256"),
    "m6i.metal": Decimal("256"),
    "r6i.metal": Decimal("256"),
    "c6g.metal": Decimal("128"),
    "m6g.metal": Decimal("128"),
    "r6g.metal": Decimal("128"),
    "c7g.metal": Decimal("128"),
    "m7g.metal": Decimal("128"),
    "r7g.metal": Decimal("128"),
    "i3.metal": Decimal("128"),
    "i3en.metal": Decimal("192"),
    "m7i.metal-24xl": Decimal("192"),
    "m7i.metal-48xl": Decimal("384"),
}

EQUIVALENT_VIRTUALIZED_SIZES: dict[str, str] = {
    "c5.metal": "c5.24xlarge",
    "m5.metal": "m5.24xlarge",
    "r5.metal": "r5.24xlarge",
    "c5n.metal": "c5n.18xlarge",
    "m5n.metal": "m5n.24xlarge",
    "r5n.metal": "r5n.24xlarge",
    "c6i.metal": "c6i.32xlarge",
    "m6i.metal": "m6i.32xlarge",
    "r6i.metal": "r6i.32xlarge",
    "c6g.metal": "c6g.16xlarge",
    "m6g.metal": "m6g.16xlarge",
    "r6g.metal": "r6g.16xlarge",
    "c7g.metal": "c7g.16xlarge",
    "m7g.metal": "m7g.16xlarge",
    "r7g.metal": "r7g.16xlarge",
    "i3.metal": "i3.16xlarge",
    "i3en.metal": "i3en.24xlarge",
    "m7i.metal-24xl": "m7i.24xlarge",
    "m7i.metal-48xl": "m7i.48xlarge",
}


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


@pytest.mark.parametrize(
    ("instance_type", "expected"),
    [
        ("c7g.nano", "0.25"),
        ("c7g.micro", "0.5"),
        ("c7g.small", "1"),
        ("c7g.medium", "2"),
        ("c7g.large", "4"),
        ("c7g.xlarge", "8"),
        ("c7g.2xlarge", "16"),
        ("c7g.24xlarge", "192"),
        ("c7g.112xlarge", "896"),
        ("ra3.xlplus", "8"),
        ("ra3.4xlarge", "32"),
        ("m7i.metal-24xl", "192"),
        ("x9.metal-48xl", "384"),
    ],
)
def test_published_factors(instance_type: str, expected: str) -> None:
    assert normalization_factor(instance_type) == Decimal(expected)


def test_xlarge_factors_scale_with_the_number_in_the_size() -> None:
    """AWS defines ``<n>xlarge`` as n times xlarge, so a table typo breaks this."""
    for size, factor in INSTANCE_SIZE_NORMALIZATION_FACTORS.items():
        multiple = size.removesuffix("xlarge")
        if multiple.isdigit():
            assert factor == 8 * int(multiple), size


def test_every_metal_factor_matches_the_published_value() -> None:
    assert METAL_NORMALIZATION_FACTORS == EXPECTED_METAL_NORMALIZATION_FACTORS
    for instance_type, expected in EXPECTED_METAL_NORMALIZATION_FACTORS.items():
        assert normalization_factor(instance_type) == expected


def test_every_metal_type_has_a_virtualized_equivalent() -> None:
    assert set(EQUIVALENT_VIRTUALIZED_SIZES) == set(METAL_NORMALIZATION_FACTORS)


@pytest.mark.parametrize(
    ("metal", "virtualized"),
    sorted(EQUIVALENT_VIRTUALIZED_SIZES.items()),
)
def test_metal_factor_equals_its_equivalent_virtualized_size(metal: str, virtualized: str) -> None:
    assert normalization_factor(metal) == normalization_factor(virtualized)


@pytest.mark.parametrize("instance_type", ["m5.gigantic", "x9.metal"])
def test_unknown_sizes_raise(instance_type: str) -> None:
    with pytest.raises(ValueError, match="normalization factor"):
        normalization_factor(instance_type)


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


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({}, True),
        ({"scope": RIScope.AVAILABILITY_ZONE, "availability_zone": "us-east-1a"}, False),
        ({"operating_system": "Windows"}, False),
        ({"tenancy": "Dedicated"}, False),
        ({"service": "rds", "instance_type": "db.r5.large", "engine": "mysql"}, True),
        ({"service": "rds", "instance_type": "db.r5.large", "engine": "postgres"}, True),
        ({"service": "rds", "instance_type": "db.r5.large", "engine": "mariadb"}, True),
        ({"service": "rds", "instance_type": "db.r5.large", "engine": "oracle-ee"}, False),
        ({"service": "rds", "instance_type": "db.r5.large", "engine": "sqlserver-ee"}, False),
        ({"service": "rds", "instance_type": "db.r5.large"}, False),
        ({"service": "elasticache", "instance_type": "cache.r6g.large", "engine": "redis"}, True),
        ({"service": "opensearch", "instance_type": "m6g.large.search"}, False),
        ({"service": "redshift", "instance_type": "ra3.4xlarge"}, False),
    ],
)
def test_size_flexibility_rules(overrides: dict[str, object], expected: bool) -> None:
    assert is_size_flexible(_make_ri(**overrides)) is expected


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


def test_normalization_factor_does_not_guess_for_specialized_classes() -> None:
    with pytest.raises(ValueError):
        normalization_factor("db.r5.large.tpc1.mem2x")
