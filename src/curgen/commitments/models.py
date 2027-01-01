"""Commitment models for CURGen.

This module defines the two AWS commitment kinds a scenario can purchase --
Reserved Instances and Savings Plans -- along with the enums that describe
them, deterministic identifier helpers, and the ledger that tracks active
commitments over simulated time.

All models are frozen Pydantic v2 models: a commitment is immutable once
purchased, and lifecycle changes go through :class:`CommitmentLedger` so the
purchase order is preserved.
"""

from __future__ import annotations

import random
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from curgen.commitments.normalization import parse_instance_family_and_size

#: Services that can be covered by a Reserved Instance.
RI_SERVICES: frozenset[str] = frozenset(
    {"ec2", "rds", "elasticache", "opensearch", "redshift", "dynamodb"}
)

#: DynamoDB reserves read or write capacity units rather than instances. The
#: ``instance_type`` of a DynamoDB commitment is what AWS writes after
#: ``HeavyUsage:`` in the usage type, mapped here to the unit it reserves.
DYNAMODB_CAPACITY_UNITS: dict[str, str] = {
    "dynamodb.read": "ReadCapacityUnit-Hrs",
    "dynamodb.write": "WriteCapacityUnit-Hrs",
}

#: AWS sells DynamoDB reserved capacity in blocks of this many capacity units.
DYNAMODB_CAPACITY_BLOCK = 100

#: ARN service segments that differ from CURGen's service code.
_ARN_SERVICE_SEGMENT: dict[str, str] = {"opensearch": "es"}

#: RDS deployment options AWS publishes.
RDS_DEPLOYMENT_OPTIONS: frozenset[str] = frozenset({"Single-AZ", "Multi-AZ"})


class CommitmentFamily(StrEnum):
    """The two kinds of commitment CURGen models."""

    RESERVED_INSTANCE = "reserved_instance"
    SAVINGS_PLAN = "savings_plan"


class CommitmentTerm(StrEnum):
    """Commitment lease lengths, as AWS names them."""

    ONE_YEAR = "1yr"
    THREE_YEAR = "3yr"

    @property
    def hours(self) -> int:
        """Number of hours in the term (8760 for 1yr, 26280 for 3yr)."""
        if self is CommitmentTerm.ONE_YEAR:
            return 8760
        return 26280


class PaymentOption(StrEnum):
    """AWS payment options for a commitment."""

    ALL_UPFRONT = "All Upfront"
    PARTIAL_UPFRONT = "Partial Upfront"
    NO_UPFRONT = "No Upfront"
    #: AWS's older name for an upfront fee plus an hourly fee. The price list
    #: still sells DynamoDB reserved capacity under it, and nothing else CURGen models.
    HEAVY_UTILIZATION = "Heavy Utilization"


def default_payment_option(service: str) -> PaymentOption:
    """Return the payment option a Reserved Instance has when none is declared."""
    if service == "dynamodb":
        return PaymentOption.HEAVY_UTILIZATION
    return PaymentOption.NO_UPFRONT


class RIOfferingClass(StrEnum):
    """Reserved Instance offering classes."""

    STANDARD = "standard"
    CONVERTIBLE = "convertible"


class RIScope(StrEnum):
    """Whether a Reserved Instance applies regionally or to one Availability Zone."""

    REGION = "Region"
    AVAILABILITY_ZONE = "Availability Zone"


class SavingsPlanOfferingType(StrEnum):
    """Savings Plan offering types, as AWS names them."""

    COMPUTE = "ComputeSavingsPlans"
    EC2_INSTANCE = "EC2InstanceSavingsPlans"


def aurora_reservation_error(service: str, engine: str | None) -> str | None:
    """Return why an Aurora reservation cannot be modelled, or ``None`` for other engines.

    AWS sells them, but CURGen has no Aurora reservation rates, and pricing one at
    another engine's rate would be wrong without saying so.
    """
    if service == "rds" and (engine or "").strip().lower().startswith("aurora"):
        return (
            f"Reserved Instances for engine {engine!r} are not modelled: CURGen has no "
            "Aurora reservation rates"
        )
    return None


