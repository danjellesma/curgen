"""Rules for what an S3 bucket bills beyond its stored bytes.

A bucket holds all of its data in one storage class. Which extra charges apply follows from
that class:

- reading from a cold class costs a fee per GB (:data:`RETRIEVAL_CLASSES`);
- a cold class has a minimum storage duration (:data:`MINIMUM_STORAGE_HOURS`), and data that
  leaves it sooner is billed for the rest of it;
- ``INTELLIGENT_TIERING`` divides its data between access tiers (:data:`ACCESS_TIERS`) and
  charges for monitoring each object;
- a lifecycle transition (:data:`LIFECYCLE_TRANSITIONS`) bills one request per object.

Retrieval, access tiers and monitoring are steady usage, so they are slots of the bucket's
billing key. Early deletion and transitions happen once. They are :class:`S3Charge` values in
the last slot of a separate one-hour interval (see
:meth:`curgen.billing_interval.IntervalLedger.record_one_time`), so CUR 2.0, FOCUS and ground
truth all price them from the ledger like any other usage.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Literal, NamedTuple

if TYPE_CHECKING:
    from curgen.models import S3BucketResource

#: Storage classes that bill a fee per GB read. ``DEEP_ARCHIVE`` bills one too, but CURGen has
#: no price for it.
RETRIEVAL_CLASSES = frozenset({"STANDARD_IA", "ONEZONE_IA", "GLACIER_IR", "GLACIER"})

#: Retrieval speeds of ``GLACIER``, the only class that offers a choice. Bulk is free.
RETRIEVAL_SPEEDS = ("standard", "bulk")

#: Minimum storage duration, in hours, of each class CURGen bills early deletion for.
#: ``DEEP_ARCHIVE`` has one of 180 days, but CURGen has no price for it.
MINIMUM_STORAGE_HOURS: dict[str, int] = {
    "STANDARD_IA": 30 * 24,
    "ONEZONE_IA": 30 * 24,
    "GLACIER_IR": 90 * 24,
    "GLACIER": 90 * 24,
}

#: Intelligent-Tiering access tiers, warmest first, as a scenario names them.
ACCESS_TIERS = ("frequent", "infrequent", "archive_instant", "archive", "deep_archive")

#: The classes S3 Lifecycle can move objects into, by the class they are in.
LIFECYCLE_TRANSITIONS: dict[str, frozenset[str]] = {
    "STANDARD": frozenset(
        {
            "STANDARD_IA",
            "INTELLIGENT_TIERING",
            "ONEZONE_IA",
            "GLACIER_IR",
            "GLACIER",
            "DEEP_ARCHIVE",
        }
    ),
    "STANDARD_IA": frozenset(
        {"INTELLIGENT_TIERING", "ONEZONE_IA", "GLACIER_IR", "GLACIER", "DEEP_ARCHIVE"}
    ),
    "INTELLIGENT_TIERING": frozenset({"ONEZONE_IA", "GLACIER_IR", "GLACIER", "DEEP_ARCHIVE"}),
    "ONEZONE_IA": frozenset({"GLACIER", "DEEP_ARCHIVE"}),
    "GLACIER_IR": frozenset({"GLACIER", "DEEP_ARCHIVE"}),
    "GLACIER": frozenset({"DEEP_ARCHIVE"}),
    "DEEP_ARCHIVE": frozenset(),
}

#: Transitions out of ``INTELLIGENT_TIERING`` that data in a colder access tier cannot make.
_BLOCKED_BY_ACCESS_TIER: dict[str, frozenset[str]] = {
    "archive_instant": frozenset({"ONEZONE_IA"}),
    "archive": frozenset({"ONEZONE_IA", "GLACIER_IR"}),
    "deep_archive": frozenset({"ONEZONE_IA", "GLACIER_IR", "GLACIER"}),
}

#: The share of an Intelligent-Tiering bucket's data in each access tier it uses.
AccessTiers = tuple[tuple[str, float], ...]

_HOUR = timedelta(hours=1)
_HOURS_PER_MONTH = Decimal(730)
_BYTES_PER_GB = Decimal(1024**3)
_BASE_SLOTS = 5
_USAGE_SLOTS = 10


class S3Usage(NamedTuple):
    """A bucket's steady usage: the arguments of ``PricingLoader.price_s3``."""

    storage_class: str
    storage_gb: float
    data_transfer_gb: float = 0.0
    retrieval_gb: float = 0.0
    retrieval_speed: str = "standard"
    access_tiers: AccessTiers = ()
    monitored_objects: int = 0


