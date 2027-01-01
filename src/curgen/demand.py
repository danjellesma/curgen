"""Demand process: how busy a metered resource is, hour by hour.

A static CURGen estate bills the same quantity every hour of every day for everything except
EC2: a Lambda function's ``invocations_per_hour``, a queue's ``monthly_requests`` or a bucket's
``storage_bytes`` come from the attributes captured in the interval billing key and only move
when a scripted ``update_*`` event fires. A real bill does not look like that. Weekday traffic
is several times weekend traffic, business hours peak against off hours, every resource carries
its own day-to-day noise, and the capacity behind a managed service autoscales with load but
never as far as the load itself because the provider absorbs the spikes.

This module is the pure, stateless half of that: a :class:`DemandPolicy` (the scenario knobs),
:func:`demand_block_start` (which demand block a timestamp belongs to),
:func:`demand_factor` (that block's multiplier for one resource) and
:func:`storage_daily_growth` (the much slower trend storage follows). The optional
:class:`CadencePolicy` selects between the coarse three-block UTC curve and the smooth,
hourly-resolution, time-zone-aware ``business`` cadence. Nothing here touches world
state, reads the clock or draws from a random generator, so the same inputs always produce the
same number and a scenario stays byte-reproducible. The stateful side -- capturing a baseline,
applying the factor and routing the new value through the interval ledger -- lives in
:mod:`curgen.director.demand`.

The multiplier is applied by mutating the resource's metered attributes before an hour is
rendered, never by scaling a price at render time. CUR 2.0 reports a *quantity* and a *rate*,
and so does FOCUS, so a demand curve has to move the quantity: a render-time multiplier would
have to be applied identically by the CUR 2.0 observer, the FOCUS observer, ground truth and
the commitment allocators, or the three outputs would stop reconciling. Mutating the attribute
also means a scripted ``update_*`` event, a demand change and a state change all take the one
billing-change path the interval ledger already understands.
"""

from __future__ import annotations

import calendar
import hashlib
import math
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from functools import lru_cache
from typing import Literal
from zoneinfo import ZoneInfo

#: Domain tag mixed into the elastic factor's hash. Each independent draw family gets its own
#: tag so storage noise is not correlated with the weekly/daily factor for the same resource.
_FACTOR_DOMAIN = "curgen.demand.factor"

#: Domain tag for the per-day storage noise draw.
_STORAGE_DOMAIN = "curgen.demand.storage"

#: Days a month is averaged over when :func:`storage_daily_growth` turns a monthly growth rate
#: into a daily one. A fixed 30 keeps the curve smooth and deterministic; using the real length
#: of each month would make growth depend on the calendar.
_DAYS_PER_MONTH = 30.0

#: Named yearly seasonality profiles, January through December, as multipliers of the monthly
#: baseline. Each value is the level for the month's midpoint (the 15th); the curve
#: interpolates linearly between midpoints and wraps December to January. ``retail`` peaks in
#: November and December, while ``b2b`` dips in the northern-hemisphere summer and around
#: year end.
SEASONALITY_PROFILES: Mapping[str, tuple[float, ...]] = {
    "retail": (0.85, 0.85, 0.95, 0.95, 1.0, 1.0, 1.05, 1.05, 1.0, 1.05, 1.3, 1.5),
    "b2b": (1.05, 1.05, 1.05, 1.0, 1.0, 0.95, 0.9, 0.85, 1.05, 1.05, 1.0, 0.85),
}

#: Every ``Resource.resource_type`` the demand process varies: the keys a ``demand.overrides``
#: block may name, and the services :mod:`curgen.director.demand` has an attribute table row
#: for. Each one has a metered attribute in its billing key that a real estate does not hold
#: constant. Its complement is :data:`DEMAND_FIXED_SERVICES`, which records why each flat
#: resource type stays flat; together the two cover every modelled resource type.
DEMAND_VARIABLE_SERVICES: frozenset[str] = frozenset(
    {
        "apigateway",
        "athena_workgroup",
        "bedrock",
        "cloudfront",
        "cloudwatchlogs",
        "dynamodb",
        "ecs_service",
        "eks_nodegroup",
        "elb",
        "glue_catalog",
        "kms",
        "lambda",
        "natgateway",
        "s3",
        "secretsmanager",
        "sns",
        "sqs",
        "transit_gateway_attachment",
        "vpc_endpoint",
    }
)

