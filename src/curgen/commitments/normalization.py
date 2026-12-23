"""AWS instance-size normalization for commitment matching.

Reserved Instances and Savings Plans are matched against usage in AWS's own
NormalizationSizeFactor units, so that a commitment bought for one size within
a family can cover a proportional mix of other sizes. This module is the single
source of truth for that table and for the rules that say when size
flexibility applies.

Metal instance types do not follow the ``<size>`` suffix convention, so they
are listed by full instance type. Instance types that OpenSearch publishes with
a trailing ``.search`` suffix parse like their EC2 counterparts.
"""

from __future__ import annotations

import re
from decimal import Decimal
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from curgen.commitments.models import ReservedInstanceCommitment

#: AWS NormalizationSizeFactor for the standard ``<family>.<size>`` suffix.
INSTANCE_SIZE_NORMALIZATION_FACTORS: dict[str, Decimal] = {
    "nano": Decimal("0.25"),
    "micro": Decimal("0.5"),
    "small": Decimal("1"),
    "medium": Decimal("2"),
    "large": Decimal("4"),
    "xlarge": Decimal("8"),
    "2xlarge": Decimal("16"),
    "3xlarge": Decimal("24"),
    "4xlarge": Decimal("32"),
    "6xlarge": Decimal("48"),
    "8xlarge": Decimal("64"),
    "9xlarge": Decimal("72"),
    "10xlarge": Decimal("80"),
    "12xlarge": Decimal("96"),
    "16xlarge": Decimal("128"),
    "18xlarge": Decimal("144"),
    "24xlarge": Decimal("192"),
    "32xlarge": Decimal("256"),
    "48xlarge": Decimal("384"),
    "56xlarge": Decimal("448"),
    "64xlarge": Decimal("512"),
    "96xlarge": Decimal("768"),
    "112xlarge": Decimal("896"),
    "xlplus": Decimal("8"),
}

