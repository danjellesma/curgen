"""Monthly volume tiers: which rate each hour of metered usage is billed at.

AWS prices some meters by monthly volume: the first 10 TB of CloudFront data transfer in a
geography costs one rate, the next 40 TB a lower one. The volume counted is everything the
payer used on that meter since the start of the billing period, across all of its accounts
and resources, so no resource can work out its own rate alone.

The ``price_<svc>()`` methods stay unaware of that. They price at the first tier and put the
later tiers on :attr:`~curgen.pricing.LineItem.tiers`. This module decides how an hour's
usage divides between them:

- a *pool* is one meter whose usage counts together, named by its usage type. That already
  carries the region (or, for CloudFront, the edge geography) AWS tiers by.
- a :data:`TierMix` says how one pool's usage in one hour divides between tiers. Almost every
  hour lies inside one tier. Only the hour that crosses a boundary has two or more, and then
  every resource in the pool takes the same split, so no resource's cost depends on the order
  resources are visited in.
- :class:`TierMeter` turns each hour's usage per pool into that hour's mix. Ground truth runs
  one during the simulation. :func:`apply_usage_tiers` runs one over the closed ledger for
  CUR 2.0 and FOCUS, and cuts intervals where the mix changes. Sharing the meter is what makes
  the bill and ground truth agree to the last digit.

Usage is counted in whole trillionths of a unit, so totals are exact and never depend on the
order of addition.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import ROUND_HALF_EVEN, Decimal
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from curgen.billing_interval import BillingInterval
    from curgen.pricing import LineItem, PricingLoader

__all__ = [
    "FIRST_TIER",
    "TIERED_SERVICES",
    "PoolUsage",
    "TierMeter",
    "TierMix",
    "apply_tier_mixes",
    "apply_usage_tiers",
    "first_billed_hour",
    "pool_usage",
    "sum_pool_usage",
]

#: How one pool's usage in one hour divides between tiers: ``(tier, units, total)`` with
#: ``units / total`` of the hour's usage in ``tier``, counted from 0. Lowest tier first.
TierMix = tuple[tuple[int, int, int], ...]

#: The mix of an hour that lies entirely in the first tier, the rate every item starts at.
FIRST_TIER: TierMix = ()

#: Resource types with at least one meter AWS prices by monthly volume.
TIERED_SERVICES = frozenset(
    {"apigateway", "cloudfront", "cloudwatch_metrics", "s3", "vpc_endpoint"}
)

_HOUR = timedelta(hours=1)
_UNITS = Decimal(10) ** 12


@dataclass(frozen=True)
class PoolUsage:
    """One hour's usage of one pool.

    Attributes:
        units: Usage in trillionths of the meter's unit.
        thresholds: Where each tier after the first starts, in the same units.
    """

    units: int
    thresholds: tuple[int, ...]


def _to_units(quantity: Decimal) -> int:
    """Return ``quantity`` in whole trillionths of a unit."""
    return int((quantity * _UNITS).to_integral_value(rounding=ROUND_HALF_EVEN))


def pool_usage(items: Iterable[LineItem]) -> dict[str, PoolUsage]:
    """Return one resource's hourly usage of every tiered pool it draws on.

    Args:
        items: The line items of one resource-hour.

    Returns:
        Usage by pool, without pools it does not use.
    """
    usage: dict[str, PoolUsage] = {}
    for item in items:
        if not item.tiers or item.quantity <= 0:
            continue
        units = _to_units(item.quantity)
        if units:
            usage[item.usage_type] = PoolUsage(
                units, tuple(_to_units(tier.above) for tier in item.tiers)
            )
    return usage


def sum_pool_usage(usages: Iterable[Mapping[str, PoolUsage]]) -> dict[str, PoolUsage]:
    """Add up the hourly usage of many resources, pool by pool."""
    total: dict[str, PoolUsage] = {}
    for usage in usages:
        for pool, used in usage.items():
            before = total.get(pool)
            total[pool] = (
                used if before is None else PoolUsage(before.units + used.units, before.thresholds)
            )
    return total


class TierMeter:
    """Counts each pool's usage since the start of the billing period.

    Usage before the simulation starts is unknown, so the first month counts from zero at
    the start of the run. The count returns to zero at each UTC month start.
    """

    def __init__(self) -> None:
        self._month: tuple[int, int] | None = None
        self._used: dict[str, int] = {}

    def advance(self, hour: datetime, usage: Mapping[str, PoolUsage]) -> dict[str, TierMix]:
        """Bill one hour of usage and return the mix each pool is billed at.

        Args:
            hour: The start of the hour. Hours must be given in order.
            usage: The whole payer's usage of each pool in that hour.

        Returns:
            The mix of every pool that is not entirely in its first tier.
        """
        month = (hour.year, hour.month)
        if month != self._month:
            self._month = month
            self._used.clear()
        mixes: dict[str, TierMix] = {}
        for pool, used in usage.items():
            before = self._used.get(pool, 0)
            self._used[pool] = before + used.units
            mix = _mix(before, used)
            if mix != FIRST_TIER:
                mixes[pool] = mix
        return mixes


def _mix(before: int, used: PoolUsage) -> TierMix:
    """Divide an hour's usage, starting at ``before`` used so far, between tiers."""
    after = before + used.units
    first = bisect_right(used.thresholds, before)
    last = max(first, bisect_left(used.thresholds, after))
    if first == last:
        # Written as the whole of one so that every full hour in a tier has an equal mix.
        return FIRST_TIER if first == 0 else ((first, 1, 1),)
    bounds = [before, *used.thresholds[first:last], after]
    return tuple(
        (first + offset, end - start, used.units)
        for offset, (start, end) in enumerate(zip(bounds, bounds[1:], strict=False))
    )