#: Every modelled ``Resource.resource_type`` the demand process deliberately leaves flat,
#: mapped to a one-line reason. These are the types with no row in
#: :data:`curgen.director.demand.DEMAND_ATTRIBUTES`: a flat fee, a fixed instance count or a
#: quantity another mechanism already drives has nothing for a demand curve to move. Fixed-fee
#: *components* of a varied type -- ELB and NAT gateway hourly fees, the KMS key monthly fee,
#: Secrets Manager's per-secret fee, AWS Support and every RI/SP row -- also stay flat, because
#: only the metered attributes listed for that type are varied.
DEMAND_FIXED_SERVICES: Mapping[str, str] = {
    "aurora_cluster": (
        "Storage, I/O requests and backup stay at the values the scenario declares, until "
        "update_aurora_clusters changes them."
    ),
    "aurora_instance": (
        "Fixed instance class per hour, or the average ACUs the scenario declares for "
        "Serverless v2."
    ),
    "data_transfer": (
        "Billed per GB from the declared traffic flow's gb_per_hour, which the flow and its "
        "pattern already drive."
    ),
    "athena_capacity_reservation": (
        "Fixed DPU count billed per hour while the reservation is active, whatever the queries "
        "using it do."
    ),
    "capacity_reservation": (
        "Fixed instance count; the running instances that fill it decide what is unused."
    ),
    "cloudwatch_alarm": "Fixed monthly fee for each metric an alarm evaluates.",
    "cloudwatch_dashboard": "Fixed monthly fee per dashboard.",
    "cloudwatch_metrics": (
        "The scenario sets the metric count and the API request volumes, which follow how often "
        "agents publish and tools poll rather than how busy the workload is."
    ),
    "ebs": (
        "Fixed volume size, IOPS and throughput; billed per GB-month with no request-volume "
        "attribute."
    ),
    "ebs_snapshot": (
        "Fixed stored size; snapshot, archive, restore and delete events are what change it."
    ),
    "ec2": (
        "Already driven by fleet events and patterns; the bill is a fixed per-hour instance "
        "rate with no metered usage attribute."
    ),
    "ecs_cluster": (
        "Billing container only: the cluster itself has no priced usage, only its services "
        "and tasks do."
    ),
    "ecs_task": (
        "Fixed vCPU and memory per task billed at a flat Fargate rate; a service's task count "
        "is what varies (ecs_service)."
    ),
    "eks_cluster": (
        "Flat hourly cluster fee, plus a fixed extended-support surcharge; no metered usage "
        "dimension."
    ),
    "elasticache": (
        "Fixed node count and node type billed per hour; no request-volume dimension is modelled."
    ),
    "glue_crawler": (
        "Runs on its declared schedule, for a fixed length and DPU count; it bills only the hours "
        "it runs."
    ),
    "glue_job": (
        "Runs on its declared schedule, for a fixed length and DPU count; it bills only the hours "
        "it runs."
    ),
    "opensearch": (
        "Fixed instance count, instance types and EBS volume size billed per hour; no "
        "request-volume dimension is modelled."
    ),
    "rds": (
        "Fixed instance class, multi-AZ flag and allocated storage billed per hour, with a "
        "flat extended-support surcharge; no request-volume dimension is modelled."
    ),
    "redshift": (
        "Fixed node count and node type billed per hour; no request-volume dimension is modelled."
    ),
    "sagemaker_endpoint": (
        "Fixed instance count and type billed per hour whether or not requests arrive; endpoint "
        "auto scaling is not modelled."
    ),
    "sagemaker_job": "Fixed instance count, type and duration; a job runs for its declared hours.",
    "sagemaker_notebook": "One instance billed per hour while it runs; no metered usage attribute.",
    "public_ipv4": "Flat hourly fee per address, in use or idle; no metered usage dimension.",
    "transit_gateway": (
        "Nothing of its own is priced; AWS bills its attachments, which are varied "
        "(transit_gateway_attachment)."
    ),
}