class S3Charge(NamedTuple):
    """Something a bucket is billed for once.

    Attributes:
        kind: ``early_delete`` or ``lifecycle_transition``.
        storage_class: The class the data left early, or the class it moved into.
        quantity: GB-months of unmet minimum duration, or transition requests.
    """

    kind: Literal["early_delete", "lifecycle_transition"]
    storage_class: str
    quantity: Decimal


def usage_key_slots(bucket: S3BucketResource) -> tuple[Any, ...]:
    """Return the billing key slots a bucket needs after its storage class and bytes.

    Slots are added only when they are billed, so a bucket that only stores data, or also
    sends some to the internet, keeps its short key.
    """
    monitored = bucket.object_count if bucket.storage_class == "INTELLIGENT_TIERING" else 0
    if bucket.retrieval_gb > 0 or bucket.access_tiers or monitored:
        return (
            bucket.data_transfer_gb,
            bucket.retrieval_gb,
            bucket.retrieval_speed,
            bucket.access_tiers,
            monitored,
        )
    return (bucket.data_transfer_gb,) if bucket.data_transfer_gb > 0 else ()


def usage_from_key(key: tuple[Any, ...]) -> S3Usage:
    """Read a bucket's steady usage back from its billing key."""
    storage_gb = (int(key[4]) if len(key) > 4 else 0) / (1024.0**3)
    storage_class = str(key[3]) if len(key) > 3 else "STANDARD"
    return S3Usage(storage_class, storage_gb, *key[_BASE_SLOTS:_USAGE_SLOTS])


def charges_key(key: tuple[Any, ...], charges: Iterable[S3Charge]) -> tuple[Any, ...]:
    """Return the billing key of an interval that bills only ``charges``."""
    return (*key[: _BASE_SLOTS - 1], 0, 0.0, 0.0, "standard", (), 0, tuple(charges))


def charges_from_key(key: tuple[Any, ...]) -> tuple[S3Charge, ...]:
    """Return the one-time charges of a billing key; empty for steady usage."""
    return key[_USAGE_SLOTS] if len(key) > _USAGE_SLOTS else ()


def merge_charges(*groups: Iterable[S3Charge]) -> tuple[S3Charge, ...]:
    """Add up charges of one kind and class, so that each meter has one row in an hour."""
    totals: dict[tuple[Literal["early_delete", "lifecycle_transition"], str], Decimal] = {}
    for charge in (charge for group in groups for charge in group):
        meter = (charge.kind, charge.storage_class)
        totals[meter] = totals.get(meter, Decimal(0)) + charge.quantity
    return tuple(S3Charge(kind, name, quantity) for (kind, name), quantity in totals.items())


def normalize_access_tiers(shares: Mapping[str, float] | None) -> AccessTiers:
    """Return the used access tiers, warmest first; empty when all data is in the first."""
    if not shares:
        return ()
    used = tuple((tier, float(shares[tier])) for tier in ACCESS_TIERS if shares.get(tier))
    return () if len(used) == 1 and used[0][0] == ACCESS_TIERS[0] else used


def access_tiers_error(shares: Mapping[str, float]) -> str | None:
    """Return why ``shares`` does not divide a bucket between access tiers, if it does not."""
    unknown = sorted(set(shares) - set(ACCESS_TIERS))
    if unknown:
        return f"unknown access tier(s) {', '.join(unknown)}; use {', '.join(ACCESS_TIERS)}"
    if any(not 0 <= share <= 1 for share in shares.values()):
        return "each access_tiers share must be between 0 and 1"
    total = sum((Decimal(str(share)) for share in shares.values()), Decimal(0))
    if abs(total - 1) > Decimal("1e-9"):
        return f"access_tiers shares must add up to 1, got {total}"
    return None