def apply_tier_mixes(items: Sequence[LineItem], mixes: Mapping[str, TierMix]) -> list[LineItem]:
    """Bill line items at the tiers their pools are in.

    Args:
        items: Line items priced at the first tier.
        mixes: The mix of each pool; a pool that is absent is in its first tier.

    Returns:
        The items, with a tiered one replaced by one item per tier it falls in. Quantities
        always add up to the original quantity exactly.
    """
    if not mixes:
        return list(items)
    billed: list[LineItem] = []
    for item in items:
        mix = mixes.get(item.usage_type, FIRST_TIER) if item.tiers else FIRST_TIER
        if mix == FIRST_TIER:
            billed.append(item)
            continue
        remaining = item.quantity
        for position, (tier, units, total) in enumerate(mix):
            is_last = position == len(mix) - 1
            quantity = remaining if is_last else item.quantity * units / total
            remaining -= quantity
            rate = item.rate if tier == 0 else item.tiers[tier - 1].rate
            billed.append(replace(item, quantity=quantity, rate=rate))
    return billed


def first_billed_hour(time: datetime) -> datetime:
    """Return the first hour boundary at or after ``time``, as hourly expansion anchors it."""
    truncated = time.replace(minute=0, second=0, microsecond=0)
    return truncated if truncated == time else truncated + _HOUR


@dataclass(frozen=True)
class _MixRun:
    """Consecutive hours in which one pool has one mix other than :data:`FIRST_TIER`."""

    start: datetime
    end: datetime
    mix: TierMix


def _pool_runs(
    changes: Mapping[datetime, int], thresholds: tuple[int, ...], pool: str
) -> list[_MixRun]:
    """Return when one pool leaves its first tier, from its changes in hourly usage."""
    meter = TierMeter()
    runs: list[_MixRun] = []
    units = 0
    hour, end = min(changes), max(changes)
    while hour < end:
        units += changes.get(hour, 0)
        usage = {pool: PoolUsage(units, thresholds)} if units else {}
        mix = meter.advance(hour, usage).get(pool, FIRST_TIER)
        following = hour + _HOUR
        if mix != FIRST_TIER:
            if runs and runs[-1].end == hour and runs[-1].mix == mix:
                runs[-1] = _MixRun(runs[-1].start, following, mix)
            else:
                runs.append(_MixRun(hour, following, mix))
        hour = following
    return runs


def apply_usage_tiers(
    intervals: Sequence[BillingInterval], pricing_loader: PricingLoader
) -> list[BillingInterval]:
    """Cut intervals so that each one is billed at a single tier mix throughout.

    Args:
        intervals: Every closed, billable interval of the run. The volume a tier counts is
            the whole payer's, so a subset would be billed at the wrong tiers.
        pricing_loader: Loader for AWS pricing data.

    Returns:
        The intervals in the same order, each replaced by its pieces where its pool changes
        tier. A run that never leaves the first tier gets equal intervals back.
    """
    from curgen.expansion import get_interval_line_items

    usage_by_key: dict[tuple[object, ...], dict[str, PoolUsage]] = {}
    usages: dict[int, dict[str, PoolUsage]] = {}
    changes: dict[str, dict[datetime, int]] = defaultdict(lambda: defaultdict(int))
    thresholds: dict[str, tuple[int, ...]] = {}
    for index, interval in enumerate(intervals):
        if interval.resource_type not in TIERED_SERVICES:
            continue
        cache_key = (interval.resource_type, interval.region, interval.key)
        usage = usage_by_key.get(cache_key)
        if usage is None:
            usage = pool_usage(get_interval_line_items(interval, pricing_loader))
            usage_by_key[cache_key] = usage
        first = first_billed_hour(interval.start_time)
        end = first_billed_hour(interval.end_time)
        if not usage or first >= end:
            continue
        usages[index] = usage
        for pool, used in usage.items():
            changes[pool][first] += used.units
            changes[pool][end] -= used.units
            thresholds.setdefault(pool, used.thresholds)

    runs = {pool: _pool_runs(changes[pool], thresholds[pool], pool) for pool in changes}
    if not any(runs.values()):
        return list(intervals)
    result: list[BillingInterval] = []
    for index, interval in enumerate(intervals):
        own_runs = {pool: runs[pool] for pool in usages.get(index, {}) if runs[pool]}
        result.extend(_cut(interval, own_runs) if own_runs else (interval,))
    return result


def _cut(interval: BillingInterval, runs: Mapping[str, list[_MixRun]]) -> list[BillingInterval]:
    """Cut one interval wherever one of its pools changes mix, and record the mixes."""
    first = first_billed_hour(interval.start_time)
    cuts: set[datetime] = set()
    overlapping: dict[str, list[_MixRun]] = {}
    for pool, pool_runs in runs.items():
        start = bisect_right(pool_runs, first, key=lambda run: run.end)
        stop = bisect_left(pool_runs, interval.end_time, key=lambda run: run.start)
        overlapping[pool] = pool_runs[start:stop]
        for run in overlapping[pool]:
            cuts.update((run.start, run.end))
    # A cut at the first billed hour would leave a piece that bills nothing.
    inner = sorted(cut for cut in cuts if first < cut < interval.end_time)
    starts = [interval.start_time, *inner]
    ends = [*inner, interval.end_time]
    pieces: list[BillingInterval] = []
    for start_time, end_time in zip(starts, ends, strict=True):
        hour = first_billed_hour(start_time)
        mixes = tuple(
            (pool, run.mix)
            for pool, pool_runs in overlapping.items()
            for run in pool_runs
            if run.start <= hour < run.end
        )
        pieces.append(replace(interval, start_time=start_time, end_time=end_time, tier_mixes=mixes))
    return pieces