def reserved_capacity_error(
    *,
    service: str,
    instance_type: str,
    count: int,
    offering_class: RIOfferingClass,
    payment_option: PaymentOption,
    zonal: bool,
) -> str | None:
    """Return why a reservation breaks AWS's DynamoDB reserved capacity rules.

    Args:
        service: The covered AWS service.
        instance_type: The instance type, or ``dynamodb.read``/``dynamodb.write``.
        count: Number of reservations; capacity units for DynamoDB.
        offering_class: Standard or convertible.
        payment_option: The payment schedule.
        zonal: Whether the reservation is scoped to one Availability Zone.

    Returns:
        The problem in words, or ``None`` when the combination is one AWS sells.
    """
    if service != "dynamodb":
        if payment_option is PaymentOption.HEAVY_UTILIZATION:
            return "payment_option 'Heavy Utilization' is only valid for dynamodb commitments"
        return None
    if instance_type not in DYNAMODB_CAPACITY_UNITS:
        return (
            f"instance_type must be one of {sorted(DYNAMODB_CAPACITY_UNITS)} for dynamodb "
            f"commitments, got {instance_type!r}"
        )
    if count % DYNAMODB_CAPACITY_BLOCK:
        return (
            f"count is in capacity units for dynamodb commitments and must be a multiple of "
            f"{DYNAMODB_CAPACITY_BLOCK}, got {count}"
        )
    if offering_class is not RIOfferingClass.STANDARD:
        return "DynamoDB reserved capacity has no convertible offering"
    if payment_option not in (PaymentOption.HEAVY_UTILIZATION, PaymentOption.PARTIAL_UPFRONT):
        return (
            f"DynamoDB reserved capacity always has an upfront and an hourly fee; payment_option "
            f"{payment_option.value!r} is not sold"
        )
    if zonal:
        return "DynamoDB reserved capacity is regional; it has no Availability Zone scope"
    return None


def to_utc(value: datetime) -> datetime:
    """Return ``value`` as an aware UTC datetime."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _normalize_timestamp(value: Any) -> Any:
    """Normalize datetime input to UTC, leaving other values for Pydantic."""
    if isinstance(value, datetime):
        return to_utc(value)
    return value


class _CommitmentBase(BaseModel):
    """Fields and validation shared by both commitment kinds."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    start_time: datetime
    end_time: datetime
    sharing_enabled: bool = True
    is_baseline: bool = False
    discount_rate: Decimal | None = None
    effective_rate: Decimal | None = None
    tags: dict[str, str] = Field(default_factory=dict)

    @field_validator("start_time", "end_time", mode="before")
    @classmethod
    def _normalize_datetimes(cls, value: Any) -> Any:
        return _normalize_timestamp(value)

    @field_validator("discount_rate")
    @classmethod
    def _validate_discount_rate(cls, value: Decimal | None) -> Decimal | None:
        if value is not None and not Decimal("0") < value < Decimal("1"):
            raise ValueError("discount_rate must satisfy 0 < discount_rate < 1")
        return value

    @field_validator("effective_rate")
    @classmethod
    def _validate_effective_rate(cls, value: Decimal | None) -> Decimal | None:
        if value is not None and value <= 0:
            raise ValueError("effective_rate must be strictly positive")
        return value

    @model_validator(mode="after")
    def _validate_common(self) -> Self:
        start = to_utc(self.start_time)
        end = to_utc(self.end_time)
        if end <= start:
            raise ValueError("end_time must be after start_time")
        if self.discount_rate is not None and self.effective_rate is not None:
            raise ValueError("discount_rate and effective_rate are mutually exclusive")
        if start != self.start_time or end != self.end_time:
            return self.model_copy(update={"start_time": start, "end_time": end})
        return self


