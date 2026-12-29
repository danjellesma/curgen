"""Convertible Reserved Instance exchanges.

AWS lets the owner of a convertible EC2 Reserved Instance swap it for another
convertible configuration of equal or higher value. The value of a reservation
is what is left of it: the unamortized upfront payment plus the hourly payments
still due. The new reservation's count is the smallest whole number whose value
is at least the value given up, and when its upfront payment is more than the
upfront payment given up, the difference is charged once as a true-up.

:func:`quote_exchange` is a pure function of its inputs. The director resolves
the scenario event into an :class:`ExchangeTarget`, asks for a quote and
registers the result in the commitment ledger.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import ROUND_CEILING, Decimal

from curgen.commitments.models import (
    PaymentOption,
    ReservedInstanceCommitment,
    RIExchange,
    RIOfferingClass,
    RIScope,
    to_utc,
)
from curgen.commitments.pricing import CommitmentRates

_ZERO = Decimal("0")

#: AWS refuses to exchange a reservation in the last day of its term.
MIN_REMAINING = timedelta(hours=24)

#: Values are compared to this precision before the count is rounded up, so a
#: rounding error in a division cannot buy one more reservation.
_RATIO_PRECISION = Decimal("0.000001")


class ReservationExchangeError(ValueError):
    """An exchange AWS would not accept, or one that has no published price."""


@dataclass(frozen=True)
class ExchangeTarget:
    """The configuration a scenario asks for. ``None`` keeps the first source's."""

    instance_type: str | None = None
    operating_system: str | None = None
    tenancy: str | None = None
    scope: RIScope | None = None
    availability_zone: str | None = None
    payment_option: PaymentOption | None = None
    discount_rate: Decimal | None = None
    effective_rate: Decimal | None = None


#: Prices one reservation, or returns ``None`` when it has no published rate.
type RateLookup = Callable[[ReservedInstanceCommitment], CommitmentRates | None]


def _hours_between(start: datetime, end: datetime) -> int:
    """Return the whole hours from ``start`` to ``end``."""
    return int((end - start) / timedelta(hours=1))


def _check_sources(sources: Sequence[ReservedInstanceCommitment], timestamp: datetime) -> None:
    """Raise when any source cannot be exchanged at ``timestamp``."""
    first = sources[0]
    for source in sources:
        label = repr(source.name or source.commitment_id)
        if source.service != "ec2":
            raise ReservationExchangeError(
                f"{label} is a {source.service} reservation; only ec2 reservations can be exchanged"
            )
        if source.offering_class is not RIOfferingClass.CONVERTIBLE:
            raise ReservationExchangeError(
                f"{label} is a standard reservation; only convertible reservations can be exchanged"
            )
        if not source.start_time < timestamp < source.end_time:
            raise ReservationExchangeError(f"{label} is not active")
        if source.end_time - timestamp < MIN_REMAINING:
            raise ReservationExchangeError(f"{label} has less than 24 hours left")
        if source.region != first.region:
            raise ReservationExchangeError("the reservations are in different regions")
        if source.owner_account_id != first.owner_account_id:
            raise ReservationExchangeError("the reservations have different owner accounts")


def _payment_option(
    sources: Sequence[ReservedInstanceCommitment], requested: PaymentOption | None
) -> PaymentOption:
    """Return the new reservation's payment option, checking AWS's rule.

    A reservation that was paid for upfront cannot become No Upfront. Without a
    request the new reservation is paid for as the first source with an upfront
    payment was, or No Upfront when none had one.
    """
    upfront = [s for s in sources if s.payment_option is not PaymentOption.NO_UPFRONT]
    if requested is None:
        return upfront[0].payment_option if upfront else PaymentOption.NO_UPFRONT
    if upfront and requested is PaymentOption.NO_UPFRONT:
        raise ReservationExchangeError(
            f"a reservation paid {upfront[0].payment_option.value} cannot be exchanged for "
            "No Upfront"
        )
    return requested


