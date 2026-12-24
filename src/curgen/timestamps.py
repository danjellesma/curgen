"""The one time zone rule: CURGen reads and writes UTC.

A scenario time with no zone is UTC, and one with an offset is converted to UTC.
Every timestamp CURGen writes is UTC and ends in ``Z``. The only other zone is
``demand.cadence.timezone``, which affects when usage happens and nothing else.
"""

from __future__ import annotations

from datetime import UTC, datetime

from pydantic import TypeAdapter

__all__ = ["as_utc", "date_input_to_utc", "format_utc"]

_DATETIME = TypeAdapter(datetime)


def as_utc(value: datetime) -> datetime:
    """Return ``value`` as an aware UTC datetime.

    Args:
        value: The datetime to normalize. A naive value is read as UTC.

    Returns:
        The same instant with ``tzinfo=UTC``.
    """
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def format_utc(value: datetime) -> str:
    """Format ``value`` as UTC ISO 8601 with a trailing ``Z``.

    Args:
        value: The datetime to format. A naive value is read as UTC.

    Returns:
        For example ``2024-01-01T00:00:00Z``, with microseconds only when
        ``value`` has them.
    """
    return as_utc(value).isoformat().replace("+00:00", "Z")


def date_input_to_utc(value: object) -> object:
    """Convert a time with an offset, given for a date field, to UTC.

    Pydantic would otherwise drop the offset and keep the local day. Run this
    before date validation: it then accepts the result only when it is UTC
    midnight.

    Args:
        value: The raw input of a ``date`` field.

    Returns:
        The naive UTC datetime for an input that carries an offset, otherwise
        ``value`` unchanged.
    """
    parsed = value
    if isinstance(value, str) and len(value) > len("YYYY-MM-DD"):
        parsed = _DATETIME.validate_python(value)
    if isinstance(parsed, datetime) and parsed.tzinfo is not None:
        return as_utc(parsed).replace(tzinfo=None)
    return value