@dataclass(frozen=True)
class CadencePolicy:
    """The shape and time zone of the demand curve's working day.

    ``"business"`` (the default) replaces the business-hours step with a smooth,
    hourly-resolution curve evaluated in :attr:`timezone`. ``"none"`` keeps the coarse
    three-block UTC curve.

    Attributes:
        profile: ``"business"`` (default) uses the smooth hourly curve evaluated in
            :attr:`timezone`; ``"none"`` keeps the three-block UTC curve.
        timezone: IANA time-zone name (for example ``"America/New_York"``), defaulting to
            ``"America/New_York"``. Only the ``"business"`` profile reads it.
        hours: The local working day as ``"HH:MM-HH:MM"``, start inclusive and end inclusive
            at the evaluated instant, with start before end.
        ramp_hours: Hours before the open and after the close over which the level smoothly
            ramps between :attr:`DemandPolicy.off_hours_factor` and ``1.0``. ``0`` makes the
            transition an instant step.
    """

    profile: Literal["none", "business"] = "business"
    timezone: str = "America/New_York"
    hours: str = "09:00-18:00"
    ramp_hours: float = 2.0


@dataclass(frozen=True)
class SeasonalityPolicy:
    """The yearly seasonal shape of the demand curve.

    Attributes:
        profile: ``"none"`` applies no seasonality (unless :attr:`monthly` overrides it),
            ``"retail"`` or ``"b2b"`` selects a named January-to-December profile from
            :data:`SEASONALITY_PROFILES`.
        amplitude: Scales each month's deviation from ``1.0``: the effective value is
            ``1 + amplitude * (raw - 1)``. ``0`` flattens any profile to ``1.0``.
        monthly: Optional twelve positive floats (January through December) that replace
            the named profile entirely.
    """

    profile: Literal["none", "retail", "b2b"] = "none"
    amplitude: float = 1.0
    monthly: tuple[float, ...] | None = None


@dataclass(frozen=True)
class DemandOverride:
    """Per-resource-type overrides of :class:`DemandPolicy`.

    Every field is optional and ``None`` means "inherit the base policy", so an override only
    has to restate the knobs a service family differs on -- a queue whose weekend factor is
    milder than the account default, for example.

    Attributes:
        weekend_factor: Multiplier applied on Saturday and Sunday instead of ``1.0``.
        business_hours_utc: ``(start, end)`` UTC hours, start inclusive and end exclusive.
        off_hours_factor: Multiplier outside :attr:`business_hours_utc`.
        noise: Half-width of the uniform per-resource, per-day noise, so ``0.12`` means
            ``+-12%``.
        storage_growth_pct_per_month: Compound monthly growth of storage attributes.
        cadence: Optional cadence profile for this resource type: ``"none"`` falls back to
            the three-block UTC curve even when the account uses ``"business"``, and
            ``"business"`` opts a type into the smooth business-hours profile.
        trend_pct_per_month: Optional compound monthly growth (negative for decline) of
            elastic demand, replacing the account trend for this type.
        month_end_factor: Optional multiplier on the last three UTC days of each month,
            replacing the account factor for this type.
        seasonality: Optional seasonality block for this type; replaces the whole account
            seasonality block rather than merging field by field.
    """

    weekend_factor: float | None = None
    business_hours_utc: tuple[int, int] | None = None
    off_hours_factor: float | None = None
    noise: float | None = None
    storage_growth_pct_per_month: float | None = None
    cadence: Literal["none", "business"] | None = None
    trend_pct_per_month: float | None = None
    month_end_factor: float | None = None
    seasonality: SeasonalityPolicy | None = None