class RIExchange(BaseModel):
    """What a convertible Reserved Instance exchange gave up and returned.

    Attributes:
        source_commitment_ids: The reservations given up.
        lease_hours: Hours from the exchange to the new reservation's term end.
        source_value: Upfront value not yet amortized plus hourly payments still
            due on the reservations given up, in USD.
        source_upfront_value: The upfront part of ``source_value``.
        target_value: The new reservation's value on the same basis.
        target_upfront_value: The upfront part of ``target_value``.
        true_up: The one-time charge for upfront value the old reservations did
            not cover; zero when they covered it.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_commitment_ids: tuple[str, ...] = Field(min_length=1)
    lease_hours: int = Field(gt=0)
    source_value: Decimal
    source_upfront_value: Decimal
    target_value: Decimal
    target_upfront_value: Decimal
    true_up: Decimal = Field(ge=0)


class ReservedInstanceCommitment(_CommitmentBase):
    """A purchased AWS Reserved Instance.

    Attributes:
        commitment_id: CURGen's identifier for the commitment.
        arn: The AWS ARN for the reserved-instances reservation.
        subscription_id: The ten-digit AWS subscription identifier.
        name: Optional human-readable name.
        owner_account_id: The account that owns and pays for the commitment.
        service: The covered AWS service.
        region: The region the commitment applies to.
        scope: Regional or single Availability Zone.
        availability_zone: The Availability Zone for zonal commitments.
        instance_type: The exact instance type or database class, or
            ``dynamodb.read``/``dynamodb.write`` for DynamoDB reserved capacity.
        instance_family: The family prefix derived from ``instance_type``.
        operating_system: EC2 operating system; None for other services.
        tenancy: EC2 tenancy; None for other services.
        engine: Database or cache engine, where applicable.
        deployment_option: RDS ``Single-AZ`` or ``Multi-AZ``.
        offering_class: Standard or convertible.
        term: The lease length.
        payment_option: The payment schedule.
        count: Number of reservations held; capacity units for DynamoDB.
        exchange: How this reservation came out of an exchange, or None when it
            was purchased.
        exchanged_for: The reservation this one was given up for, or None.
    """

    commitment_id: str
    arn: str
    subscription_id: str
    name: str | None = None
    owner_account_id: str
    service: str
    region: str
    scope: RIScope = RIScope.REGION
    availability_zone: str | None = None
    instance_type: str
    instance_family: str = ""
    operating_system: str | None = None
    tenancy: str | None = None
    engine: str | None = None
    deployment_option: str | None = None
    offering_class: RIOfferingClass = RIOfferingClass.STANDARD
    term: CommitmentTerm = CommitmentTerm.ONE_YEAR
    payment_option: PaymentOption = PaymentOption.NO_UPFRONT
    count: int = Field(ge=1)
    exchange: RIExchange | None = None
    exchanged_for: str | None = None

    @property
    def lease_hours(self) -> int:
        """Hours the reservation was bought for, whatever ended it early."""
        return self.term.hours if self.exchange is None else self.exchange.lease_hours

    @field_validator("service")
    @classmethod
    def _validate_service(cls, value: str) -> str:
        if value not in RI_SERVICES:
            raise ValueError(
                f"service {value!r} cannot carry Reserved Instances; "
                f"expected one of {sorted(RI_SERVICES)}"
            )
        return value

    @model_validator(mode="before")
    @classmethod
    def _fill_derived_fields(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        values = dict(data)

        instance_type = values.get("instance_type")
        if isinstance(instance_type, str) and instance_type.strip():
            family, _ = parse_instance_family_and_size(instance_type)
            provided = values.get("instance_family")
            if provided is None or (isinstance(provided, str) and not provided.strip()):
                values["instance_family"] = family
            elif provided != family:
                raise ValueError(
                    f"instance_family {provided!r} does not match "
                    f"instance_type {instance_type!r} (expected {family!r})"
                )

        if values.get("service") == "ec2":
            if values.get("operating_system") is None:
                values["operating_system"] = "Linux"
            if values.get("tenancy") is None:
                values["tenancy"] = "Shared"
        if values.get("payment_option") is None:
            values["payment_option"] = default_payment_option(str(values.get("service")))

        return values

    @model_validator(mode="after")
    def _validate_scope(self) -> Self:
        if self.scope is RIScope.AVAILABILITY_ZONE and not (self.availability_zone or "").strip():
            raise ValueError("availability_zone is required for Availability Zone scope")
        if self.scope is RIScope.REGION and self.availability_zone is not None:
            raise ValueError("availability_zone is only valid for Availability Zone scope")
        return self

    @model_validator(mode="after")
    def _validate_platform_fields(self) -> Self:
        if self.service == "ec2":
            if not (self.operating_system or "").strip():
                raise ValueError("operating_system is required for ec2 commitments")
            if not (self.tenancy or "").strip():
                raise ValueError("tenancy is required for ec2 commitments")
        elif self.operating_system is not None or self.tenancy is not None:
            raise ValueError("operating_system and tenancy are only valid for ec2 commitments")

        if self.deployment_option is not None:
            if self.service != "rds":
                raise ValueError("deployment_option is only valid for rds commitments")
            if self.deployment_option not in RDS_DEPLOYMENT_OPTIONS:
                raise ValueError(
                    f"deployment_option must be one of {sorted(RDS_DEPLOYMENT_OPTIONS)}, "
                    f"got {self.deployment_option!r}"
                )
        if self.service in ("ec2", "dynamodb") and self.engine is not None:
            raise ValueError(f"engine is not valid for {self.service} commitments")
        problem = aurora_reservation_error(self.service, self.engine) or reserved_capacity_error(
            service=self.service,
            instance_type=self.instance_type,
            count=self.count,
            offering_class=self.offering_class,
            payment_option=self.payment_option,
            zonal=self.scope is RIScope.AVAILABILITY_ZONE,
        )
        if problem is not None:
            raise ValueError(problem)
        return self


class SavingsPlanCommitment(_CommitmentBase):
    """A purchased AWS Savings Plan.

    Attributes:
        commitment_id: CURGen's identifier for the commitment.
        arn: The AWS ARN for the savings plan.
        name: Optional human-readable name.
        owner_account_id: The account that owns and pays for the commitment.
        offering_type: Compute or EC2 Instance Savings Plan.
        hourly_commitment: The hourly spend the plan commits to, in USD.
        term: The lease length.
        payment_option: The payment schedule.
        region: The covered region for an EC2 Instance Savings Plan.
        instance_type_family: The covered family for an EC2 Instance Savings Plan.
    """

    commitment_id: str
    arn: str
    name: str | None = None
    owner_account_id: str
    offering_type: SavingsPlanOfferingType
    hourly_commitment: Decimal = Field(gt=0)
    term: CommitmentTerm = CommitmentTerm.ONE_YEAR
    payment_option: PaymentOption = PaymentOption.NO_UPFRONT
    region: str | None = None
    instance_type_family: str | None = None

    @model_validator(mode="after")
    def _validate_scope(self) -> Self:
        if self.offering_type is SavingsPlanOfferingType.EC2_INSTANCE:
            if not (self.region or "").strip():
                raise ValueError("region is required for an EC2 Instance Savings Plan")
            if not (self.instance_type_family or "").strip():
                raise ValueError(
                    "instance_type_family is required for an EC2 Instance Savings Plan"
                )
        else:
            if self.region is not None:
                raise ValueError("region is not valid for a Compute Savings Plan")
            if self.instance_type_family is not None:
                raise ValueError("instance_type_family is not valid for a Compute Savings Plan")
        return self


type Commitment = ReservedInstanceCommitment | SavingsPlanCommitment


def generate_ri_id(rng: random.Random) -> str:
    """Generate a deterministic Reserved Instance identifier.

    Args:
        rng: The seeded random source owned by the caller.

    Returns:
        An identifier shaped like ``ri-<16 hex digits>``.
    """
    return f"ri-{rng.getrandbits(64):016x}"


def generate_subscription_id(rng: random.Random) -> str:
    """Generate a deterministic ten-digit subscription identifier.

    Args:
        rng: The seeded random source owned by the caller.

    Returns:
        A ten-digit numeric string.
    """
    return f"{rng.randrange(1_000_000_000, 10_000_000_000)}"


def generate_sp_id(rng: random.Random) -> str:
    """Generate a deterministic Savings Plan identifier.

    Args:
        rng: The seeded random source owned by the caller.

    Returns:
        A lowercase hexadecimal identifier in 8-4-4-4-12 form.
    """
    raw = f"{rng.getrandbits(128):032x}"
    return "-".join([raw[:8], raw[8:12], raw[12:16], raw[16:20], raw[20:]])


def build_ri_arn(service: str, region: str, account_id: str, commitment_id: str) -> str:
    """Build the AWS ARN for a Reserved Instance reservation.

    AWS writes an RDS reserved DB instance as ``...:ri:<id>`` and every other
    service's reservation as ``...:reserved-instances/<id>``. OpenSearch ARNs
    use the ``es`` service segment.

    Args:
        service: The covered AWS service, e.g. ``ec2``.
        region: The region the reservation applies to.
        account_id: The owning account id.
        commitment_id: The reservation identifier.

    Returns:
        The reservation ARN.
    """
    segment = _ARN_SERVICE_SEGMENT.get(service, service)
    resource = f"ri:{commitment_id}" if service == "rds" else f"reserved-instances/{commitment_id}"
    return f"arn:aws:{segment}:{region}:{account_id}:{resource}"


def build_sp_arn(account_id: str, commitment_id: str) -> str:
    """Build the AWS ARN for a Savings Plan.

    Args:
        account_id: The owning account id.
        commitment_id: The savings plan identifier.

    Returns:
        The savings plan ARN.
    """
    return f"arn:aws:savingsplans::{account_id}:savingsplan/{commitment_id}"


class CommitmentLedger:
    """Insertion-ordered collection of commitments active over simulated time.

    Commitments are keyed by ``commitment_id`` so that purchase order is
    preserved for deterministic output. Every time-based query normalizes its
    timestamp to UTC and sorts results by ``(start_time, commitment_id)``.
    """

    def __init__(self) -> None:
        """Create an empty ledger."""
        self._commitments: dict[str, Commitment] = {}

    @property
    def is_empty(self) -> bool:
        """Whether the ledger holds no commitments."""
        return not self._commitments

    @property
    def commitments(self) -> tuple[Commitment, ...]:
        """Every commitment, in insertion (purchase) order."""
        return tuple(self._commitments.values())

    def add(self, commitment: Commitment) -> None:
        """Add a commitment to the ledger.

        Args:
            commitment: The commitment to add.

        Raises:
            ValueError: If a commitment with the same ``commitment_id`` exists.
        """
        if commitment.commitment_id in self._commitments:
            raise ValueError(f"duplicate commitment_id {commitment.commitment_id!r}")
        self._commitments[commitment.commitment_id] = commitment

    def find(self, identifier: str, at: datetime | None = None) -> Commitment | None:
        """Find a commitment by identifier, then by name.

        Args:
            identifier: A ``commitment_id`` or a commitment name.
            at: When several commitments share the name, prefer the first one
                active at this instant.

        Returns:
            The matching commitment, or None.
        """
        match = self._commitments.get(identifier)
        if match is not None:
            return match
        named = [c for c in self._commitments.values() if c.name == identifier]
        if at is not None:
            ts = to_utc(at)
            named.sort(key=lambda c: not c.start_time <= ts < c.end_time)
        return named[0] if named else None

    def exchange(self, replacement: ReservedInstanceCommitment) -> None:
        """Retire the reservations an exchange gave up and add the one it returned.

        Args:
            replacement: The new reservation. Its ``exchange`` names the
                reservations it replaces, which end when it starts.

        Raises:
            ValueError: If ``replacement`` did not come from an exchange, or a
                reservation it replaces is unknown.
        """
        if replacement.exchange is None:
            raise ValueError("replacement did not come from an exchange")
        for source_id in replacement.exchange.source_commitment_ids:
            source = self._commitments.get(source_id)
            if not isinstance(source, ReservedInstanceCommitment):
                raise ValueError(f"unknown reservation {source_id!r}")
            self._commitments[source_id] = source.model_copy(
                update={
                    "end_time": replacement.start_time,
                    "exchanged_for": replacement.commitment_id,
                }
            )
        self.add(replacement)

    def expire(self, identifier: str, timestamp: datetime) -> Commitment | None:
        """End a commitment early at ``timestamp``.

        Args:
            identifier: A ``commitment_id`` or a commitment name.
            timestamp: When the commitment ends. Normalized to UTC.

        Returns:
            The shortened commitment, or None if it was not found or the
            timestamp falls outside the commitment's open interval.
        """
        ts = to_utc(timestamp)
        commitment = self.find(identifier, at=ts)
        if commitment is None or ts <= commitment.start_time or ts >= commitment.end_time:
            return None
        replacement = commitment.model_copy(update={"end_time": ts})
        self._commitments[commitment.commitment_id] = replacement
        return replacement

    def active_at(self, timestamp: datetime) -> list[Commitment]:
        """List commitments active at an instant.

        Args:
            timestamp: The instant to query. Normalized to UTC.

        Returns:
            Active commitments sorted by ``(start_time, commitment_id)``.
        """
        ts = to_utc(timestamp)
        active = [c for c in self._commitments.values() if c.start_time <= ts < c.end_time]
        return sorted(active, key=lambda c: (c.start_time, c.commitment_id))

    def active_ris_at(self, timestamp: datetime) -> list[ReservedInstanceCommitment]:
        """List active Reserved Instances at an instant.

        Args:
            timestamp: The instant to query. Normalized to UTC.

        Returns:
            Active Reserved Instances sorted by ``(start_time, commitment_id)``.
        """
        active: list[ReservedInstanceCommitment] = []
        for commitment in self.active_at(timestamp):
            if isinstance(commitment, ReservedInstanceCommitment):
                active.append(commitment)
        return active

    def active_sps_at(self, timestamp: datetime) -> list[SavingsPlanCommitment]:
        """List active Savings Plans at an instant.

        Args:
            timestamp: The instant to query. Normalized to UTC.

        Returns:
            Active Savings Plans sorted by ``(start_time, commitment_id)``.
        """
        active: list[SavingsPlanCommitment] = []
        for commitment in self.active_at(timestamp):
            if isinstance(commitment, SavingsPlanCommitment):
                active.append(commitment)
        return active

    def overlapping(self, start: datetime, end: datetime) -> list[Commitment]:
        """List commitments whose interval overlaps ``[start, end)``.

        Args:
            start: Start of the query window. Normalized to UTC.
            end: End of the query window. Normalized to UTC.

        Returns:
            Overlapping commitments sorted by ``(start_time, commitment_id)``.
        """
        window_start = to_utc(start)
        window_end = to_utc(end)
        hits = [
            c
            for c in self._commitments.values()
            if c.start_time < window_end and c.end_time > window_start
        ]
        return sorted(hits, key=lambda c: (c.start_time, c.commitment_id))

    def purchased_in(self, start: datetime, end: datetime) -> list[Commitment]:
        """List non-baseline commitments purchased in ``[start, end)``.

        Args:
            start: Start of the query window. Normalized to UTC.
            end: End of the query window. Normalized to UTC.

        Returns:
            Matching commitments sorted by ``(start_time, commitment_id)``.
        """
        window_start = to_utc(start)
        window_end = to_utc(end)
        hits = [
            c
            for c in self._commitments.values()
            if not c.is_baseline and window_start <= c.start_time < window_end
        ]
        return sorted(hits, key=lambda c: (c.start_time, c.commitment_id))
