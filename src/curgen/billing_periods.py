"""Calendar billing-period helpers shared by the CUR 2.0 and FOCUS renderers.

AWS bills by calendar month, and both renderers partition their output by that
billing period and derive the same per-month invoice ID, so the same month
carries the same invoice in both formats. The helpers live here, format
neutral, rather than in one observer.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime

__all__ = [
    "ISO_FORMAT",
    "billing_period_partition",
    "calendar_billing_periods",
    "invoice_id_for",
]

#: Timestamp format for manifest and time-interval strings (UTC, second
#: precision, ``Z`` suffix), e.g. ``2024-01-01T00:00:00Z``.
ISO_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def _as_utc(timestamp: datetime) -> datetime:
    """Return the timestamp as an aware UTC datetime.

    Naive timestamps (scenario YAMLs without an explicit offset) are
    interpreted as UTC, matching the director's simulation clock.
    """
    if timestamp.tzinfo is None:
        return timestamp.replace(tzinfo=UTC)
    return timestamp.astimezone(UTC)


def calendar_billing_periods(start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
    """Calendar months overlapping the simulation window ``[start, end)``.

    AWS bills by calendar month, and CUR 2.0 partitions its export by that
    billing period. A run ending exactly at a month boundary does not touch
    the next month.

    Args:
        start: Simulation start.
        end: Exclusive simulation end.

    Returns:
        ``(month_start, next_month_start)`` pairs in order, full calendar
        months even when the run covers only part of one. At least one pair.
    """
    month = _as_utc(start).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    end = _as_utc(end)
    periods: list[tuple[datetime, datetime]] = []
    while True:
        following = month.replace(year=month.year + month.month // 12, month=month.month % 12 + 1)
        periods.append((month, following))
        if following >= end:
            return periods
        month = following


#: Default invoice identity for the plain monthly AWS bill.
_DEFAULT_BILL_TYPE = "Anniversary"
_DEFAULT_BILLING_ENTITY = "AWS"


def invoice_id_for(
    seed: int,
    period_start: datetime,
    bill_type: str | None = None,
    billing_entity: str | None = None,
    seller: str | None = None,
) -> str:
    """Deterministic invoice ID for one billing period and invoice identity.

    AWS issues a separate invoice per billing period, bill type, billing entity
    and seller: the plain monthly AWS bill (``Anniversary``, ``AWS``, no seller)
    keeps the ID it always had, and every other combination gets its own stable
    10-digit ID. Shared by the CUR 2.0 and FOCUS renderers so matching rows
    carry the same invoice in both.

    Args:
        seed: The scenario seed.
        period_start: Start of the billing period (first of the month).
        bill_type: ``bill_bill_type`` of the invoice, or ``None`` for the
            default ``Anniversary``.
        billing_entity: ``bill_billing_entity`` of the invoice, or ``None`` for
            the default ``AWS``.
        seller: Marketplace seller of record for a Marketplace invoice, or
            ``None`` for an AWS invoice.

    Returns:
        A stable 10-digit number with no leading zero, derived from the seed,
        the billing period's month and the invoice identity.
    """
    bill_type = bill_type or _DEFAULT_BILL_TYPE
    billing_entity = billing_entity or _DEFAULT_BILLING_ENTITY
    seller = seller or None
    key = f"invoice|{seed}|{period_start:%Y-%m}"
    if (bill_type, billing_entity, seller) != (
        _DEFAULT_BILL_TYPE,
        _DEFAULT_BILLING_ENTITY,
        None,
    ):
        key = f"{key}|{bill_type}|{billing_entity}|{seller or ''}"
    digest = hashlib.sha256(key.encode()).hexdigest()
    return str(1_000_000_000 + int(digest, 16) % 9_000_000_000)


def billing_period_partition(period_start: datetime) -> str:
    """The CUR 2.0 partition directory name for a billing period, e.g. ``BILLING_PERIOD=2024-01``."""
    return f"BILLING_PERIOD={period_start:%Y-%m}"