@dataclass(frozen=True)
class DemandPolicy:
    """The resolved demand curve for one run, with per-resource-type overrides.

    Attributes:
        enabled: Whether the demand process runs at all. ``False`` restores flat quantities:
            every metered attribute keeps the value its create/update path gave it.
        weekend_factor: Multiplier on Saturday and Sunday, against ``1.0`` on weekdays.
        business_hours_utc: ``(start, end)`` UTC hours of the working day, start inclusive and
            end exclusive. ``(13, 23)`` is a US business day, so off hours cover the UTC night.
            Ignored when :attr:`cadence` has profile ``"business"``.
        off_hours_factor: Multiplier outside business hours.
        noise: Half-width of the uniform per-resource, per-day noise. One draw per resource per
            UTC day (per local date under the business cadence), so services and resources do
            not move in lockstep.
        storage_growth_pct_per_month: Monthly compound growth of storage attributes (bucket
            bytes, log bytes kept). Storage does not follow the weekly cycle -- it accumulates.
        min_factor: Floor on the combined multiplier, so a resource never collapses to nothing
            at the bottom of a weekend night.
        cadence: The shape and time zone of the working day.
        trend_pct_per_month: Compound monthly growth (negative for decline) of elastic
            demand, applied from the simulation start date so day zero is the baseline.
        month_end_factor: Multiplier on the last three UTC calendar days of each month.
        seasonality: The yearly seasonal profile, amplitude and optional monthly override.
        overrides: Per-``resource_type`` overrides, keyed by ``Resource.resource_type``.
    """

    enabled: bool = True
    weekend_factor: float = 0.55
    business_hours_utc: tuple[int, int] = (13, 23)
    off_hours_factor: float = 0.6
    noise: float = 0.12
    storage_growth_pct_per_month: float = 3.0
    min_factor: float = 0.05
    cadence: CadencePolicy = field(default_factory=CadencePolicy)
    trend_pct_per_month: float = 0.0
    month_end_factor: float = 1.0
    seasonality: SeasonalityPolicy = field(default_factory=SeasonalityPolicy)
    overrides: Mapping[str, DemandOverride] = field(default_factory=dict)

    def for_resource_type(self, resource_type: str) -> DemandPolicy:
        """Return this policy with ``resource_type``'s override merged in.

        Args:
            resource_type: The ``Resource.resource_type`` the multiplier is for.

        Returns:
            A new frozen policy whose non-``None`` override fields replace this one's, with
            :attr:`overrides` cleared because the merge has already happened. A resource type
            with no override returns ``self`` unchanged, so the common case allocates nothing.
        """
        override = self.overrides.get(resource_type)
        if override is None:
            return self
        merged: dict[str, object] = {}
        for name in (
            "weekend_factor",
            "business_hours_utc",
            "off_hours_factor",
            "noise",
            "storage_growth_pct_per_month",
            "trend_pct_per_month",
            "month_end_factor",
        ):
            value = getattr(override, name)
            if value is not None:
                merged[name] = value
        if override.cadence is not None:
            merged["cadence"] = replace(self.cadence, profile=override.cadence)
        if override.seasonality is not None:
            # A per-type seasonality block replaces the account block as a whole; the
            # profile, amplitude and monthly values are not merged field by field.
            merged["seasonality"] = override.seasonality
        # ``overrides`` is passed explicitly so dataclasses.replace keeps the field's mapping
        # type rather than inheriting a stale dict from this instance.
        merged["overrides"] = {}
        return replace(self, **merged)  # type: ignore[arg-type]


def _as_utc(timestamp: datetime) -> datetime:
    """Return ``timestamp`` as an aware UTC datetime.

    Args:
        timestamp: An aware datetime in any zone, or a naive one already meant as UTC.

    Returns:
        The same instant with ``tzinfo=UTC``. A naive input is assumed to be UTC, which is what
        every simulation timestamp already is.
    """
    if timestamp.tzinfo is None:
        return timestamp.replace(tzinfo=UTC)
    return timestamp.astimezone(UTC)


