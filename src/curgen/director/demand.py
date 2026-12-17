"""FluxDirector mixin: the demand process that varies metered attributes over time.

Every service but EC2 used to bill the same quantity every hour of every day: the metered
attributes that make up a resource's billing key -- a function's ``invocations_per_hour``, a
queue's ``monthly_requests``, a bucket's ``storage_bytes`` -- came from the resource's create
path and only moved when a scripted ``update_*`` event fired. That is not what a bill looks
like. Weekday traffic runs several times weekend traffic, business hours peak against the
night, and each resource carries its own noise on top.

:class:`DemandDirectorMixin` is the stateful half of the demand process
(:mod:`curgen.demand` is the pure half). Each hour it recomputes the demand multiplier for the
resources whose metered attributes can vary, captures each attribute's baseline once, and
mutates the attribute to ``baseline * multiplier``. It deliberately does this by *changing the
resource* rather than by scaling a price at render time:

- CUR 2.0 reports a quantity and a rate per row, and so does FOCUS. A demand curve has to move
  the quantity, not the rate.
- Routing the mutation through the director's billing-change chokepoint splits the interval
  ledger at exactly the hours the quantity moved, so the rendered hours are piecewise-flat and
  every renderer (CUR 2.0, FOCUS, ground truth, the commitment allocators) sees the same
  numbers without a demand concept of its own.
- A scripted ``update_*`` event and the demand curve therefore write the same attributes
  through the same path. When a scripted event moves an attribute, the next hour's pass adopts
  the scripted value as the new baseline instead of compounding on top of it, so the script
  wins for the hour it fires and the curve resumes from the level the script chose.

Baselines are captured, never compounded. Each attribute's state keeps the baseline it was
first seen at, so a week of multipliers of 0.55 on a weekend cannot drag the weekday quantity
down with it, and two runs of the same scenario produce the same quantities because the
multiplier is a hash of (seed, resource id, UTC date) rather than a draw from any generator.

Only services with a metered attribute take part. A flat fee (the EKS cluster charge, a KMS
key's monthly fee, a Secrets Manager secret) or a fixed instance count (EC2, EBS, RDS,
ElastiCache, OpenSearch, Redshift, ECS tasks) has nothing for a demand curve to move, and those
types simply have no row in :data:`DEMAND_ATTRIBUTES`.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Literal

from curgen.billing_interval import is_billable
from curgen.demand import (
    DemandPolicy,
    damped,
    demand_block_start,
    demand_factor,
    long_term_factor,
    storage_daily_growth,
    storage_noise_unit,
)
from curgen.models import EKSNodeGroupResource
from curgen.observers.base import DemandChangeDetail

if TYPE_CHECKING:
    from curgen.models import Resource

from curgen.director.core import DirectorCoreMixin


@dataclass(frozen=True)
class DemandAttribute:
    """One metered attribute the demand process varies.

    Attributes:
        name: The attribute name on the resource model, as read and written directly.
        kind: ``"elastic"`` for a quantity that tracks request volume (recomputed at every
            demand-block boundary), ``"storage"`` for bytes that accumulate and only grow once
            a day.
        damped: Whether the multiplier is halved toward ``1.0`` before it is applied, for
            capacity that autoscales but does not swing as far as the load it serves.
        is_int: Whether the model field is an ``int``. Rounding and the type written back have
            to match, or the value lands in the billing key as ``1000.0`` instead of ``1000``.
        minimum: Floor the model itself implies (``ge=1`` for a request count, ``ge=0`` for a
            byte count).
    """

    name: str
    kind: Literal["elastic", "storage"]
    damped: bool
    is_int: bool
    minimum: float


#: What the demand process varies, keyed by ``Resource.resource_type``. The keys mirror
#: :data:`curgen.demand.DEMAND_VARIABLE_SERVICES`, which is also the vocabulary
#: ``demand.overrides`` accepts. Services absent from this table -- EC2, EBS, RDS,
#: ElastiCache, OpenSearch, Redshift, DynamoDB storage, the EKS cluster fee, the KMS key fee,
#: Secrets Manager's per-secret fee and every RI/SP row -- stay flat on purpose: none of
#: their priced attributes tracks request volume. The two ECS resources are the pair worth
#: spelling out: a standalone ``ecs_task`` resource is flat, while an ``ecs_service`` is not
#: -- its task count (``desired_count`` / ``running_count``) is in the table below and is
#: varied.
DEMAND_ATTRIBUTES: dict[str, tuple[DemandAttribute, ...]] = {
    "lambda": (DemandAttribute("invocations_per_hour", "elastic", False, True, 1.0),),
    "natgateway": (DemandAttribute("data_processed_gb", "elastic", False, False, 0.0),),
    "cloudfront": (
        DemandAttribute("monthly_requests", "elastic", False, True, 1.0),
        DemandAttribute("data_transfer_gb", "elastic", False, False, 0.0),
    ),
    "apigateway": (DemandAttribute("monthly_requests", "elastic", False, True, 1.0),),
    "sqs": (DemandAttribute("monthly_requests", "elastic", False, True, 1.0),),
    "sns": (DemandAttribute("monthly_notifications", "elastic", False, True, 1.0),),
    "kms": (DemandAttribute("monthly_requests", "elastic", False, True, 1.0),),
    "secretsmanager": (DemandAttribute("monthly_api_calls", "elastic", False, True, 1.0),),
    "cloudwatchlogs": (
        DemandAttribute("ingested_bytes_per_month", "elastic", False, True, 1.0),
        DemandAttribute("stored_bytes", "storage", False, True, 0.0),
    ),
    "bedrock": (
        DemandAttribute("hourly_input_tokens", "elastic", False, True, 0.0),
        DemandAttribute("hourly_output_tokens", "elastic", False, True, 0.0),
        DemandAttribute("hourly_cache_read_tokens", "elastic", False, True, 0.0),
        DemandAttribute("hourly_cache_write_tokens", "elastic", False, True, 0.0),
    ),
    "elb": (DemandAttribute("lcu_hours", "elastic", False, False, 0.0),),
    "dynamodb": (
        DemandAttribute("read_capacity_units", "elastic", True, True, 1.0),
        DemandAttribute("write_capacity_units", "elastic", True, True, 1.0),
    ),
    "ecs_service": (
        DemandAttribute("desired_count", "elastic", True, True, 1.0),
        DemandAttribute("running_count", "elastic", True, True, 1.0),
    ),
    "eks_nodegroup": (DemandAttribute("desired_size", "elastic", True, True, 1.0),),
    "s3": (DemandAttribute("storage_bytes", "storage", False, True, 0.0),),
}


@dataclass
class DemandState:
    """The demand process's memory for one (resource, attribute) pair.

    Attributes:
        baseline: The attribute's value as it was before the demand process touched it, or as
            a scripted ``update_*`` event last set it. Multipliers are always applied to this
            and never to the previous result, so factors cannot compound. For a storage
            attribute this composes with yesterday's growth, so it already carries the trend.
        origin: The baseline before any storage growth: the declared value, or the value a
            scripted ``update_*`` event last set. For an elastic attribute it equals
            ``baseline``. This is what demand ground truth reports as the attribute's
            baseline, so the bill at baseline attributes is the no-demand bill.
        last_set: The value this process last wrote. A current value that differs means
            something else has changed the attribute, and the baseline has to be re-captured.
        last_block: The demand block start this attribute was last recomputed for, so an hour
            tick whose block has not moved can skip the attribute entirely instead of
            recomputing an identical value. Storage compares only its date (bytes grow once per
            UTC day, not once per block); ``None`` means nothing has been recomputed yet.
        rebase: Set by :meth:`DirectorCoreMixin._demand_rebase` when a scripted ``update_*``
            explicitly wrote this attribute, even if the value equals ``last_set``. The next
            recompute adopts the current value as the new baseline and clears the flag.
    """

    baseline: float
    origin: float
    last_set: float
    last_block: datetime | None
    rebase: bool = False


#: How far the per-day storage jitter can pull the growth curve, as a fraction of the policy's
#: elastic noise. Storage noise is small on purpose: bytes accumulate, they do not spike.
_STORAGE_NOISE_WEIGHT = 0.25


class DemandDirectorMixin(DirectorCoreMixin):
    """The stateful demand process: recompute, clamp, mutate, record.

    Mixed into :class:`curgen.director.core.FluxDirector` alongside the service mixins. It has
    no SimPy process of its own -- :meth:`_apply_demand` is called from the hour tick before
    the hour's scripted events run -- and it draws nothing from ``world.random``: every
    multiplier is a stable hash of the scenario seed, the resource id and the UTC date.
    """

    def _apply_demand(self, timestamp: datetime) -> None:
        """Apply the demand multiplier for the block containing ``timestamp``.

        Called once per simulated hour, before the hour's scripted events, so a scripted
        event in the same hour still wins and every observer's hour-boundary snapshot already
        reflects the new block. Recomputation is idempotent inside a block: the multiplier is
        constant there, so after the first hour the recomputed value equals what is already
        stored and nothing is recorded. Only a resource whose attributes actually moved gets a
        ledger record and an observer notification.

        The idempotence is checked, not rediscovered: a resource this process already priced
        for this block, whose attributes nothing else has touched since, is skipped by
        :meth:`_is_up_to_date` before the billability check, the policy resolution, the hash
        draw and the clamp are paid for. Be honest about the shape of the loop: it still walks
        every resource in the world once per hour tick, so the scan is O(resources). What the
        check makes cheap is everything after the scan -- for an already-priced resource it
        costs a dict lookup and a float compare per attribute, and the expensive work
        (hashing, the billability check, the ledger record, the observer notification) is
        O(changes). That constant factor is why a 10k-resource EC2-only world costs about
        0.6 ms per tick despite visiting all 10k.

        Args:
            timestamp: The simulation time of the hour tick.
        """
        if not self.demand_policy.enabled:
            return
        resolved_policies: dict[str, DemandPolicy] = {}
        block_starts: dict[str, datetime] = {}
        for resource in self.world.resources.values():
            rows = DEMAND_ATTRIBUTES.get(resource.resource_type)
            if rows is None:
                continue
            policy = resolved_policies.get(resource.resource_type)
            if policy is None:
                policy = self.demand_policy.for_resource_type(resource.resource_type)
                resolved_policies[resource.resource_type] = policy
            block_start = block_starts.get(resource.resource_type)
            if block_start is None:
                # Resolve the block per resource type: a per-type cadence override can switch a
                # service between the hourly business profile and the three-block curve.
                block_start = demand_block_start(timestamp, policy)
                block_starts[resource.resource_type] = block_start
            # The cheap check comes first: every attribute already priced for this block and
            # untouched since means there is nothing to do for this resource. The loop is
            # inlined rather than an ``all(...)`` generator on purpose -- it is the hot path,
            # run for every varied resource on every hour tick.
            states = self._demand_state.get(resource.id)
            if states is not None:
                stale = False
                for row in rows:
                    if not self._is_up_to_date(resource, row, states.get(row.name), block_start):
                        stale = True
                        break
                if not stale:
                    continue
            # Pending and terminated resources produce no records; touching their attributes
            # would dirty the world state for nothing.
            if not is_billable(resource=resource):
                continue
            changed = False
            factors: dict[str, float] = {}
            for row in rows:
                row_changed, applied_factor = self._apply_demand_attribute(
                    resource, row, policy, block_start
                )
                if row_changed:
                    changed = True
                if applied_factor is not None:
                    if row.kind == "elastic":
                        factors["elastic"] = applied_factor
                    elif row.kind not in factors:
                        factors[row.kind] = applied_factor
            if changed:
                detail = self._demand_change_detail(resource, rows, factors)
                self._notify_demand_change(resource, timestamp, detail)

    @staticmethod
    def _is_up_to_date(
        resource: Resource,
        row: DemandAttribute,
        state: DemandState | None,
        block_start: datetime,
    ) -> bool:
        """Whether an attribute already carries this block's value and needs no recompute.

        This is the demand process's fast path: a dict lookup and one float comparison per
        attribute, in place of a ``blake2b`` draw, a ``DemandState`` construction and a clamp.
        It answers the same question the recompute would, so skipping on ``True`` cannot change
        output.

        Args:
            resource: The resource the attribute belongs to.
            row: The attribute's demand table row.
            state: The attribute's recorded state, or ``None`` if it was never recomputed.
            block_start: The start of the current demand block.

        Returns:
            ``True`` when this process computed the attribute for this block and nothing has
            changed it since. Elastic attributes require the same block start; storage
            attributes only the same UTC date, because bytes grow once a day. A value that
            differs from ``state.last_set`` means a scripted ``update_*`` moved the attribute,
            so it is *not* up to date and the next pass re-bases on the new value. A flagged
            state is likewise stale even if its value still equals ``last_set``.
        """
        if state is None or state.last_block is None:
            return False
        if state.rebase:
            return False
        if row.kind == "storage":
            if state.last_block.date() != block_start.date():
                return False
        elif state.last_block != block_start:
            return False
        return float(getattr(resource, row.name)) == state.last_set

    def _apply_demand_attribute(
        self,
        resource: Resource,
        row: DemandAttribute,
        policy: DemandPolicy,
        block_start: datetime,
    ) -> tuple[bool, float | None]:
        """Recompute one attribute of one resource.

        Args:
            resource: The billable resource to update.
            row: The attribute's demand table row.
            policy: The policy already resolved for this resource type.
            block_start: The start of the demand block, as :func:`demand_block_start` returns.

        Returns:
            ``(changed, factor)``: whether the attribute's value actually changed, and the
            multiplier applied to its baseline. For a storage attribute ``factor`` is the
            cumulative growth against the pre-growth baseline (``value / origin``). Skipped
            attributes report ``None`` because no new multiplier was computed.
        """
        states = self._demand_state.setdefault(resource.id, {})
        state = states.get(row.name)
        if self._is_up_to_date(resource, row, state, block_start):
            return False, None
        current = float(getattr(resource, row.name))
        if row.kind == "storage":
            if (
                state is not None
                and state.last_block is not None
                and (state.last_block.date() == block_start.date())
            ):
                return False, None
            # A scripted event that resized the bucket is the new baseline; otherwise grow
            # yesterday's baseline by one day of storage trend.
            if state is None or current != state.last_set or state.rebase:
                origin = current
                baseline = current
            else:
                assert state is not None
                origin = state.origin
                baseline = state.baseline * storage_daily_growth(
                    policy, resource_type=resource.resource_type
                )
            jitter = 1.0 + _STORAGE_NOISE_WEIGHT * policy.noise * storage_noise_unit(
                self.scenario.seed, resource.id, block_start
            )
            new_value = self._clamp(resource, row, baseline * jitter)
            factor = float(new_value) / origin if origin else 1.0
            origin_baseline = origin
        else:
            # Adopt a value something else set (a scripted update) as the new baseline rather
            # than compounding this block's factor onto it.
            baseline = (
                current
                if state is None or current != state.last_set or state.rebase
                else state.baseline
            )
            factor = demand_factor(
                policy,
                self.scenario.seed,
                resource.id,
                block_start,
                resource_type=resource.resource_type,
            )
            if row.damped:
                factor = damped(factor)
            long_term = long_term_factor(
                policy,
                block_start,
                self._demand_run_start,
                resource_type=resource.resource_type,
            )
            if long_term != 1.0:
                # Long-term variation multiplies the short-term factor after damping, so a
                # slow change is followed in full even by an autoscaled attribute, and the
                # combined factor keeps the same floor. Skipping the multiply at 1.0 keeps
                # default runs bit-for-bit identical to before the feature existed.
                factor = max(policy.min_factor, factor * long_term)
            new_value = self._clamp(resource, row, baseline * factor)
            origin_baseline = baseline
        states[row.name] = DemandState(
            baseline=baseline,
            origin=origin_baseline,
            last_set=float(new_value),
            last_block=block_start,
        )
        if float(new_value) == current:
            return False, factor
        setattr(resource, row.name, new_value)
        return True, factor

    def _demand_change_detail(
        self,
        resource: Resource,
        rows: tuple[DemandAttribute, ...],
        factors: Mapping[str, float],
    ) -> DemandChangeDetail:
        """Describe the baseline, new value and multiplier behind one demand change.

        Args:
            resource: The resource whose attributes just moved.
            rows: The demand table rows owned by this resource type.
            factors: The factor computed per attribute kind (``"elastic"`` / ``"storage"``).

        Returns:
            The detail passed to observers. Every attribute the demand process owns on this
            resource appears, with its pre-growth baseline and current value, not only the
            attributes whose value changed on this block.
        """
        states = self._demand_state.get(resource.id, {})
        attributes: dict[str, tuple[float, float]] = {}
        for row in rows:
            state = states.get(row.name)
            value = float(getattr(resource, row.name))
            baseline = state.origin if state is not None else value
            attributes[row.name] = (baseline, value)
        factor = factors.get("elastic")
        if factor is None:
            factor = factors.get("storage", 1.0)
        return DemandChangeDetail(factor=float(factor), attributes=attributes)

    def _clamp(self, resource: Resource, row: DemandAttribute, value: float) -> int | float:
        """Clamp and round a computed attribute value to what its model field accepts.

        Args:
            resource: The resource being updated, for the bounds only EKS node groups carry.
            row: The attribute's demand table row.
            value: The raw ``baseline * factor`` value.

        Returns:
            An ``int`` for an int field and a 3-decimal ``float`` for a float field, inside the
            model's valid range.

        Note:
            An EKS node group's ``desired_size`` must also stay inside its own
            ``[min_size, max_size]`` window, otherwise the modelled capacity contradicts the
            autoscaling group it belongs to. The floor is at least one node, matching
            ``desired_size``'s own ``ge=0`` plus the reality that a group scaled to zero would
            stop serving traffic for the whole block.
        """
        low = row.minimum
        high = math.inf
        if isinstance(resource, EKSNodeGroupResource):
            low = max(low, float(max(1, resource.min_size)))
            high = float(max(1, resource.max_size))
        if row.is_int:
            return int(min(max(round(value), low), high))
        return round(min(max(value, low), high), 3)
