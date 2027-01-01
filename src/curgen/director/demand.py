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
from datetime import date, datetime
from typing import TYPE_CHECKING, Literal

from curgen.billing_interval import is_billable
from curgen.demand import (
    DemandPolicy,
    damped,
    demand_block_start,
    demand_factor_from_draw,
    demand_noise_draw,
    demand_shape,
    long_term_factor,
    storage_daily_growth,
    storage_noise_unit,
)
from curgen.models import (
    APIGatewayResource,
    AthenaWorkgroupResource,
    BedrockResource,
    CloudWatchLogsResource,
    DynamoDBResource,
    EKSNodeGroupResource,
    ELBResource,
    GlueCatalogResource,
    KMSKeyResource,
    LambdaResource,
    NATGatewayResource,
    S3BucketResource,
    SecretsManagerResource,
    SNSTopicResource,
    SQSQueueResource,
    TransitGatewayAttachmentResource,
    VPCEndpointResource,
)
from curgen.observers.base import DemandChangeDetail

if TYPE_CHECKING:
    from curgen.models import Resource

from curgen.director.core import DirectorCoreMixin

#: Resource types whose ``is_billable`` reads only state/sub-state enum fields, so a
#: cached answer is invalidated by every state notification. Types whose billability
#: also depends on a plain attribute -- ECS service ``running_count``, CloudFront
#: ``enabled``, data-transfer ``gb_per_hour`` -- are deliberately absent and are
#: re-checked every pass.
_STATE_BILLABLE_TYPES: frozenset[type[Resource]] = frozenset(
    {
        APIGatewayResource,
        AthenaWorkgroupResource,
        BedrockResource,
        CloudWatchLogsResource,
        DynamoDBResource,
        EKSNodeGroupResource,
        ELBResource,
        GlueCatalogResource,
        KMSKeyResource,
        LambdaResource,
        NATGatewayResource,
        S3BucketResource,
        SecretsManagerResource,
        SNSTopicResource,
        SQSQueueResource,
        TransitGatewayAttachmentResource,
        VPCEndpointResource,
    }
)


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
    "athena_workgroup": (DemandAttribute("monthly_tb_scanned", "elastic", False, False, 0.0),),
    "bedrock": (
        DemandAttribute("hourly_input_tokens", "elastic", False, True, 0.0),
        DemandAttribute("hourly_output_tokens", "elastic", False, True, 0.0),
        DemandAttribute("hourly_cache_read_tokens", "elastic", False, True, 0.0),
        DemandAttribute("hourly_cache_write_tokens", "elastic", False, True, 0.0),
    ),
    "glue_catalog": (
        DemandAttribute("monthly_requests", "elastic", False, True, 1.0),
        DemandAttribute("stored_objects", "storage", False, True, 0.0),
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
    "vpc_endpoint": (DemandAttribute("gb_per_hour", "elastic", False, False, 0.0),),
    "transit_gateway_attachment": (DemandAttribute("gb_per_hour", "elastic", False, False, 0.0),),
}