@lru_cache(maxsize=32)
def _cadence_zone(timezone: str) -> ZoneInfo:
    """Return the ``ZoneInfo`` for ``timezone``, built once per name per process."""
    return ZoneInfo(timezone)


@lru_cache(maxsize=32)
def parse_cadence_hours(hours: str) -> tuple[float, float]:
    """Parse a cadence ``"HH:MM-HH:MM"`` window into local hours since midnight.

    Args:
        hours: The declared local working day, e.g. ``"09:00-18:00"``. Hours may run up to
            ``24:00`` for the end bound; minutes must be ``00``-``59``.

    Returns:
        ``(start, end)`` as floats on the local 0-24 hour clock.

    Raises:
        ValueError: If the string is not two ``HH:MM`` times, either time is out of range, or
            the start is not strictly before the end.
    """

    def _parse_one(value: str) -> float:
        parts = value.split(":")
        if len(parts) != 2 or not all(len(part) == 2 and part.isdigit() for part in parts):
            raise ValueError(f"hours must look like 'HH:MM-HH:MM', got {hours!r}")
        hour, minute = int(parts[0]), int(parts[1])
        if hour == 24 and minute == 0:
            return 24.0
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise ValueError(
                f"hours {hours!r} has an out-of-range time {value!r}; use 00:00 to 24:00"
            )
        return hour + minute / 60.0

    pieces = hours.split("-")
    if len(pieces) != 2:
        raise ValueError(f"hours must look like 'HH:MM-HH:MM', got {hours!r}")
    start = _parse_one(pieces[0])
    end = _parse_one(pieces[1])
    if start >= end:
        raise ValueError(f"hours must have start before end, got {hours!r}")
    return start, end


def _unit_draw(*parts: object) -> float:
    """Return a stable pseudo-random value in ``[0, 1)`` for ``parts``.

    The draw is ``blake2b`` over the parts joined with ``|``, so it is identical across
    processes, hash seeds and platforms: Python's :func:`hash` is not, and neither is any
    generator that carries state between calls.

    Args:
        *parts: The values that identify the draw, e.g. a domain tag, a seed and a resource id.

    Returns:
        A float in ``[0, 1)``, uniformly distributed over 2**64 buckets.
    """
    payload = "|".join(str(part) for part in parts)
    digest = hashlib.blake2b(payload.encode("utf-8"), digest_size=8).digest()
    return int.from_bytes(digest, "big") / 2**64


def demand_block_start(
    now_utc: datetime,
    policy: DemandPolicy,
    *,
    resource_type: str | None = None,
) -> datetime:
    """Return the start of the demand block that contains ``now_utc``.

    The day is cut at the policy's business-hours boundaries, so a UTC day has at most three
    blocks: the off-hours block from midnight to the business-hours start, the business block
    itself, and the off-hours block after it. The multiplier is constant inside a block, which
    is what keeps a resource's billing intervals to a handful of splits a day.

    Args:
        now_utc: The timestamp to place. Aware in any zone, or naive UTC.
        policy: The base policy, before ``resource_type``'s override is merged in.
        resource_type: The resource's ``Resource.resource_type``, when the caller has one.

    Returns:
        An aware UTC datetime at ``00:00``, ``business_start:00`` or ``business_end:00`` of
        ``now_utc``'s date under the three-block curve, or the start of ``now_utc``'s UTC hour
        under the ``business`` cadence.
    """
    now = _as_utc(now_utc)
    resolved = policy.for_resource_type(resource_type) if resource_type is not None else policy
    if resolved.cadence.profile == "business":
        return now.replace(minute=0, second=0, microsecond=0)
    start_hour, end_hour = resolved.business_hours_utc
    if now.hour < start_hour:
        return now.replace(hour=0, minute=0, second=0, microsecond=0)
    if now.hour < end_hour:
        return now.replace(hour=start_hour, minute=0, second=0, microsecond=0)
    return now.replace(hour=end_hour, minute=0, second=0, microsecond=0)