#: AWS NormalizationSizeFactor for bare metal instance types, keyed by instance
#: type. Each value is the full factor AWS publishes, equal to its equivalent
#: virtualized size (for example ``m5.metal`` matches ``m5.24xlarge``).
METAL_NORMALIZATION_FACTORS: dict[str, Decimal] = {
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

#: Metal suffixes AWS publishes with an explicit size, e.g. ``metal-24xl``.
_METAL_SIZE_PATTERN = re.compile(r"metal-(\d+)xl")

#: OpenSearch publishes some node types with a trailing search-engine suffix.
_OPENSEARCH_SUFFIX = ".search"

#: Multiplier applied to RDS usage for Multi-AZ deployments.
_RDS_MULTI_AZ_MULTIPLIER = Decimal("2")

#: One xlarge is eight units under the base instance-size convention.
_NORMALIZATION_UNITS_PER_XLARGE = Decimal("8")


def parse_instance_family_and_size(instance_type: str) -> tuple[str, str]:
    """Split an AWS instance type into its family and size.

    A trailing ``.search`` segment (as OpenSearch publishes) is removed first,
    then the string is split on its last ``.`` so that prefixed families such
    as ``db.r5`` and ``cache.r6g`` keep their prefix.

    Args:
        instance_type: An AWS instance type, node type or database class, e.g.
            ``m5.large``, ``db.r5.xlarge``, ``cache.r6g.large`` or
            ``m6g.large.search``.

    Returns:
        A ``(family, size)`` pair, for example ``("db.r5", "xlarge")``.

    Raises:
        ValueError: If the value is empty or does not have a
            ``<family>.<size>`` shape.
    """
    value = instance_type.strip()
    if not value:
        raise ValueError("instance type must not be empty")
    if value.endswith(_OPENSEARCH_SUFFIX):
        value = value[: -len(_OPENSEARCH_SUFFIX)]
    family, separator, size = value.rpartition(".")
    if not separator or not family or not size:
        raise ValueError(f"instance type {instance_type!r} is not '<family>.<size>'")
    return family, size


def normalization_factor(instance_type: str, *, override: Decimal | None = None) -> Decimal:
    """Return the AWS NormalizationSizeFactor for an instance type.

    Args:
        instance_type: An AWS instance type, node type or database class.
        override: Optional caller-supplied factor. When given it wins, but it
            must be strictly positive.

    Returns:
        The normalization factor in normalized units.

    Raises:
        ValueError: If the override is not strictly positive, the instance
            type cannot be parsed, or its size has no published factor.
    """
    if override is not None:
        if override <= 0:
            raise ValueError(f"normalization factor override must be positive, got {override}")
        return override

    _, size = parse_instance_family_and_size(instance_type)
    factor = INSTANCE_SIZE_NORMALIZATION_FACTORS.get(size)
    if factor is not None:
        return factor
    if size == "metal":
        metal_factor = METAL_NORMALIZATION_FACTORS.get(instance_type.strip())
        if metal_factor is None:
            raise ValueError(f"no metal normalization factor for instance type {instance_type!r}")
        return metal_factor

    match = _METAL_SIZE_PATTERN.fullmatch(size)
    if match is not None:
        return Decimal(match.group(1)) * _NORMALIZATION_UNITS_PER_XLARGE

    raise ValueError(
        f"no normalization factor for size {size!r} of instance type {instance_type!r}"
    )


def is_size_flexible(ri: ReservedInstanceCommitment) -> bool:
    """Report whether a Reserved Instance can cover other sizes in its family.

    Args:
        ri: The Reserved Instance commitment to inspect.

    Returns:
        True when AWS allows the commitment to apply across instance sizes
        within the same family, False otherwise.
    """
    # Imported here rather than at module scope: models imports this module.
    from curgen.commitments.models import RIScope

    if ri.service == "ec2":
        return (
            ri.scope is RIScope.REGION
            and (ri.operating_system or "").lower() == "linux"
            and (ri.tenancy or "").lower() == "shared"
        )
    if ri.service == "rds":
        return (ri.engine or "").lower() in {"mysql", "postgres", "mariadb"}
    # AWS publishes normalization factors for every ElastiCache RI, so the
    # reservation flexes across node sizes within its family and engine.
    # OpenSearch and Redshift RIs are tied to the exact node type.
    return ri.service == "elasticache"


def rds_multi_az_multiplier(multi_az: bool) -> Decimal:
    """Return the normalized-unit multiplier for an RDS deployment.

    Args:
        multi_az: Whether the deployment spans two Availability Zones.

    Returns:
        ``Decimal("2")`` for Multi-AZ, ``Decimal("1")`` otherwise.
    """
    if multi_az:
        return _RDS_MULTI_AZ_MULTIPLIER
    return Decimal("1")


def unit_normalization_factor(
    service: str, instance_type: str, *, multi_az: bool = False
) -> Decimal:
    """Return the normalized units one reservation unit covers for a service.

    This is the allocation-time variant of :func:`normalization_factor`: a
    specialized instance type with no standard size entry -- the RDS
    ``db.r5.large.tpc1.mem2x`` class, for example -- contributes one unit
    instead of raising, so an RI carrying an explicit rate override never fails
    to allocate. :func:`normalization_factor` itself still raises for malformed
    or unpublished input; only this helper absorbs a missing factor.

    Args:
        service: The CURGen service code carried by the commitment or usage row.
        instance_type: The instance, node or database class.
        multi_az: Whether an RDS deployment spans two Availability Zones.

    Returns:
        The AWS NormalizationSizeFactor, doubled for RDS Multi-AZ deployments,
        or ``Decimal("1")`` when the instance type publishes no factor.
    """
    try:
        factor = normalization_factor(instance_type)
    except ValueError:
        factor = Decimal("1")
    if service == "rds":
        return factor * rds_multi_az_multiplier(multi_az)
    return factor