@dataclass(slots=True)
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
        last_token: The elastic ``(shape, noise_date, long_term)`` token this attribute was
            last recomputed with. Under the hourly ``business`` cadence the block moves every
            hour while a flat stretch keeps this token unchanged, so comparing tokens is what
            lets an already-correct attribute skip a recompute. ``None`` for storage attributes
            and for state that has not been recomputed yet.
        last_bounds: The ``(low, high)`` clamp window used the last time an elastic attribute
            on an EKS node group was recomputed, or ``None`` for every other attribute. A
            bounds-only scripted scale changes the clamp without changing the desired size, so
            the window is part of what makes the cached value current.
        last_factor: The elastic multiplier behind ``last_set``, or ``None`` for a storage
            attribute. An attribute skipped on a flat stretch still reports it, so a change to
            the same resource's storage attribute is described with the elastic factor in force.
    """

    baseline: float
    origin: float
    last_set: float
    last_block: datetime | None
    rebase: bool = False
    last_token: tuple[float, date, float] | None = None
    last_bounds: tuple[float, float] | None = None
    last_factor: float | None = None


@dataclass(frozen=True)
class _ElasticTick:
    """Per-resource-type work for one hour tick that does not depend on the resource.

    Attributes:
        block_start: The start of the demand block for the resource type.
        shape: The ``day_factor * level`` product from :func:`curgen.demand.demand_shape`.
        noise_date: The local (business) or UTC date that keys the per-resource noise draw.
        long_term: The seasonal x trend x month-end multiplier for the block.
        token: ``(shape, noise_date, long_term)``; elastic attributes are current when they
            were last computed with the same token (and their value and clamp bounds match).
    """

    block_start: datetime
    shape: float
    noise_date: date
    long_term: float
    token: tuple[float, date, float]


#: How far the per-day storage jitter can pull the growth curve, as a fraction of the policy's
#: elastic noise. Storage noise is small on purpose: bytes accumulate, they do not spike.
_STORAGE_NOISE_WEIGHT = 0.25

#: Smallest entry count the demand cache prune waits for, so a tiny world is not scanned on
#: every hour tick while a large one still bounds its caches to twice its live resource count.
_MIN_DEMAND_CACHE_LIMIT = 1024


def _clamp_bounds(resource: Resource, row: DemandAttribute) -> tuple[float, float]:
    """Return the ``(low, high)`` window an attribute's value must be clamped into.

    Args:
        resource: The resource being updated, for the bounds only EKS node groups carry.
        row: The attribute's demand table row.

    Returns:
        The model's implied floor (``row.minimum``) unless an EKS node group narrows it with
        its own ``[min_size, max_size]`` window, and the ceiling (unbounded except for EKS).

    Note:
        An EKS node group's ``desired_size`` must stay inside its own ``[min_size, max_size]``
        window, otherwise the modelled capacity contradicts the autoscaling group it belongs
        to. The floor is at least one node, matching ``desired_size``'s own ``ge=0`` plus the
        reality that a group scaled to zero would stop serving traffic for the whole block.
    """
    low = row.minimum
    high = math.inf
    if isinstance(resource, EKSNodeGroupResource):
        low = max(low, float(max(1, resource.min_size)))
        high = float(max(1, resource.max_size))
    return low, high


class DemandDirectorMixin(DirectorCoreMixin):
    """The stateful demand process: recompute, clamp, mutate, record.

    Mixed into :class:`curgen.director.core.FluxDirector` alongside the service mixins. It has
    no SimPy process of its own -- :meth:`_apply_demand` is called from the hour tick before
    the hour's scripted events run -- and it draws nothing from ``world.random``: every
    multiplier is a stable hash of the scenario seed, the resource id and the UTC date.
    """

    #: Per-resource ``(noise_date, unit_draw)`` cache, created on the first hour tick. The
    #: elastic noise draw is keyed by resource and local (or UTC) date, so a resource draws
    #: once a day instead of once per attribute per block. A class-level ``None`` keeps the
    #: mixin from needing its own ``__init__``; each director assigns its own dict.
    _demand_noise_cache: dict[str, tuple[date, float]] | None = None

    #: Entry count that triggers a prune of the noise and demand-state caches, sized from the
    #: live world and reset after each prune. Pruning drops entries for resources that no
    #: longer exist, so a long run with stochastic churn cannot grow either cache with the run
    #: length. Zero on the first tick.
    _demand_cache_limit: int = 0

    def _apply_demand(self, timestamp: datetime) -> None:
        """Apply the demand multiplier for the block containing ``timestamp``.

        Called once per simulated hour, before the hour's scripted events, so a scripted
        event in the same hour still wins and every observer's hour-boundary snapshot already
        reflects the new block. Recomputation is idempotent inside a block: the multiplier is
        constant there, so after the first hour the recomputed value equals what is already
        stored and nothing is recorded. Only a resource whose attributes actually moved gets a
        ledger record and an observer notification.

        The idempotence is checked, not rediscovered: a resource this process already priced
        for this tick's elastic token (or storage date) and whose attributes nothing else has
        touched since is skipped by :meth:`_is_up_to_date` before the billability check, the
        noise draw and the clamp are paid for. Under the hourly ``business`` cadence the block
        moves every hour while a flat stretch leaves the elastic token unchanged, so peak,
        night and weekend hours still take the fast path; only ramps, a local-date change and
        a clamp-window change recompute. Be honest about the shape of the loop: it still walks
        every resource in the world once per hour tick, so the scan is O(resources). What the
        check makes cheap is everything after the scan -- for an already-priced resource it
        costs a dict lookup and a comparison per attribute, and the expensive work (the noise
        draw, the billability check, the ledger record, the observer notification) is
        O(changes). That constant factor is why a 10k-resource EC2-only world costs about
        0.6 ms per tick despite visiting all 10k.

        Args:
            timestamp: The simulation time of the hour tick.
        """
        if not self.demand_policy.enabled:
            return
        noise_cache = self._demand_noise_cache
        if noise_cache is None:
            noise_cache = {}
            self._demand_noise_cache = noise_cache
        resources = self.world.resources
        billable_cache = self._demand_billable
        if (
            len(noise_cache) >= self._demand_cache_limit
            or len(billable_cache) >= self._demand_cache_limit
        ):
            # Drop state, noise and billability entries for resources that have left the
            # world, and size the next prune threshold from the live world so the maps stay
            # bounded over a long run with resource churn.
            live_ids = resources.keys()
            for resource_id in list(noise_cache):
                if resource_id not in live_ids:
                    del noise_cache[resource_id]
            for resource_id in list(self._demand_state):
                if resource_id not in live_ids:
                    del self._demand_state[resource_id]
            for resource_id in list(billable_cache):
                if resource_id not in live_ids:
                    del billable_cache[resource_id]
            self._demand_cache_limit = max(_MIN_DEMAND_CACHE_LIMIT, len(resources) * 2)
        resolved_policies: dict[str, DemandPolicy] = {}
        elastic_ticks: dict[str, _ElasticTick] = {}
        for resource in resources.values():
            rows = DEMAND_ATTRIBUTES.get(resource.resource_type)
            if rows is None:
                continue
            policy = resolved_policies.get(resource.resource_type)
            if policy is None:
                policy = self.demand_policy.for_resource_type(resource.resource_type)
                resolved_policies[resource.resource_type] = policy
            tick = elastic_ticks.get(resource.resource_type)
            if tick is None:
                # Resolve the block and the resource-independent curve per resource type: a
                # per-type cadence override can switch a service between the hourly business
                # profile and the three-block curve.
                block_start = demand_block_start(timestamp, policy)
                shape, noise_date = demand_shape(policy, block_start)
                long_term = long_term_factor(policy, block_start, self._demand_run_start)
                tick = _ElasticTick(
                    block_start=block_start,
                    shape=shape,
                    noise_date=noise_date,
                    long_term=long_term,
                    token=(shape, noise_date, long_term),
                )
                elastic_ticks[resource.resource_type] = tick
            # The cheap check comes first: every attribute already priced for this tick's
            # token and untouched since means there is nothing to do for this resource. The
            # loop is inlined rather than an ``all(...)`` generator on purpose -- it is the hot
            # path, run for every varied resource on every hour tick.
            known_stale_row: DemandAttribute | None = None
            states = self._demand_state.get(resource.id)
            if states is not None:
                stale = False
                for row in rows:
                    if not self._is_up_to_date(resource, row, states.get(row.name), tick):
                        known_stale_row = row
                        stale = True
                        break
                if not stale:
                    continue
            # Pending and terminated resources produce no records; touching their attributes
            # would dirty the world state for nothing. Billability is cached only for the
            # state-only types and dropped on every state notification; types that also
            # read a plain attribute (ECS running_count, CloudFront enabled, transfer
            # volume) are re-checked each pass.
            if type(resource) in _STATE_BILLABLE_TYPES:
                billable = billable_cache.get(resource.id)
                if billable is None:
                    billable = is_billable(resource=resource)
                    billable_cache[resource.id] = billable
            else:
                billable = is_billable(resource=resource)
            if not billable:
                continue
            changed = False
            factors: dict[str, float] = {}
            had_states = states is not None
            if states is None:
                states = {}
                self._demand_state[resource.id] = states
            for row in rows:
                row_changed, applied_factor = self._apply_demand_attribute(
                    resource,
                    row,
                    policy,
                    tick,
                    noise_cache,
                    states,
                    check_state=had_states and row is not known_stale_row,
                )
                if row_changed:
                    changed = True
                if applied_factor is not None:
                    if row.kind == "elastic":
                        factors["elastic"] = applied_factor
                    elif row.kind not in factors:
                        factors[row.kind] = applied_factor
            if changed:
                if len(rows) == 1:
                    row = rows[0]
                    row_state = states[row.name]
                    factor_value = factors.get("elastic")
                    if factor_value is None:
                        factor_value = factors.get("storage", 1.0)
                    detail = DemandChangeDetail(
                        factor=float(factor_value),
                        attributes={
                            row.name: (
                                row_state.origin,
                                float(getattr(resource, row.name)),
                            )
                        },
                    )
                else:
                    detail = self._demand_change_detail(resource, rows, factors)
                self._notify_demand_change(resource, timestamp, detail)

    @staticmethod
    def _is_up_to_date(
        resource: Resource,
        row: DemandAttribute,
        state: DemandState | None,
        tick: _ElasticTick,
    ) -> bool:
        """Whether an attribute already carries this tick's value and needs no recompute.

        This is the demand process's fast path: a dict lookup and a few comparisons per
        attribute, in place of a ``blake2b`` draw, a ``DemandState`` construction and a clamp.
        It answers the same question the recompute would, so skipping on ``True`` cannot change
        output.

        Args:
            resource: The resource the attribute belongs to.
            row: The attribute's demand table row.
            state: The attribute's recorded state, or ``None`` if it was never recomputed.
            tick: The per-resource-type values for the current hour tick.

        Returns:
            ``True`` when this process computed the attribute for this tick and nothing has
            changed it since. Elastic attributes require the same elastic token (the flat
            stretches under the hourly business cadence keep it unchanged while the block
            moves), plus the same EKS clamp window once the block has moved; storage attributes
            only the same UTC date, because bytes grow once a day. A value that differs from
            ``state.last_set`` means a scripted ``update_*`` moved the attribute, so it is
            *not* up to date and the next pass re-bases on the new value. A flagged state is
            likewise stale even if its value still equals ``last_set``.
        """
        if state is None or state.last_block is None:
            return False
        if state.rebase:
            return False
        if row.kind == "storage":
            if state.last_block.date() != tick.block_start.date():
                return False
            return float(getattr(resource, row.name)) == state.last_set
        if state.last_block == tick.block_start:
            # Inside one coarse block the token cannot move, so the original fast path
            # (same block, untouched value) is still the cheapest exact answer. Keeping this
            # branch preserves the three-block curve's mid-block behavior even when a scripted
            # scale changes only EKS min/max bounds.
            return float(getattr(resource, row.name)) == state.last_set
        if state.last_token != tick.token:
            return False
        if float(getattr(resource, row.name)) != state.last_set:
            return False
        return not (
            isinstance(resource, EKSNodeGroupResource)
            and state.last_bounds != _clamp_bounds(resource, row)
        )

    def _noise_draw(
        self,
        resource_id: str,
        noise_date: date,
        cache: dict[str, tuple[date, float]],
    ) -> float:
        """Return the cached elastic noise unit draw for one resource and date.

        Args:
            resource_id: The resource's id.
            noise_date: The local (business) or UTC date the draw is keyed by.
            cache: The director's per-resource ``(date, draw)`` cache.

        Returns:
            The resource's stable unit draw in ``[0, 1)`` for ``noise_date``.
        """
        entry = cache.get(resource_id)
        if entry is not None and entry[0] == noise_date:
            return entry[1]
        draw = demand_noise_draw(self.scenario.seed, resource_id, noise_date)
        cache[resource_id] = (noise_date, draw)
        return draw

    def _apply_demand_attribute(
        self,
        resource: Resource,
        row: DemandAttribute,
        policy: DemandPolicy,
        tick: _ElasticTick,
        noise_cache: dict[str, tuple[date, float]],
        states: dict[str, DemandState],
        *,
        check_state: bool = True,
    ) -> tuple[bool, float | None]:
        """Recompute one attribute of one resource.

        Args:
            resource: The billable resource to update.
            row: The attribute's demand table row.
            policy: The policy already resolved for this resource type.
            tick: The per-resource-type curve values for the hour tick.
            noise_cache: The director's per-resource noise-draw cache.
            states: The resource's per-attribute demand state mapping.
            check_state: Whether to repeat the up-to-date check. The caller has
                already established that this row is stale when it scans a resource,
                so the common single-row case skips the duplicate check.

        Returns:
            ``(changed, factor)``: whether the attribute's value actually changed, and the
            multiplier applied to its baseline. For a storage attribute ``factor`` is the
            cumulative growth against the pre-growth baseline (``value / origin``). A skipped
            elastic attribute reports the multiplier still in force, a skipped storage
            attribute ``None``.
        """
        block_start = tick.block_start
        state = states.get(row.name)
        if check_state and self._is_up_to_date(resource, row, state, tick):
            return False, state.last_factor if state is not None else None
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
            draw = self._noise_draw(resource.id, tick.noise_date, noise_cache)
            factor = demand_factor_from_draw(policy, tick.shape, draw)
            if row.damped:
                factor = damped(factor)
            long_term = tick.long_term
            if long_term != 1.0:
                # Long-term variation multiplies the short-term factor after damping, so a
                # slow change is followed in full even by an autoscaled attribute, and the
                # combined factor keeps the same floor. Skipping the multiply at 1.0 keeps
                # default runs bit-for-bit identical to before the feature existed.
                factor = max(policy.min_factor, factor * long_term)
            # A resource scaled to zero has no demand to vary: the floor of one node or task
            # applies to a running fleet and must not start a scaled-down one again.
            new_value = self._clamp(resource, row, baseline * factor) if baseline else 0
            origin_baseline = baseline
        new_value_float = float(new_value)
        last_token = None if row.kind == "storage" else tick.token
        last_bounds = (
            _clamp_bounds(resource, row)
            if row.kind == "elastic" and isinstance(resource, EKSNodeGroupResource)
            else None
        )
        last_factor = None if row.kind == "storage" else factor
        if state is None:
            states[row.name] = DemandState(
                baseline=baseline,
                origin=origin_baseline,
                last_set=new_value_float,
                last_block=block_start,
                last_token=last_token,
                last_bounds=last_bounds,
                last_factor=last_factor,
            )
        else:
            # Reuse the state object across recomputes so a ramp hour does not allocate one
            # per attribute; every field the next pass reads is overwritten here.
            state.baseline = baseline
            state.origin = origin_baseline
            state.last_set = new_value_float
            state.last_block = block_start
            state.last_token = last_token
            state.last_bounds = last_bounds
            state.last_factor = last_factor
            state.rebase = False
        if new_value_float == current:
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
