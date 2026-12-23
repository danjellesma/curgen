"""Scenario-declared EC2 Spot pricing.

AWS Spot prices are not in the bundled on-demand price list: AWS publishes them
only through the Spot price feed and the EC2 API, not the Price List offer files
CURGen imports. A scenario therefore *declares* its Spot pricing explicitly.
There is no built-in default discount, because CURGen will not invent a Spot
price it cannot source.

The rate for one instance type is the on-demand rate (including the operating
system and tenancy premium) multiplied by ``1 - discount``. When
``price_variation_percent`` is positive, the rate also moves once per UTC day by
a deterministic factor in ``[1 - v, 1 + v]`` derived from a hash of
``(seed, region, instance_type, date)``. That factor never reads a random
generator, so it cannot shift the simulation's resource IDs or depend on
iteration order.

The daily multiplier is quantized to ten decimal places and clamped strictly
below ``1.0``, so a small declared discount combined with a wide variation can
never push a Spot rate to or above the on-demand rate.

Spot Instance interruption is deliberately not modelled with AWS's partial-hour
billing rules: an interruption terminates the instance and its billing stops at
the next hour boundary, like any other termination.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal

from pydantic import BaseModel, ConfigDict, Field, field_validator

#: Number of discrete steps the deterministic daily variation factor takes in
#: each direction. A fixed resolution keeps the hash factor reproducible and
#: its decimal representation short.
_VARIATION_STEPS = 1_000_000

#: Scale of the stored daily rate multiplier (ten decimal places, matching the
#: rate precision every CURGen renderer writes).
_MULTIPLIER_QUANTUM = Decimal("0.0000000001")

#: Highest multiplier allowed for Spot, strictly below the on-demand rate.
_MAX_SPOT_MULTIPLIER = Decimal("0.9999999999")

#: Domain tag mixed into the daily variation hash.
_VARIATION_DOMAIN = "curgen.spot.variation"


class SpotConfig(BaseModel):
    """The top-level ``spot:`` scenario block.

    Attributes:
        discount_percent: Percentage off the on-demand rate for the same
            instance type, operating system and region. Must be greater than 0
            and less than 100.
        instance_types: Optional per-instance-type discount overrides, same
            bounds as ``discount_percent``.
        price_variation_percent: Optional daily price movement, ``0-50``. The
            daily factor lies in ``[1 - v, 1 + v]``. Defaults to 0 (a flat
            Spot rate).
    """

    model_config = ConfigDict(extra="forbid")

    discount_percent: float = Field(
        ...,
        gt=0,
        lt=100,
        description="Percentage off the on-demand rate for Spot, greater than 0 and less than 100",
    )
    instance_types: dict[str, float] = Field(
        default_factory=dict,
        description="Per-instance-type discount percentage overrides",
    )
    price_variation_percent: float = Field(
        default=0.0,
        ge=0,
        le=50,
        description="Daily Spot price movement bound in percent, 0-50",
    )

    @field_validator("instance_types")
    @classmethod
    def validate_instance_type_discounts(cls, v: dict[str, float]) -> dict[str, float]:
        """Reject an override outside ``0 < percent < 100`` or an empty key."""
        for instance_type, percent in v.items():
            if not instance_type.strip():
                raise ValueError("spot.instance_types keys must be non-empty instance types")
            if not 0 < percent < 100:
                raise ValueError(
                    f"spot.instance_types[{instance_type!r}] is {percent}, but a discount "
                    "percentage must be greater than 0 and less than 100"
                )
        return v

    def discount_fraction(self, instance_type: str) -> Decimal:
        """Return the discount fraction (0-1) for one instance type.

        Args:
            instance_type: The EC2 instance type, e.g. ``m5.large``.

        Returns:
            The declared discount as a fraction off the on-demand rate.
        """
        percent = self.instance_types.get(instance_type, self.discount_percent)
        return Decimal(str(percent)) / Decimal(100)

    def daily_factor(self, seed: int, region: str, instance_type: str, day: date) -> Decimal:
        """Return the deterministic daily variation factor for one type.

        Args:
            seed: The scenario seed.
            region: AWS region code.
            instance_type: EC2 instance type.
            day: UTC date the price applies to.

        Returns:
            A factor in ``[1 - v, 1 + v]`` (exactly ``1`` when variation is 0).
        """
        variation = Decimal(str(self.price_variation_percent)) / Decimal(100)
        if variation == 0:
            return Decimal(1)
        payload = f"{_VARIATION_DOMAIN}:{seed}:{region}:{instance_type}:{day.isoformat()}"
        digest = hashlib.sha256(payload.encode("utf-8")).digest()
        offset = int.from_bytes(digest[:8], "big") % (2 * _VARIATION_STEPS + 1) - _VARIATION_STEPS
        unit = Decimal(offset) / Decimal(_VARIATION_STEPS)
        return Decimal(1) + variation * unit

    def price_multiplier(self, seed: int, region: str, instance_type: str, day: date) -> Decimal:
        """Return the full multiplier to apply to the on-demand rate.

        The multiplier is ``(1 - discount) * daily_factor``, quantized to ten
        decimal places and clamped strictly below 1 so Spot stays cheaper than
        on-demand even when a wide variation outruns a small discount.

        Args:
            seed: The scenario seed.
            region: AWS region code.
            instance_type: EC2 instance type.
            day: UTC date the price applies to.

        Returns:
            The multiplier, quantized to ten decimal places and in ``(0, 1)``.
        """
        base = Decimal(1) - self.discount_fraction(instance_type)
        factor = self.daily_factor(seed, region, instance_type, day)
        multiplier = (base * factor).quantize(_MULTIPLIER_QUANTUM, rounding=ROUND_HALF_UP)
        if multiplier >= Decimal(1):
            multiplier = _MAX_SPOT_MULTIPLIER
        if multiplier <= Decimal(0):
            # discount_percent < 100 and variation <= 50 keep this unreachable;
            # guard the invariant anyway.
            multiplier = _MULTIPLIER_QUANTUM
        return multiplier


def utc_date(timestamp: datetime) -> date:
    """Return the UTC calendar date of ``timestamp``.

    Naive timestamps are interpreted as UTC, matching the simulation clock and
    every observer's timestamp handling.

    Args:
        timestamp: A simulation timestamp, naive or timezone-aware.

    Returns:
        The UTC date.
    """
    if timestamp.tzinfo is None:
        return timestamp.date()
    return timestamp.astimezone(UTC).date()