def demand_shape(
    policy: DemandPolicy,
    block_start_utc: datetime,
    *,
    resource_type: str | None = None,
) -> tuple[float, date]:
    """Return the resource-independent part of the short-term multiplier for one block.

    This is everything in :func:`demand_factor` that does not depend on the resource or its
    noise draw: the day-of-week and working-hours shape as ``(day_factor * level)``, plus the
    date that keys the per-resource noise draw (the block's UTC date under the three-block
    curve, the evaluated local date under the ``business`` cadence). The director computes it
    once per resource type per tick and reuses it for every resource of that type.

    Args:
        policy: The base policy, before ``resource_type``'s override is merged in.
        block_start_utc: A demand block start, as returned by :func:`demand_block_start`.
        resource_type: The resource's ``Resource.resource_type``, when the caller has one.

    Returns:
        ``(shape, noise_date)``. The short-term factor is
        ``max(policy.min_factor, shape * noise_factor)`` for the matching noise draw.
    """
    resolved = policy.for_resource_type(resource_type) if resource_type is not None else policy
    block = _as_utc(block_start_utc)
    if resolved.cadence.profile == "business":
        local = (block + timedelta(minutes=30)).astimezone(_cadence_zone(resolved.cadence.timezone))
        local_date = local.date()
        local_time = (
            local.hour
            + local.minute / 60.0
            + local.second / 3600.0
            + local.microsecond / 3_600_000_000.0
        )
        start, end = parse_cadence_hours(resolved.cadence.hours)
        ramp = resolved.cadence.ramp_hours
        off = resolved.off_hours_factor
        if start <= local_time <= end:
            level = 1.0
        elif ramp > 0.0 and start - ramp <= local_time < start:
            level = off + (1.0 - off) * _smoothstep((local_time - (start - ramp)) / ramp)
        elif ramp > 0.0 and end < local_time <= end + ramp:
            level = off + (1.0 - off) * _smoothstep(1.0 - (local_time - end) / ramp)
        else:
            level = off
        day_factor = resolved.weekend_factor if local_date.weekday() >= 5 else 1.0
        return day_factor * level, local_date
    day = block.date()
    day_factor = resolved.weekend_factor if day.weekday() >= 5 else 1.0
    start_hour, end_hour = resolved.business_hours_utc
    hours_factor = 1.0 if start_hour <= block.hour < end_hour else resolved.off_hours_factor
    return day_factor * hours_factor, day


def demand_noise_draw(seed: int, resource_id: str, noise_date: date) -> float:
    """Return the per-resource, per-date hash draw used by the elastic curve.

    Args:
        seed: The scenario seed.
        resource_id: The resource's id.
        noise_date: The date returned by :func:`demand_shape` for the block.

    Returns:
        A stable float in ``[0, 1)``, uniformly distributed over 2**64 buckets.
    """
    return _unit_draw(_FACTOR_DOMAIN, seed, resource_id, noise_date.isoformat())


def demand_factor_from_draw(policy: DemandPolicy, shape: float, draw: float) -> float:
    """Combine a precomputed shape and noise draw into the short-term multiplier.

    Args:
        policy: The policy resolved for the resource type (no overlays left).
        shape: The ``day_factor * level`` product from :func:`demand_shape`.
        draw: The unit draw from :func:`demand_noise_draw`.

    Returns:
        The multiplier, floored at ``policy.min_factor``.
    """
    noise_factor = 1.0 + policy.noise * (2.0 * draw - 1.0)
    return max(policy.min_factor, shape * noise_factor)