def access_error(
    storage_class: str,
    *,
    retrieval_gb: float | None = None,
    retrieval_speed: str | None = None,
    access_tiers: Mapping[str, float] | None = None,
) -> str | None:
    """Return why a bucket of ``storage_class`` cannot be read as described, if it cannot."""
    if retrieval_gb and storage_class not in RETRIEVAL_CLASSES:
        reason = (
            "CURGen has no retrieval price for it"
            if storage_class == "DEEP_ARCHIVE"
            else "AWS charges no retrieval fee for it"
        )
        return f"retrieval_gb does not apply to {storage_class}: {reason}"
    if retrieval_speed is not None and storage_class != "GLACIER":
        return f"retrieval_speed applies to GLACIER only, not {storage_class}"
    if access_tiers is not None and storage_class != "INTELLIGENT_TIERING":
        return f"access_tiers applies to INTELLIGENT_TIERING only, not {storage_class}"
    return None


def can_transition(storage_class: str, access_tiers: AccessTiers, target: str) -> bool:
    """Whether S3 Lifecycle can move a bucket's data into ``target``."""
    return target in LIFECYCLE_TRANSITIONS[storage_class] and not any(
        target in _BLOCKED_BY_ACCESS_TIER.get(tier, ()) for tier, _ in access_tiers
    )


class YoungData:
    """The part of a bucket's data that has not met its class's minimum storage duration.

    Data is kept as lots of bytes with the hour they started billing in the class. Bytes in no
    lot are past the minimum, which is how data stored before the simulation starts counts.
    Data leaves oldest first, as an expiration rule deletes it.

    Args:
        stored_bytes: Bytes already stored that are past the minimum.
    """

    def __init__(self, stored_bytes: int = 0) -> None:
        self._stored = stored_bytes
        self._lots: deque[tuple[datetime, int]] = deque()

    def grow(self, storage_class: str, stored_bytes: int, hour: datetime) -> None:
        """Record data that arrived, if the bucket now holds more than it ever has.

        The demand curve calls this. Its daily noise also lowers a bucket's size a little, and
        that is not a deletion, so a smaller amount changes nothing.

        Args:
            storage_class: The class the data is in.
            stored_bytes: Bytes stored now.
            hour: The first hour billed at that amount.
        """
        arrived = stored_bytes - self._stored
        if arrived > 0:
            self._stored = stored_bytes
            if storage_class in MINIMUM_STORAGE_HOURS:
                self._lots.append((hour, arrived))

    def shrink(
        self, storage_class: str, before: int, after: int, hour: datetime
    ) -> S3Charge | None:
        """Record data that left the class and return what leaving early costs.

        Args:
            storage_class: The class the data was in.
            before: Bytes stored before the change.
            after: Bytes of it still in the class.
            hour: The first hour that no longer bills the data that left.

        Returns:
            The early-delete charge, or ``None`` when nothing left early.
        """
        minimum = MINIMUM_STORAGE_HOURS.get(storage_class, 0)
        while self._lots and hour - self._lots[0][0] >= minimum * _HOUR:
            self._lots.popleft()
        self._take(self._stored - before)
        unmet_byte_hours = sum(
            size * (minimum - (hour - since) // _HOUR) for since, size in self._take(before - after)
        )
        if not unmet_byte_hours:
            return None
        quantity = Decimal(unmet_byte_hours) / _BYTES_PER_GB / _HOURS_PER_MONTH
        return S3Charge("early_delete", storage_class, quantity)

    def _take(self, leaving: int) -> list[tuple[datetime, int]]:
        """Remove the oldest ``leaving`` bytes and return the lots that were still young."""
        past_minimum = self._stored - sum(size for _, size in self._lots)
        self._stored -= leaving
        leaving -= min(leaving, past_minimum)
        taken: list[tuple[datetime, int]] = []
        while leaving:
            since, size = self._lots.popleft()
            gone = min(size, leaving)
            leaving -= gone
            taken.append((since, gone))
            if gone < size:
                self._lots.appendleft((since, size - gone))
        return taken