def quote_exchange(
    sources: Sequence[ReservedInstanceCommitment],
    target: ExchangeTarget,
    *,
    commitment_id: str,
    arn: str,
    subscription_id: str,
    name: str | None,
    tags: dict[str, str],
    timestamp: datetime,
    rates_for: RateLookup,
) -> ReservedInstanceCommitment:
    """Build the reservation an exchange returns.

    Args:
        sources: The reservations given up, in the order the scenario names them.
        target: The configuration asked for.
        commitment_id: The new reservation's ID.
        arn: The new reservation's ARN.
        subscription_id: The new reservation's subscription ID.
        name: The new reservation's name.
        tags: The new reservation's tags.
        timestamp: When the exchange happens. Normalized to UTC.
        rates_for: Prices a reservation.

    Returns:
        The new reservation. It starts at ``timestamp``, ends when the last
        source would have ended, and carries the exchange's figures in
        ``exchange``.

    Raises:
        ReservationExchangeError: If AWS would refuse the exchange, or a
            reservation has no price.
    """
    timestamp = to_utc(timestamp)
    if not sources:
        raise ReservationExchangeError("no reservation to exchange was named")
    if len({source.commitment_id for source in sources}) != len(sources):
        raise ReservationExchangeError("the same reservation is named twice")
    _check_sources(sources, timestamp)

    first = sources[0]
    scope = target.scope
    if scope is None:
        scope = RIScope.AVAILABILITY_ZONE if target.availability_zone else first.scope
    zone = target.availability_zone or first.availability_zone
    if scope is RIScope.REGION:
        if target.availability_zone:
            raise ReservationExchangeError(
                "availability_zone is only valid for Availability Zone scope"
            )
        zone = None
    elif zone is None:
        raise ReservationExchangeError("availability_zone is required for Availability Zone scope")

    end_time = max(source.end_time for source in sources)
    lease_hours = _hours_between(timestamp, end_time)

    source_value = _ZERO
    source_upfront = _ZERO
    for source in sources:
        rates = rates_for(source)
        if rates is None:
            raise ReservationExchangeError(
                f"{source.name or source.commitment_id!r} has no published price to value it by"
            )
        hours = _hours_between(timestamp, source.end_time)
        upfront = rates.hourly_upfront_amortization * hours * source.count
        source_upfront += upfront
        source_value += upfront + rates.hourly_recurring_fee * hours * source.count

    def build(count: int, exchange: RIExchange | None) -> ReservedInstanceCommitment:
        return ReservedInstanceCommitment(
            commitment_id=commitment_id,
            arn=arn,
            subscription_id=subscription_id,
            name=name,
            owner_account_id=first.owner_account_id,
            service=first.service,
            region=first.region,
            scope=scope,
            availability_zone=zone,
            instance_type=target.instance_type or first.instance_type,
            operating_system=target.operating_system or first.operating_system,
            tenancy=target.tenancy or first.tenancy,
            offering_class=RIOfferingClass.CONVERTIBLE,
            term=max((source.term for source in sources), key=lambda term: term.hours),
            payment_option=_payment_option(sources, target.payment_option),
            count=count,
            start_time=timestamp,
            end_time=end_time,
            sharing_enabled=first.sharing_enabled,
            discount_rate=target.discount_rate,
            effective_rate=target.effective_rate,
            tags=tags,
            exchange=exchange,
        )

    unit = build(1, None)
    if len(sources) == 1 and _configuration(unit) == _configuration(first):
        raise ReservationExchangeError("the exchange does not change the reservation")
    unit_rates = rates_for(unit)
    if unit_rates is None:
        raise ReservationExchangeError(
            f"no convertible {unit.term.value} {unit.payment_option.value} price is published for "
            f"{unit.instance_type} ({unit.operating_system}, {unit.tenancy}) in {unit.region}"
        )
    unit_upfront = unit_rates.hourly_upfront_amortization * lease_hours
    unit_value = unit_upfront + unit_rates.hourly_recurring_fee * lease_hours
    ratio = (source_value / unit_value).quantize(_RATIO_PRECISION)
    count = max(1, int(ratio.to_integral_value(rounding=ROUND_CEILING)))

    true_up = max(_ZERO, unit_upfront * count - source_upfront)
    return build(
        count,
        RIExchange(
            source_commitment_ids=tuple(source.commitment_id for source in sources),
            lease_hours=lease_hours,
            source_value=source_value,
            source_upfront_value=source_upfront,
            target_value=unit_value * count,
            target_upfront_value=unit_upfront * count,
            true_up=true_up,
        ),
    )


def _configuration(ri: ReservedInstanceCommitment) -> tuple[object, ...]:
    """Return what an exchange can change about a reservation, apart from its count."""
    return (
        ri.instance_type,
        ri.operating_system,
        ri.tenancy,
        ri.scope,
        ri.availability_zone,
        ri.payment_option,
    )