def demand_factor(
    policy: DemandPolicy,
    seed: int,
    resource_id: str,
    block_start_utc: datetime,
    *,
    resource_type: str | None = None,
) -> float:
    """Return ``resource_id``'s multiplier for one demand block.

    The multiplier is the product of three independent parts: whether the block's date is a
    weekend, whether the block's hour is inside business hours, and a per-resource, per-day
    noise draw. Two resources on the same day share the first two and differ only in the third,
    so they do not move in lockstep. Under the ``business`` cadence the block is one UTC hour,
    the worked day is smooth and evaluated in the cadence time zone, and weekend and noise are
    keyed by the local date.

    Args:
        policy: The base policy, before ``resource_type``'s override is merged in.
        seed: The scenario seed, so two scenarios differ but each is reproducible.
        resource_id: The resource's id; the noise draw is per resource, not per service.
        block_start_utc: A demand block start, as returned by :func:`demand_block_start`.
        resource_type: The resource's ``Resource.resource_type``, when the caller has one.

    Returns:
        The multiplier, floored at ``policy.min_factor``, or exactly ``1.0`` when the policy is
        disabled.
    """
    resolved = policy.for_resource_type(resource_type) if resource_type is not None else policy
    if not resolved.enabled:
        return 1.0
    shape, noise_date = demand_shape(resolved, block_start_utc)
    draw = demand_noise_draw(seed, resource_id, noise_date)
    return demand_factor_from_draw(resolved, shape, draw)


def _smoothstep(x: float) -> float:
    """Return the cosine ease ``(1 - cos(pi * x)) / 2`` for ``x`` in ``[0, 1]``."""
    return (1.0 - math.cos(math.pi * x)) / 2.0


def effective_monthly_values(seasonality: SeasonalityPolicy) -> tuple[float, ...]:
    """Return the twelve effective January-to-December multipliers.

    A custom :attr:`monthly` list replaces the named profile; otherwise the profile's
    values are used. Each raw value ``r`` becomes ``1 + amplitude * (r - 1)``, so an
    amplitude of ``0`` flattens the year to ``1.0`` and an amplitude of ``2`` doubles every
    month's deviation from the baseline. ``profile: none`` with no custom list yields twelve
    exactly-one values.

    Args:
        seasonality: The seasonality policy to resolve.

    Returns:
        Twelve effective floats, January first.
    """
    if seasonality.monthly is not None:
        raw = seasonality.monthly
    elif seasonality.profile != "none":
        raw = SEASONALITY_PROFILES[seasonality.profile]
    else:
        return (1.0,) * 12
    return tuple(1.0 + seasonality.amplitude * (value - 1.0) for value in raw)


def _seasonality_factor(monthly: tuple[float, ...], day: date) -> float:
    """Return the seasonality multiplier for one UTC calendar date.

    Each month's value is treated as the level at the midpoint of the month (the 15th) and
    the curve interpolates linearly by day between adjacent midpoints, wrapping December to
    January across the year boundary. Evaluating per date keeps the multiplier constant
    within a UTC day and removes any step at a month boundary.

    Args:
        monthly: Twelve effective monthly values, January first.
        day: The UTC calendar date to evaluate.

    Returns:
        The interpolated seasonal multiplier.
    """
    month = day.month
    if day.day < 15:
        previous_month = 12 if month == 1 else month - 1
        previous_year = day.year - 1 if month == 1 else day.year
        previous_date = date(previous_year, previous_month, 15)
        next_date = date(day.year, month, 15)
        previous_value = monthly[previous_month - 1]
        next_value = monthly[month - 1]
    else:
        next_month = 1 if month == 12 else month + 1
        next_year = day.year + 1 if month == 12 else day.year
        previous_date = date(day.year, month, 15)
        next_date = date(next_year, next_month, 15)
        previous_value = monthly[month - 1]
        next_value = monthly[next_month - 1]
    span_days = (next_date - previous_date).days
    fraction = (day - previous_date).days / span_days
    return previous_value + (next_value - previous_value) * fraction


