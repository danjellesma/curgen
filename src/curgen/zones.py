"""Availability Zone placement for zonal resources.

Every zonal resource bills in one Availability Zone of its region. The zone is either
pinned by the scenario (``availability_zone`` on a baseline resource group or a scripted
launch) or derived from the resource ID. Resource IDs come from the seeded world RNG, so
the derived zone is fixed by the seed, spreads resources across the region's zones, and
never consumes a random draw (adding zones does not shift any other seeded value).

Every renderer (CUR 2.0, FOCUS, ground truth, commitment allocation) resolves zones
through :func:`resolve_availability_zone`, so a zonal RI matches the same usage
everywhere.
"""

from __future__ import annotations

import hashlib

__all__ = [
    "DEFAULT_ZONE_SUFFIXES",
    "REGION_ZONE_SUFFIXES",
    "default_availability_zone",
    "region_availability_zones",
    "resolve_availability_zone",
    "validate_availability_zone",
]

#: Zone suffixes for a region absent from :data:`REGION_ZONE_SUFFIXES`.
DEFAULT_ZONE_SUFFIXES: tuple[str, ...] = ("a", "b", "c")

#: Regions whose zone letters differ from :data:`DEFAULT_ZONE_SUFFIXES`. AWS maps zone
#: names to physical zones per account, so these are the names an account sees, not
#: physical zone IDs.
REGION_ZONE_SUFFIXES: dict[str, tuple[str, ...]] = {
    "us-east-1": ("a", "b", "c", "d", "e", "f"),
    "us-west-1": ("a", "c"),
    "us-west-2": ("a", "b", "c", "d"),
    "ca-central-1": ("a", "b", "d"),
    "ap-northeast-1": ("a", "c", "d"),
    "ap-northeast-2": ("a", "b", "c", "d"),
}


def region_availability_zones(region: str) -> tuple[str, ...]:
    """Return the Availability Zone names of a region, in order.

    Args:
        region: An AWS region code, e.g. ``"us-east-1"``.

    Returns:
        Full zone names, e.g. ``("us-east-1a", ..., "us-east-1f")``.
    """
    suffixes = REGION_ZONE_SUFFIXES.get(region, DEFAULT_ZONE_SUFFIXES)
    return tuple(f"{region}{suffix}" for suffix in suffixes)


def default_availability_zone(resource_id: str, region: str) -> str:
    """Return the seed-derived zone of a resource with no pinned zone.

    Uses a stable digest of the resource ID (never Python's salted ``hash``), so the
    result does not depend on ``PYTHONHASHSEED``.

    Args:
        resource_id: The resource's ID.
        region: The resource's region code.

    Returns:
        One of :func:`region_availability_zones` for ``region``.
    """
    zones = region_availability_zones(region)
    digest = hashlib.sha256(resource_id.encode("utf-8")).digest()
    return zones[int.from_bytes(digest[:8], "big") % len(zones)]


def resolve_availability_zone(resource_id: str, region: str, pinned: str | None) -> str | None:
    """Return the zone a zonal resource bills in.

    Callers decide whether the row is zonal (by product code or resource type); this
    only decides which zone. An Aurora cluster bills under the same product code as its
    zonal instances but its volume spans three zones, so it never has one.

    Args:
        resource_id: The resource's ID.
        region: The resource's region code. An empty region has no zone.
        pinned: The scenario-pinned zone, or ``None`` to derive one.

    Returns:
        ``pinned`` if set, else the seed-derived zone. ``None`` without a region, for an
        Aurora cluster, or for an EBS snapshot, which is stored in a region, not a zone.
    """
    if resource_id.startswith("arn:aws:rds:") and ":cluster:" in resource_id:
        return None
    if pinned:
        return pinned
    if not region or "::snapshot/" in resource_id:
        return None
    return default_availability_zone(resource_id, region)


def validate_availability_zone(zone: str, region: str) -> str:
    """Check that ``zone`` is one of ``region``'s Availability Zones.

    Args:
        zone: The zone name from the scenario, e.g. ``"us-east-1b"``.
        region: The region the resource is placed in.

    Returns:
        ``zone`` unchanged.

    Raises:
        ValueError: If ``zone`` is not a zone of ``region``.
    """
    zones = region_availability_zones(region)
    if zone not in zones:
        raise ValueError(
            f"availability_zone {zone!r} is not a zone of region {region!r}. "
            f"Its zones: {', '.join(zones)}."
        )
    return zone