def long_term_factor(
    policy: DemandPolicy,
    block_start_utc: datetime,
    run_start_utc: datetime,
    *,
    resource_type: str | None = None,
) -> float:
    """Return the slow demand multiplier for one block: seasonal x trend x month-end.

    This is the long-term half of the demand curve and is constant within one UTC calendar
    date. It is applied to elastic attributes without damping (so autoscaled capacities
    follow a slow change fully), and not to storage attributes, which compound through
    :func:`storage_daily_growth` instead.

    The seasonality part interpolates the effective monthly values between mid-month
    points (see :func:`effective_monthly_values`). The trend part compounds
    ``(1 + pct / 100) ** (elapsed_days / 30)`` from the simulation's start UTC date, so
    day zero is the baseline. The month-end part multiplies blocks on the last three UTC
    calendar days of a month by ``month_end_factor``.

    Args:
        policy: The base policy, before ``resource_type``'s override is merged in.
        block_start_utc: A demand block start, as returned by :func:`demand_block_start`.
        run_start_utc: The simulation's start timestamp; trend is anchored to its UTC date.
        resource_type: The resource's ``Resource.resource_type``, when the caller has one.

    Returns:
        The combined multiplier, or exactly ``1.0`` when the policy is disabled or all
        three long-term knobs are at their defaults.
    """
    resolved = policy.for_resource_type(resource_type) if resource_type is not None else policy
    if not resolved.enabled:
        return 1.0
    day = _as_utc(block_start_utc).date()
    factor = 1.0
    seasonality = resolved.seasonality
    if seasonality.monthly is not None or seasonality.profile != "none":
        factor *= _seasonality_factor(effective_monthly_values(seasonality), day)
    if resolved.trend_pct_per_month != 0.0:
        elapsed_days = (day - _as_utc(run_start_utc).date()).days
        trend = math.pow(1.0 + resolved.trend_pct_per_month / 100.0, elapsed_days / _DAYS_PER_MONTH)
        factor *= trend
    if resolved.month_end_factor != 1.0:
        last_day = calendar.monthrange(day.year, day.month)[1]
        if day.day > last_day - 3:
            factor *= resolved.month_end_factor
    return factor


def damped(factor: float, damping: float = 0.5) -> float:
    """Pull a request-volume multiplier part of the way back toward ``1.0``.

    Capacity autoscales against load but never one-for-one: a managed table's provisioned
    capacity, a container service's task count or a node group's size follows the shape of the
    curve without its full swing, because scaling is throttled and the provider both absorbs
    short spikes and leaves headroom.

    Args:
        factor: The demand multiplier to damp.
        damping: How much of the swing to keep. ``0.5`` keeps half.

    Returns:
        ``1.0 + damping * (factor - 1.0)``.
    """
    return 1.0 + damping * (factor - 1.0)


def storage_daily_growth(
    policy: DemandPolicy,
    *,
    resource_type: str | None = None,
) -> float:
    """Return the once-a-day growth factor for storage attributes.

    Storage accumulates rather than following the working week: a bucket's bytes or a log
    group's retained bytes grow a little every day, and only shrink when retention or a delete
    says so. A monthly percentage is turned into a daily compound rate so a 30-day month grows
    by exactly the declared percentage.

    Args:
        policy: The base policy, before ``resource_type``'s override is merged in.
        resource_type: The resource's ``Resource.resource_type``, when the caller has one.

    Returns:
        ``(1 + pct / 100) ** (1 / 30)``.
    """
    resolved = policy.for_resource_type(resource_type) if resource_type is not None else policy
    return math.pow(1.0 + resolved.storage_growth_pct_per_month / 100.0, 1.0 / _DAYS_PER_MONTH)


def storage_noise_unit(
    seed: int,
    resource_id: str,
    day_utc: datetime,
) -> float:
    """Return ``resource_id``'s storage noise draw for one UTC day, in ``[-1, 1)``.

    Storage uses its own hash domain so its noise is not the elastic factor's noise wearing a
    different hat: a bucketing accident that made the two coincide would make a day of growth
    look like a traffic swing.

    Args:
        seed: The scenario seed.
        resource_id: The resource's id.
        day_utc: Any timestamp on the day to draw for.

    Returns:
        A float in ``[-1, 1)``.
    """
    draw = _unit_draw(_STORAGE_DOMAIN, seed, resource_id, _as_utc(day_utc).date().isoformat())
    return 2.0 * draw - 1.0
