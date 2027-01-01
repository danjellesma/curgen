"""FluxDirector - Core orchestrator for CURGen simulation.

This module provides the FluxDirector class which manages the discrete event
simulation using SimPy. It coordinates resource lifecycle events, maintains
the World State, and notifies all observers of state changes.

FluxDirector's per-service create/delete/modify/transition methods live in
curgen.director.services.<svc> as mixin classes. This module holds:

- DirectorCoreMixin: shared machinery that only ever touches its own
  attributes (SimPy wiring, ID/ARN generator helpers used by more than one
  service, the billing-change/notification chokepoints). Every service mixin
  inherits this.
- FluxDirector: the final assembled class (DirectorCoreMixin + every service
  mixin + the demand-process mixin in curgen.director.demand). The
  scripted-event dispatcher, baseline initialization, and the run loop live
  directly on FluxDirector rather than on DirectorCoreMixin because they call
  into every service's create_*/delete_*/modify_* methods, which are only
  visible once all the mixins are combined.
"""

from __future__ import annotations

import functools
import inspect
import json
import logging
import random
from collections import defaultdict
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast

import simpy

from curgen import __version__
from curgen.billing_interval import BillingInterval, IntervalLedger
from curgen.commitments.exchange import ExchangeTarget, ReservationExchangeError
from curgen.commitments.models import (
    CommitmentLedger,
    CommitmentTerm,
    PaymentOption,
    RIOfferingClass,
    RIScope,
    SavingsPlanOfferingType,
)
from curgen.demand import DemandPolicy, effective_monthly_values
from curgen.director.targets import ACTION_TARGET_TYPES
from curgen.focus_files import focus_parquet_files
from curgen.input_fields import (
    collect_ignored_fields,
    log_ignored_field_warnings,
    missing_update_fields,
)
from curgen.models import (
    ATHENA_MIN_RESERVED_DPUS,
    AURORA_STANDARD,
    GLUE_MIN_CRAWLER_MINUTES,
    AuroraEngine,
    AuroraStorageType,
    DynamoDBResource,
    EBSResource,
    EBSSnapshotResource,
    EBSState,
    EBSVolumeType,
    EC2Resource,
    ECSClusterResource,
    EKSClusterResource,
    ElastiCacheResource,
    ElastiCacheState,
    ELBResource,
    LambdaResource,
    LambdaState,
    PublicIPv4AddressResource,
    RDSResource,
    RDSState,
    Resource,
    ResourceState,
    S3BucketResource,
    S3BucketState,
    SageMakerResource,
    SageMakerState,
    VPCResourceState,
)
from curgen.naming import batch_names, friendly_name
from curgen.observers.base import DemandChangeDetail, Observer
from curgen.pricing import PricingLoader
from curgen.s3_storage import YoungData
from curgen.scenario import (
    AccountConfig,
    BaselineResource,
    ScenarioConfig,
    ScriptedEvent,
    WastePattern,
)
from curgen.selector import select_resources
from curgen.stochastic import StochasticEvent, StochasticPlanner
from curgen.tagging import TaggingProjector, resolve_tagging_policy
from curgen.timestamps import format_utc
from curgen.world import ResourceExistsError, WorldState
from curgen.zones import validate_availability_zone

if TYPE_CHECKING:
    from collections.abc import Generator

    from curgen.commitments.models import Commitment
    from curgen.director.demand import DemandState

# SimPy time units: 1 unit = 1 second
SECONDS_PER_HOUR = 3600

logger = logging.getLogger(__name__)

# The service mixin imports below are intentionally not at module top (hence
# the noqa: E402s). Each one does `from curgen.director.core import
# DirectorCoreMixin` (and kms.py also imports SECONDS_PER_HOUR back from
# here), so this module must finish defining DirectorCoreMixin/SECONDS_PER_HOUR
# first, or the circular import breaks.


class DirectorCoreMixin:
    """Shared FluxDirector machinery that only touches its own attributes:
    SimPy wiring, ID/ARN generator helpers used by more than one service, and
    the billing-change/notification chokepoints.

    Every per-service mixin (curgen.director.services.*) inherits this, and
    FluxDirector inherits it too (directly, alongside those mixins).
    """

    def __init__(
        self,
        scenario: ScenarioConfig,
        output_dir: Path | None = None,
        pricing_file: Path | None = None,
        scenario_path: str | None = None,
    ) -> None:
        """Initialize the FluxDirector with a scenario configuration.

        Args:
            scenario: The scenario configuration to execute.
            output_dir: Directory for output files. Defaults to ./output.
            pricing_file: Optional path to pricing JSON file.
            scenario_path: Path to the scenario file used.
        """
        self.scenario = scenario
        self.scenario_path = scenario_path or ""

        self.world = WorldState(seed=scenario.seed)

        self.pricing_loader = PricingLoader(pricing_file=pricing_file)
        self.observers: list[Observer] = []
        self.env = simpy.Environment()
        self.current_hour = 0
        self.total_hours = scenario.simulation.duration_hours
        self.output_dir = output_dir or Path("./output")
        self.total_resources_created = 0
        self.total_events_executed = 0
        # Scripted events whose selector matched nothing (see _select_for_event).
        self.zero_match_events: list[dict[str, Any]] = []
        # Selected resources a service method declined to change (see
        # _record_refusal), e.g. a capacity update on a PAY_PER_REQUEST table.
        self.refused_actions: list[dict[str, Any]] = []
        # Declared scenario fields the action/service never reads, collected once
        # in deterministic scenario order (see curgen.input_fields).
        self.ignored_fields: list[dict[str, str]] = collect_ignored_fields(scenario)
        log_ignored_field_warnings(scenario)
        # Scripted events that silently did nothing, or something suspect, with
        # no selected resource to attach a refusal to (see _record_event_warning).
        self.event_warnings: list[dict[str, Any]] = []
        # resource_id -> anomaly index whose scripted event last touched it, or
        # None for an ordinary scripted event or non-scripted creation.
        self._resource_origin: dict[str, int | None] = {}
        self._active_event_origin: int | None = None
        self._in_scripted_event: bool = False
        # Cause attributed to state/tag changes made inside the active
        # `_change_cause` block, e.g. "scripted_event", "stochastic_event" or
        # "automatic_restart". None outside those blocks, so delayed transitions
        # inherit the cause stored on WorldState for their resource.
        self._active_change_cause: str | None = None
        # Per-anomaly event counters, keyed by the anomaly's declaration index.
        self._anomaly_event_stats: dict[int, dict[str, int]] = {}
        for event in scenario.scripted_events:
            anomaly_index = event._anomaly_index
            if anomaly_index is None:
                continue
            stats = self._anomaly_event_stats.setdefault(
                anomaly_index,
                {
                    "events_scheduled": 0,
                    "events_executed": 0,
                    "zero_match_events": 0,
                    "refused_actions": 0,
                },
            )
            stats["events_scheduled"] += 1
        #: Glue jobs and crawlers in creation order, whose runs the hour tick starts and ends.
        self._glue_scheduled_ids: list[str] = []
        #: UTC day the Spot instances were last priced for.
        self._spot_price_day: str | None = None
        #: Stochastic terminate/stop/delete draws that found no eligible resource. Normal
        #: churn on a small estate, so reported in the CLI summary but not a diagnostic.
        self.stochastic_skipped: int = 0
        #: Runtime state of each declared traffic flow (see
        #: curgen.director.services.data_transfer), built lazily on the first hour tick.
        self._traffic_states: list[Any] = []

        # Tagging realism projection (None when the scenario declares no policy). The
        # ledger snapshots projected customer tags; resource.tags stays canonical.
        self.tagging_projector: TaggingProjector | None = resolve_tagging_policy(scenario)

        # Interval ledger for tracking billing intervals
        self._interval_ledger: IntervalLedger = IntervalLedger(tag_projector=self.tagging_projector)

        # The demand curve applied to metered attributes (see curgen.demand for the pure
        # curve and curgen.director.demand for the process), and the per-(resource,
        # attribute) baseline state it captures. Resolved once here so every hour tick reads
        # the same frozen policy.
        self.demand_policy: DemandPolicy = scenario.demand.to_policy()
        # The trend is anchored to the simulation's start UTC date, so day zero is the
        # baseline. Normalize a naive scenario start the same way the observers do.
        start_date = scenario.simulation.start_date
        self._demand_run_start: datetime = (
            start_date.replace(tzinfo=UTC)
            if start_date.tzinfo is None
            else start_date.astimezone(UTC)
        )
        self._demand_state: dict[str, dict[str, DemandState]] = {}
        # Resource id -> last demand-pass billability answer for the state-only
        # types (see demand._STATE_BILLABLE_TYPES). Dropped by every state
        # notification; other types are checked every pass.
        self._demand_billable: dict[str, bool] = {}

        # Reserved Instances and Savings Plans the scenario holds, in purchase
        # order. Populated once at baseline initialization.
        self.commitment_ledger: CommitmentLedger = CommitmentLedger()

        # Active capacity reservation IDs in creation order, by the attributes an
        # instance must match (see curgen.director.services.capacity_reservations).
        self._capacity_pools: dict[tuple[str, str, str | None, str, str], list[str]] = {}

        # Volume IDs attached to each instance, in attachment order, so a termination
        # finds its volumes without scanning every resource.
        self._attached_volumes: dict[str, list[str]] = {}

        # How much of each S3 bucket's data is under its class's minimum storage duration
        # (see curgen.s3_storage).
        self._s3_young_data: dict[str, YoungData] = {}

        # EBS snapshots that still exist, by source volume, oldest first; the one-time
        # charges each snapshot still bills, as (time, retrieval GB, early-delete GB-hours);
        # and the archived snapshots restored temporarily.
        self._volume_snapshots: dict[str, list[str]] = {}
        self._snapshot_charges: dict[str, list[tuple[datetime, float, float]]] = {}
        self._temporary_restores: dict[str, EBSSnapshotResource] = {}

        # Suppress observer notifications during baseline initialization
        self._suppress_notifications: bool = False

        # Progress callback: called with (hour, total_hours) at each tick
        self.progress_callback: Callable[[int, int], None] | None = None

        # Pre-index scripted events by hour for O(1) lookup
        self._events_by_hour: dict[int, list[ScriptedEvent]] = defaultdict(list)
        for event in scenario.scripted_events:
            self._events_by_hour[event.hour].append(event)

        # Fail fast on account typos, and flag regions we cannot price
        self._validate_account_references()
        self._warn_on_unpriced_regions()

        # Set the initial simulation time
        self.world.current_time = scenario.simulation.start_date

        # Pre-compute stochastic event timeline if configured
        self._stochastic_timeline: list[StochasticEvent] = []
        if scenario.stochastic_events is not None:
            total_sim_seconds = self.total_hours * SECONDS_PER_HOUR
            planner_rng = random.Random(scenario.seed + 1)
            planner = StochasticPlanner(
                config=scenario.stochastic_events,
                total_sim_seconds=total_sim_seconds,
                rng=planner_rng,
            )
            self._stochastic_timeline = planner.generate_timeline()

    def _record_billing_change(self, resource: Resource, timestamp: datetime) -> None:
        """Record a billing change event for a resource.

        This is the single chokepoint every priced state/attribute/tag mutation
        routes through, and its only consumer is the interval ledger that CUR
        rows are rendered from. A previously separate ``_billing_change_ledger``
        list lived here and was removed: nothing read it, and because it stored
        live ``Resource`` references, later mutations retroactively rewrote what
        it claimed was history. ``IntervalLedger.record_change`` snapshots the billing key
        instead, which is what the ledger is actually for.

        Args:
            resource: The resource whose state or priced attributes changed.
            timestamp: The simulation timestamp of the change.
        """
        if self._suppress_notifications:
            return
        self._interval_ledger.record_change(resource, timestamp)

    @property
    def interval_ledger(self) -> IntervalLedger:
        """Return the interval ledger tracking billing intervals."""
        return self._interval_ledger

    @property
    def billing_intervals(self) -> list[BillingInterval]:
        """Return closed billing intervals from the interval ledger."""
        return self._interval_ledger.get_intervals()

    def close_billing_intervals(self, end_time: datetime | None = None) -> list[BillingInterval]:
        """Close all currently active intervals in the interval ledger.

        Args:
            end_time: Simulation end timestamp. If None, uses current simulation time.

        Returns:
            List of BillingInterval objects closed by this operation.
        """
        if end_time is None:
            end_time = self._get_simulation_time()
        return self._interval_ledger.close_all(end_time)

    def add_observer(self, observer: Observer) -> None:
        """Add an observer to receive state change notifications.

        Args:
            observer: The observer to add.
        """
        self.observers.append(observer)

    def remove_observer(self, observer: Observer) -> None:
        """Remove an observer from the notification list.

        Args:
            observer: The observer to remove.
        """
        if observer in self.observers:
            self.observers.remove(observer)

    @contextmanager
    def _change_cause(self, cause: str) -> Iterator[None]:
        """Attribute the state/tag changes in this block to ``cause``.

        The cause is recorded on ``WorldState`` per resource by
        :meth:`_notify_state_change` and :meth:`_notify_tag_change`, so a
        transition that completes later in a SimPy process inherits it.

        Must never be held across a SimPy ``yield``: an active cause applies
        only to synchronous mutations made inside the block.

        Args:
            cause: The cause to attribute, e.g. ``"scripted_event"``,
                ``"stochastic_event"`` or ``"automatic_restart"``.

        Yields:
            None. The cause applies for the duration of the ``with`` block.
        """
        previous = self._active_change_cause
        self._active_change_cause = cause
        try:
            yield
        finally:
            self._active_change_cause = previous

    def _notify_state_change(
        self,
        resource: Resource,
        old_state: ResourceState,
        new_state: ResourceState,
        timestamp: datetime,
    ) -> None:
        """Notify all observers of a resource state change.

        When a change cause is active (see :meth:`_change_cause`) it is stored
        on ``WorldState`` for ``resource.id`` before observers run, so delayed
        transitions and ground truth read the same cause.

        Args:
            resource: The resource that changed state.
            old_state: The previous state.
            new_state: The new state.
            timestamp: When the change occurred.
        """
        self._demand_billable.pop(resource.id, None)
        if self._in_scripted_event:
            self._resource_origin[resource.id] = self._active_event_origin
        if self._active_change_cause is not None:
            self.world.set_change_cause(resource.id, self._active_change_cause)
        capacity_changes: list[Resource] = []
        if self._capacity_pools and isinstance(resource, EC2Resource):
            capacity_changes = self._settle_instance_capacity(resource)
        self._record_billing_change(resource, timestamp)
        if self._suppress_notifications:
            return
        for observer in self.observers:
            observer.on_state_change(resource, old_state, new_state, timestamp)
        if capacity_changes:
            self._notify_capacity_changes(capacity_changes, resource, timestamp)

    def _settle_instance_capacity(self, instance: EC2Resource) -> list[Resource]:  # noqa: ARG002
        """Match an instance to a capacity reservation; the service mixin overrides this."""
        return []

    def _detach_volumes_from(self, instance_id: str) -> None:  # noqa: B027
        """Detach a terminated instance's volumes; the EBS mixin overrides this."""

    def _grow_s3_data(self, bucket: S3BucketResource, timestamp: datetime) -> None:  # noqa: B027
        """Note data that demand added to a bucket; the S3 mixin overrides this."""

    def _mark_source_volume_deleted(self, volume_id: str) -> None:  # noqa: B027
        """Record a volume's deletion on its snapshots; the snapshot mixin overrides this."""

    def _notify_capacity_changes(  # noqa: B027
        self, changed: Sequence[Resource], trigger: Resource, timestamp: datetime
    ) -> None:
        """Announce capacity reservation matches; the service mixin overrides this."""

    def _notify_hour_boundary(self, hour: int, timestamp: datetime) -> None:
        """Notify all observers of an hour boundary, in registration order.

        Args:
            hour: The hour of simulation (0-indexed from start).
            timestamp: The simulation time at this boundary.
        """
        for observer in self.observers:
            observer.on_hour_boundary(hour, timestamp)

    def _notify_tag_change(
        self,
        resource: Resource,
        old_tags: dict[str, str],
        new_tags: dict[str, str],
        timestamp: datetime,
    ) -> None:
        """Notify all observers of a resource tag change.

        Also records the change against the interval ledger: a tag mutation
        that changes a resource's customer-facing tags closes the active
        billing interval and opens a new one at ``timestamp``, so CUR/FOCUS
        rows before and after the mutation carry the tags in force at the
        time. Internal (underscore-prefixed) tags are filtered by
        the ledger itself and never trigger a split.

        When a change cause is active (see :meth:`_change_cause`) it is stored
        on ``WorldState`` for ``resource.id`` before observers run.

        Args:
            resource: The resource whose tags changed.
            old_tags: The previous tags.
            new_tags: The new tags.
            timestamp: When the change occurred.
        """
        if self._suppress_notifications:
            return
        if self._in_scripted_event:
            self._resource_origin[resource.id] = self._active_event_origin
        if self._active_change_cause is not None:
            self.world.set_change_cause(resource.id, self._active_change_cause)
        self._interval_ledger.record_change(resource, timestamp)
        for observer in self.observers:
            observer.on_tag_change(resource, old_tags, new_tags, timestamp)

    def _notify_spot_price_change(self, resource: Resource, timestamp: datetime) -> None:
        """Record a daily Spot re-pricing and notify all observers.

        Mirrors :meth:`_notify_demand_change`: the interval ledger splits at the
        UTC day boundary so CUR/FOCUS render the old rate up to it and the new
        rate from it, and ground truth records a ``state_change`` with cause
        ``spot_price`` so its event stream still integrates to the checkpoints.

        Args:
            resource: The Spot EC2 instance whose rate multiplier changed.
            timestamp: The UTC day boundary timestamp.
        """
        if self._suppress_notifications:
            return
        self._interval_ledger.record_demand_change(resource, timestamp)
        for observer in self.observers:
            observer.on_spot_price_change(resource, timestamp)

    def _notify_demand_change(
        self,
        resource: Resource,
        timestamp: datetime,
        detail: DemandChangeDetail | None = None,
    ) -> None:
        """Record a demand-driven re-pricing and notify all observers.

        The demand process (see :mod:`curgen.director.demand`) changes a resource's metered
        attributes without changing its state, so it needs exactly what
        :meth:`_notify_tag_change` does for tags: a line in the interval ledger at
        ``timestamp``, so CUR 2.0 and FOCUS render the old quantity up to this hour and the new
        one from it, and an observer notification, so ground truth's answer key records the
        cost delta at the same timestamp its checkpoints close. A re-pricing that split the
        ledger but never reached ground truth would leave the per-event deltas unable to
        integrate to the hourly totals.

        Args:
            resource: The resource whose metered attributes were repriced.
            timestamp: When the demand block boundary fell.
            detail: The multiplier and per-attribute baseline/value pairs behind the
                re-pricing, or ``None`` when a caller lacks them.
        """
        if self._suppress_notifications:
            return
        self._interval_ledger.record_demand_change(resource, timestamp)
        if isinstance(resource, S3BucketResource):
            self._grow_s3_data(resource, timestamp)
        for observer in self.observers:
            if _accepts_demand_detail(type(observer)):
                observer.on_demand_change(resource, timestamp, detail)
            else:
                # An observer written against the original two-argument hook keeps working.
                observer.on_demand_change(resource, timestamp)

    def _demand_rebase(self, resource: Resource, *attribute_names: str) -> None:
        """Mark demand-owned attributes explicitly written by a scripted update for re-basing.

        Demand normally infers that a scripted ``update_*`` moved an attribute by comparing its
        current value with ``DemandState.last_set``. That misses an update which writes exactly
        the value demand last wrote, so update handlers call this immediately after writing the
        attributes the caller supplied. Only existing state is flagged -- no state is created
        for a resource or attribute the demand process has not priced yet -- and the flag is
        consumed by the next demand pass (which re-captures the written value as the baseline).

        Args:
            resource: The resource whose metered attributes were written.
            attribute_names: The demand-owned attributes the update explicitly supplied.
        """
        if not attribute_names:
            return
        states = self._demand_state.get(resource.id)
        if states is not None:
            for name in attribute_names:
                state = states.get(name)
                if state is not None:
                    state.rebase = True
        if self._suppress_notifications:
            return
        for observer in self.observers:
            hook = getattr(observer, "on_demand_rebase", None)
            if hook is not None:
                hook(resource, attribute_names)

    def _notify_commitment_event(
        self, event_type: str, commitment: Commitment, timestamp: datetime
    ) -> None:
        """Notify all observers of a commitment lifecycle event.

        Args:
            event_type: ``"commitment_purchase"``, ``"commitment_exchange"`` or
                ``"commitment_expiration"``.
            commitment: The commitment that changed.
            timestamp: When the change occurred.
        """
        if self._suppress_notifications:
            return
        for observer in self.observers:
            observer.on_commitment_event(event_type, commitment, timestamp)

    def _get_simulation_time(self) -> datetime:
        """Get the current simulation datetime based on SimPy environment time.

        Returns:
            The current simulation datetime.
        """
        elapsed_seconds = self.env.now
        return self.scenario.simulation.start_date + timedelta(seconds=elapsed_seconds)

    def _resolve_placement(self, account_id: str | None = None) -> tuple[AccountConfig, str]:
        """Resolve which account and region a new resource is created in.

        Args:
            account_id: Explicit account ID from a scenario event or baseline
                entry. When None, resources land in the first declared account,
                which keeps single-account scenarios byte-identical.

        Returns:
            A tuple of (account, region).

        Raises:
            ValueError: If account_id does not match any declared account.
                Account IDs are validated up front by
                :meth:`_validate_account_references`, so this is a guard
                against internal callers rather than a scenario-author error.

        Note:
            Region is always the account's first region. Multi-region placement
            within a single account is deliberately not implemented yet. Pricing
            covers the 36 standard regions (see docs/reference/pricing.md), but a
            region outside that set would fall back to a default hourly rate --
            multiple single-region accounts is the workaround (see
            scenarios/teaching/multi_region.yaml). See
            _warn_on_unpriced_regions.
        """
        accounts = self.scenario.simulation.accounts

        if account_id is None:
            account = accounts[0]
        else:
            match = next((a for a in accounts if a.id == account_id), None)
            if match is None:
                declared = ", ".join(a.id for a in accounts)
                raise ValueError(
                    f"Account {account_id!r} is not declared in this scenario. "
                    f"Declared accounts: {declared}"
                )
            account = match

        return account, account.regions[0]

    def _validate_account_references(self) -> None:
        """Check that every account referenced by the scenario is declared.

        Runs at construction so a mistyped account ID fails immediately with a
        clear message, rather than part-way through a simulation.

        Raises:
            ValueError: If any scripted event or baseline entry names an
                account that the scenario does not declare.
        """
        declared = {a.id for a in self.scenario.simulation.accounts}
        problems: list[str] = []

        for event in self.scenario.scripted_events:
            account_id = getattr(event, "account_id", None)
            if account_id is not None and account_id not in declared:
                problems.append(
                    f"scripted event at hour {event.hour} (action={event.action}) "
                    f"references account {account_id!r}"
                )

        if self.scenario.baseline:
            entries = [
                *self.scenario.baseline.resources,
                *self.scenario.baseline.waste,
            ]
            for entry in entries:
                account_id = getattr(entry, "account_id", None)
                if account_id is not None and account_id not in declared:
                    label = getattr(entry, "service", None) or getattr(entry, "type", "entry")
                    problems.append(f"baseline {label} references account {account_id!r}")

        if problems:
            available = ", ".join(sorted(declared))
            raise ValueError(
                "Scenario references undeclared accounts:\n  "
                + "\n  ".join(problems)
                + f"\nDeclared accounts: {available}"
            )

    def _warn_on_unpriced_regions(self) -> None:
        """Warn when a declared region has no pricing data.

        Pricing covers the 36 standard regions, so this fires only for a region
        outside that set. Resources are always placed in an account's first
        region, so the declaration is not mispriced today -- but it is
        misleading, and it becomes a real mispricing the moment multi-region
        placement lands.
        """
        for account in self.scenario.simulation.accounts:
            for region in account.regions:
                if not self.pricing_loader.has_region(region):
                    logger.warning(
                        "Account %s declares region %s, which has no pricing data. "
                        "Resources are placed in %s (the first region), so costs are "
                        "unaffected -- but %s cannot be priced until regional pricing "
                        "data is added.",
                        account.id,
                        region,
                        account.regions[0],
                        region,
                    )

    def modify_tags(self, resource_id: str, tags: dict[str, str]) -> bool:
        """Modify tags on a resource.

        Updates the tags on the specified resource and notifies observers
        of the tag change.

        Args:
            resource_id: The ID of the resource to modify.
            tags: The tags to apply (merged with existing tags).

        Returns:
            True if tags were modified, False if the resource was not found.
        """
        resource = self.world.get_resource(resource_id)
        if resource is None:
            logger.warning("modify_tags: resource %s not found", resource_id)
            return False

        current_time = self._get_simulation_time()
        old_tags = dict(resource.tags)
        new_tags = {**old_tags, **tags}

        # Update the resource tags
        resource.tags = new_tags

        # Notify observers of tag change
        self._notify_tag_change(resource, old_tags, new_tags, current_time)

        return True

    def _generate_manifest(self) -> None:
        """Generate manifest.json file with simulation metadata.

        Creates a manifest file in the output directory containing details
        about the simulation run including scenario path, seed, version,
        timing information, expected cost changes from scripted events, and the
        output configuration that was actually in effect.
        """
        start_time = self.scenario.simulation.start_date
        end_time = start_time + timedelta(hours=self.total_hours)

        # Build expected cost changes from scripted events
        # No per-event expected_delta here, deliberately. It was previously a pinned
        # `null` placeholder, and the obvious implementation -- difference the
        # ground truth observer's running total across each event's dispatch --
        # is wrong in exactly the cases people would read it for. Instance
        # launches bill nothing synchronously: `launch_instances` returns after
        # queueing instances in PENDING, and the cost appears later when a
        # transition callback brings them to RUNNING. So the honest
        # implementation reports 0.0 for the event that spends the most money,
        # which reads as "instances are free". Attributing per simulated hour
        # instead does not work either: 11 of the 21 shipped scenarios schedule
        # several events in one hour, one of them 17 events at hour 0.
        #
        # The authoritative stream is ground_truth/*.jsonl, which carries every
        # delta with a timestamp and a resource ID, and whose sums are now
        # asserted to reconcile with the hourly checkpoints by
        # tests/test_ground_truth_reconciliation.py. A second, less precise copy
        # in the manifest could only drift from it.
        expected_cost_changes: list[dict[str, Any]] = [
            {
                "hour": event.hour,
                "action": event.action,
                "expected_delta_source": "ground_truth/*.jsonl",
            }
            for event in self.scenario.scripted_events
        ]

        output_config = self.scenario.output
        output_block: dict[str, Any] = {
            "ground_truth_enabled": output_config.ground_truth_enabled,
            "cur": {
                "aggregation_enabled": output_config.cur.aggregation_enabled,
                "hourly_window_days": output_config.cur.hourly_window_days,
                "compression": output_config.cur.compression,
            },
            "focus_enabled": output_config.focus_enabled,
            # The config keeps ["1.5"] even under --no-focus; report the versions
            # actually written, which is none when FOCUS output is off.
            "focus_versions": (
                list(output_config.focus_versions) if output_config.focus_enabled else []
            ),
            # Effective granularity of the FOCUS rows written, and null when no
            # FOCUS output is written (the config still carries its default).
            "focus_granularity": (
                output_config.focus_granularity if output_config.focus_enabled else None
            ),
            # Opt-in split cost allocation rows in CUR 2.0 output. False when the
            # run emitted none, which is the default.
            "split_cost_allocation": output_config.split_cost_allocation,
            "focus_files": [],
        }
        if output_config.cur.granularity == "daily":
            # Omitted at the default so existing manifests stay byte-identical.
            output_block["cur"]["granularity"] = "daily"
        if output_config.focus_enabled:
            # Omitted when FOCUS is off, so manifests without FOCUS are unchanged.
            output_block["focus"] = {"compression": output_config.focus.compression}
            # Every observer has finalized by now, so these files are on disk. A
            # direct-API run that enables FOCUS in the scenario without attaching
            # FocusObserver honestly reports no files here.
            output_block["focus_files"] = [
                path.relative_to(self.output_dir).as_posix()
                for path in focus_parquet_files(self.output_dir)
            ]
        if output_config.cur.restated_bill.enabled:
            restated_bill = output_config.cur.restated_bill
            output_block["cur"]["restated_bill"] = {
                "enabled": True,
                "snapshot_interval_hours": restated_bill.snapshot_interval_hours,
                "late_arrival_lag_hours": restated_bill.late_arrival_lag_hours,
                "service_lag_hours": dict(sorted(restated_bill.service_lag_hours.items())),
                "post_close_days": restated_bill.post_close_days,
            }

        demand_block: dict[str, Any] = {
            "enabled": self.demand_policy.enabled,
            "cadence": {
                "profile": self.demand_policy.cadence.profile,
                "timezone": self.demand_policy.cadence.timezone,
                "hours": self.demand_policy.cadence.hours,
                "ramp_hours": self.demand_policy.cadence.ramp_hours,
            },
        }
        # Only report the long-term knobs when a scenario moved one, so the manifest of a
        # run at their defaults is unchanged. `monthly` is the effective twelve values.
        seasonality = self.demand_policy.seasonality
        if (
            self.demand_policy.trend_pct_per_month != 0.0
            or self.demand_policy.month_end_factor != 1.0
            or seasonality.profile != "none"
            or seasonality.amplitude != 1.0
            or seasonality.monthly is not None
        ):
            demand_block["trend_pct_per_month"] = self.demand_policy.trend_pct_per_month
            demand_block["month_end_factor"] = self.demand_policy.month_end_factor
            demand_block["seasonality"] = {
                "profile": seasonality.profile,
                "amplitude": seasonality.amplitude,
                "monthly": list(effective_monthly_values(seasonality)),
            }

        manifest: dict[str, Any] = {
            "scenario_path": self.scenario_path,
            "seed": self.scenario.seed,
            "version": __version__,
            "start_time": format_utc(start_time),
            "end_time": format_utc(end_time),
            "duration_hours": self.total_hours,
            "total_resources_created": self.total_resources_created,
            "total_events_executed": self.total_events_executed,
            # The effective output configuration after CLI overrides. `curgen run`
            # mutates the loaded scenario before constructing the director, so these
            # are the values this run actually used, not the scenario file's raw ones.
            "output": output_block,
            # The effective demand settings after CLI overrides, including the cadence shape
            # and time zone the curve actually used.
            "demand": demand_block,
            "expected_cost_changes": expected_cost_changes,
            # Everything that silently changed or dropped behaviour in this run.
            # Empty lists mean the scenario ran exactly as written.
            "diagnostics": {
                "zero_match_events": self.zero_match_events,
                "refused_actions": self.refused_actions,
                "ignored_fields": self.ignored_fields,
                "event_warnings": self.event_warnings,
                "pricing_fallbacks": [list(entry) for entry in self.pricing_loader.fallbacks],
            },
        }

        # Ensure output directory exists
        self.output_dir.mkdir(parents=True, exist_ok=True)

        # Write manifest file
        manifest_path = self.output_dir / "manifest.json"
        with manifest_path.open("w", encoding="utf-8") as f:
            json.dump(manifest, f, indent=2)

    def get_progress(self) -> tuple[int, int]:
        """Get the current simulation progress.

        Returns:
            A tuple of (current_hour, total_hours).
        """
        return (self.current_hour, self.total_hours)


from curgen.director.demand import DemandDirectorMixin  # noqa: E402
from curgen.director.services.api_gateway import APIGatewayDirectorMixin  # noqa: E402
from curgen.director.services.athena import AthenaDirectorMixin  # noqa: E402
from curgen.director.services.aurora import AuroraDirectorMixin  # noqa: E402
from curgen.director.services.bedrock import BedrockDirectorMixin  # noqa: E402
from curgen.director.services.capacity_reservations import (  # noqa: E402
    CapacityReservationDirectorMixin,
)
from curgen.director.services.cloudfront import CloudFrontDirectorMixin  # noqa: E402
from curgen.director.services.cloudwatch import CloudWatchDirectorMixin  # noqa: E402
from curgen.director.services.cloudwatch_logs import CloudWatchLogsDirectorMixin  # noqa: E402
from curgen.director.services.commitments import CommitmentDirectorMixin  # noqa: E402
from curgen.director.services.data_transfer import TrafficDirectorMixin  # noqa: E402
from curgen.director.services.dynamodb import DynamoDBDirectorMixin  # noqa: E402
from curgen.director.services.ebs import EBSDirectorMixin  # noqa: E402
from curgen.director.services.ebs_snapshots import EBSSnapshotDirectorMixin  # noqa: E402
from curgen.director.services.ec2 import EC2DirectorMixin  # noqa: E402
from curgen.director.services.ecs import ECSDirectorMixin  # noqa: E402
from curgen.director.services.eks import EKSDirectorMixin  # noqa: E402
from curgen.director.services.elasticache import ElastiCacheDirectorMixin  # noqa: E402
from curgen.director.services.elb import ELBDirectorMixin  # noqa: E402
from curgen.director.services.glue import GlueDirectorMixin  # noqa: E402
from curgen.director.services.kms import KMSDirectorMixin  # noqa: E402
from curgen.director.services.lambda_function import LambdaDirectorMixin  # noqa: E402
from curgen.director.services.nat_gateway import NATGatewayDirectorMixin  # noqa: E402
from curgen.director.services.opensearch import OpenSearchDirectorMixin  # noqa: E402
from curgen.director.services.rds import RDSDirectorMixin  # noqa: E402
from curgen.director.services.redshift import RedshiftDirectorMixin  # noqa: E402
from curgen.director.services.s3 import S3DirectorMixin  # noqa: E402
from curgen.director.services.sagemaker import SageMakerDirectorMixin  # noqa: E402
from curgen.director.services.secrets_manager import SecretsManagerDirectorMixin  # noqa: E402
from curgen.director.services.sns import SNSDirectorMixin  # noqa: E402
from curgen.director.services.sqs import SQSDirectorMixin  # noqa: E402
from curgen.director.services.vpc import VPCDirectorMixin  # noqa: E402


class FluxDirector(
    EC2DirectorMixin,
    CapacityReservationDirectorMixin,
    ELBDirectorMixin,
    LambdaDirectorMixin,
    EBSDirectorMixin,
    EBSSnapshotDirectorMixin,
    DynamoDBDirectorMixin,
    EKSDirectorMixin,
    ECSDirectorMixin,
    ElastiCacheDirectorMixin,
    RedshiftDirectorMixin,
    OpenSearchDirectorMixin,
    S3DirectorMixin,
    SQSDirectorMixin,
    SNSDirectorMixin,
    NATGatewayDirectorMixin,
    VPCDirectorMixin,
    RDSDirectorMixin,
    AuroraDirectorMixin,
    CloudWatchLogsDirectorMixin,
    CloudWatchDirectorMixin,
    APIGatewayDirectorMixin,
    BedrockDirectorMixin,
    SageMakerDirectorMixin,
    AthenaDirectorMixin,
    GlueDirectorMixin,
    CloudFrontDirectorMixin,
    SecretsManagerDirectorMixin,
    KMSDirectorMixin,
    CommitmentDirectorMixin,
    TrafficDirectorMixin,
    DemandDirectorMixin,
    DirectorCoreMixin,
):
    """Orchestrates the CURGen discrete-event simulation.

    Combines DirectorCoreMixin (shared machinery) with one mixin per AWS
    service (see curgen.director.services), the demand process (see
    curgen.director.demand), plus the scripted-event
    dispatcher/baseline-init/run-loop methods below (which need every
    service's methods visible on self). This is the single public class
    other modules import: `from curgen.director import FluxDirector`.
    """

    # =========================================================================
    # Scripted-event dispatch, baseline initialization, and the run loop.
    #
    # These call into service-specific create_*/delete_*/modify_* methods
    # (self.launch_instance, self.create_volume, self.create_table, ...) that
    # only exist once every service mixin is combined with DirectorCoreMixin,
    # so they live here on FluxDirector itself rather than on DirectorCoreMixin.
    # =========================================================================

    def _get_events_for_hour(self, hour: int) -> list[ScriptedEvent]:
        """Get all scripted events scheduled for a specific hour.

        Uses pre-indexed dict for O(1) lookup instead of linear scan.

        Args:
            hour: The simulation hour (0-indexed).

        Returns:
            List of ScriptedEvent objects scheduled for that hour.
        """
        return self._events_by_hour.get(hour, [])

    def _resolve_terminate_count(self, event: ScriptedEvent) -> int:
        """Resolve the number of resources to terminate or delete.

        When a terminate-family event supplies a selector and no explicit count,
        terminate all matching resources. When it supplies neither selector nor
        count, preserve single-resource behaviour (count=1).
        """
        if event.count is not None:
            return event.count
        if event.selector:
            return len(self.world.resources)
        return 1

    def _select_for_event(
        self, event: ScriptedEvent, count: int, *, min_age_days: int | None = None
    ) -> list[Resource]:
        """Select a scripted event's targets, recording events that match nothing.

        An empty selection makes the event a silent no-op while ground truth may
        still expect its effect, so it is logged and kept for the manifest (and
        ``--strict``) rather than ignored.

        Candidates are narrowed to the action's resource type first (see
        :mod:`curgen.director.targets`), so ``count`` picks among resources the
        action can operate on. A selector that matches only other types is
        therefore a zero-match event, not a list of refusals. ``min_age_days`` drops
        younger resources before ``count`` applies, too.
        """
        resource_type = ACTION_TARGET_TYPES[event.action]
        if min_age_days:
            matching = select_resources(
                self.world, event.selector, len(self.world.resources), resource_type
            )
            selected = self._filter_by_lifetime(matching, min_age_days * 24)[:count]
        else:
            selected = select_resources(self.world, event.selector, count, resource_type)
        for resource in selected:
            # Taking a snapshot changes nothing about the volume it selects.
            if event.action != "create_snapshots":
                self._resource_origin[resource.id] = event._anomaly_index
        anomaly_stats = self._anomaly_stats_for(event)
        if not selected:
            self.zero_match_events.append(
                {"hour": event.hour, "action": event.action, "selector": event.selector}
            )
            if anomaly_stats is not None:
                anomaly_stats["zero_match_events"] += 1
            logger.warning(
                "Scripted event matched no resources: hour=%d action=%s selector=%r",
                event.hour,
                event.action,
                event.selector,
            )
        return selected

    def _release_origin(self, resource_id: str) -> None:
        """Stop attributing a resource to an anomaly once random churn picks it."""
        if resource_id in self._resource_origin:
            self._resource_origin[resource_id] = None

    def _anomaly_stats_for(self, event: ScriptedEvent) -> dict[str, int] | None:
        """Return the mutable event counters for an anomaly event, if any."""
        anomaly_index = event._anomaly_index
        if anomaly_index is None:
            return None
        return self._anomaly_event_stats.get(anomaly_index)

    def _record_refusal(self, event: ScriptedEvent, resource: Resource, applied: bool) -> None:
        """Record a selected resource that the action declined to change.

        Every service method the dispatcher calls returns ``False`` when it
        refuses a resource (wrong state, wrong billing mode, wrong type). The
        selector matched, so this is not a zero-match event, but the event
        still did not do what the scenario says it does, where
        an anomaly's capacity update was refused for a ``PAY_PER_REQUEST`` table
        and the run reported nothing.
        """
        if applied:
            return
        self.refused_actions.append(
            {
                "hour": event.hour,
                "action": event.action,
                "selector": event.selector,
                "resource_id": resource.aws_id,
                "resource_type": resource.resource_type,
                "state": resource.state.value,
            }
        )
        anomaly_stats = self._anomaly_stats_for(event)
        if anomaly_stats is not None:
            anomaly_stats["refused_actions"] += 1

    def _record_event_warning(self, event: ScriptedEvent, reason: str) -> None:
        """Record a scripted event that silently did nothing or did something suspect.

        Complements zero-match events and refusals: these paths return or skip
        before any resource is selected, so the run would otherwise report
        nothing.
        """
        self.event_warnings.append({"hour": event.hour, "action": event.action, "reason": reason})
        logger.warning(
            "Scripted event at hour %d (action=%s): %s", event.hour, event.action, reason
        )

    def _run_scripted_event(self, event: ScriptedEvent) -> None:
        """Execute a single scripted event and attribute resources it touches.

        Handles all supported event actions: launch_instances, terminate_instances,
        stop_instances, start_instances, and modify_tags.

        An event that names an ``availability_zone`` places every resource it creates
        in that zone (see :meth:`curgen.world.WorldState.pinned_availability_zone`);
        the zone must belong to the region the event resolves to. Actions that create
        nothing are unaffected.

        While the event runs, resource creations and modifications are tagged with
        the event's anomaly index (or ``None`` for an ordinary scripted event) so
        observers can attribute cost changes to the anomaly that caused them. Any
        resource added to the world during the event inherits that origin too, for
        transitions that complete after the event returns.

        State and tag changes made during execution run under the
        ``"scripted_event"`` change cause, recorded per resource on
        ``WorldState`` so delayed transitions inherit it.

        Args:
            event: The scripted event to execute.

        Raises:
            ValueError: If ``event.availability_zone`` is not a zone of the event's
                region.
        """
        if not self._anomaly_event_stats:
            with self._change_cause("scripted_event"):
                self._execute_scripted_event(event)
            return
        previous_origin = self._active_event_origin
        previous_in_event = self._in_scripted_event
        event_origin = event._anomaly_index
        self._active_event_origin = event_origin
        self._in_scripted_event = True
        resources_before = set(self.world.resources)
        try:
            with self._change_cause("scripted_event"):
                self._execute_scripted_event(event)
        finally:
            for resource_id in self.world.resources:
                if resource_id not in resources_before:
                    self._resource_origin[resource_id] = event_origin
            self._active_event_origin = previous_origin
            self._in_scripted_event = previous_in_event

    def _execute_scripted_event(self, event: ScriptedEvent) -> None:
        """Dispatch a scripted event to its service action."""
        # Resolve target account for this event (defaults to the first account)
        account, region = self._resolve_placement(event.account_id)

        zone = event.availability_zone
        if zone is not None:
            # purchase_reserved_instance honours its own `region:` field, so a zonal
            # RI there is checked against that region rather than the account's. An
            # exchange checks the zone against the region of what it gives up.
            zone_region = region
            if event.action == "purchase_reserved_instance" and event.region:
                zone_region = event.region
            try:
                if event.action != "exchange_reservation":
                    validate_availability_zone(zone, zone_region)
            except ValueError as exc:
                raise ValueError(
                    f"scripted event at hour {event.hour} (action={event.action}): {exc}"
                ) from exc

        missing = missing_update_fields(event)
        if missing:
            self._record_event_warning(
                event, f"sets none of {', '.join(missing)}; nothing was changed"
            )

        with self.world.pinned_availability_zone(zone):
            account_id = account.id

            if event.action == "launch_instances":
                count = event.count or 1
                instance_type = event.instance_type or "t3.micro"
                tags = event.tags or {}

                for _ in range(count):
                    self.launch_instance(
                        instance_type=instance_type,
                        account_id=account_id,
                        region=region,
                        tags=tags,
                        operating_system=event.operating_system or "Linux",
                        tenancy=event.tenancy or "Shared",
                        purchase_option=event.purchase_option,
                    )

            elif event.action == "terminate_instances":
                count = self._resolve_terminate_count(event)
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.terminate_instance(resource.id)
                    self._record_refusal(event, resource, applied)

            elif event.action == "interrupt_spot_instances":
                count = self._resolve_terminate_count(event)
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.interrupt_spot_instance(resource.id)
                    self._record_refusal(event, resource, applied)

            elif event.action == "stop_instances":
                count = event.count or 1
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.stop_instance(resource.id)
                    self._record_refusal(event, resource, applied)

            elif event.action == "start_instances":
                count = event.count or 1
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.start_instance(resource.id)
                    self._record_refusal(event, resource, applied)

            elif event.action == "modify_tags":
                count = event.count or 1
                tags = event.tags or {}
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.modify_tags(resource.id, tags)
                    self._record_refusal(event, resource, applied)

            elif event.action == "modify_instance_type":
                count = event.count or 1
                new_instance_type = event.new_instance_type
                if new_instance_type is None:
                    self._record_event_warning(
                        event,
                        "modify_instance_type has no new_instance_type; nothing was changed",
                    )
                    return
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.modify_instance_type(resource.id, new_instance_type)
                    self._record_refusal(event, resource, applied)

            # EC2 On-Demand Capacity Reservation actions
            elif event.action == "create_capacity_reservations":
                for _ in range(event.count or 1):
                    self.create_capacity_reservation(
                        # Validated at load: the type is required and tenancy is Shared.
                        instance_type=event.instance_type or "",
                        account_id=account_id,
                        region=region,
                        instance_count=event.instance_count or 1,
                        operating_system=event.operating_system or "Linux",
                        tenancy=event.tenancy or "Shared",
                        tags=event.tags or {},
                    )

            elif event.action == "modify_capacity_reservations":
                selected = self._select_for_event(event, event.count or 1)
                for resource in selected:
                    applied = self.modify_capacity_reservation(
                        resource.id, instance_count=event.instance_count
                    )
                    self._record_refusal(event, resource, applied)

            elif event.action == "cancel_capacity_reservations":
                selected = self._select_for_event(event, self._resolve_terminate_count(event))
                for resource in selected:
                    applied = self.cancel_capacity_reservation(resource.id)
                    self._record_refusal(event, resource, applied)

            elif event.action == "create_load_balancers":
                count = event.count or 1
                lb_type = getattr(event, "lb_type", None) or "application"
                scheme = getattr(event, "scheme", None) or "internet-facing"
                lcu_hours = event.lcu_hours if event.lcu_hours is not None else 0.0
                tags = event.tags or {}

                for _ in range(count):
                    self.create_load_balancer(
                        lb_type=lb_type,
                        scheme=scheme,
                        account_id=account_id,
                        region=region,
                        tags=tags,
                        lcu_hours=lcu_hours,
                    )

            elif event.action == "delete_load_balancers":
                count = self._resolve_terminate_count(event)
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.delete_load_balancer(resource.id)
                    self._record_refusal(event, resource, applied)

            elif event.action == "update_load_balancers":
                count = event.count or 1
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.update_load_balancer(resource.id, lcu_hours=event.lcu_hours)
                    self._record_refusal(event, resource, applied)

            elif event.action == "create_volumes":
                count = event.count or 1
                volume_type: EBSVolumeType = getattr(event, "volume_type", None) or "gp3"
                size_gb = getattr(event, "size_gb", None)
                if size_gb is None:
                    size_gb = 100
                iops = getattr(event, "iops", None)
                throughput = getattr(event, "throughput", None)
                tags = event.tags or {}

                for _ in range(count):
                    self.create_volume(
                        volume_type=volume_type,
                        size_gb=size_gb,
                        account_id=account_id,
                        region=region,
                        tags=tags,
                        iops=iops,
                        throughput=throughput,
                    )

            elif event.action == "delete_volumes":
                count = self._resolve_terminate_count(event)
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.delete_volume(resource.id)
                    self._record_refusal(event, resource, applied)

            elif event.action == "attach_volumes":
                count = event.count or 1
                # Select available volumes
                selected_volumes = self._select_for_event(event, count)
                # Get running instances to attach to
                running_instances = [
                    r
                    for r in self.world.get_resources_by_state(ResourceState.RUNNING)
                    if isinstance(r, EC2Resource)
                ]
                # Attach volumes to instances (round-robin). With no running
                # instance there is nothing to attach to, which is a refusal too.
                for i, volume in enumerate(selected_volumes):
                    applied = False
                    if running_instances:
                        instance = running_instances[i % len(running_instances)]
                        applied = self.attach_volume(volume.id, instance.id)
                    self._record_refusal(event, volume, applied)

            elif event.action == "detach_volumes":
                count = event.count or 1
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.detach_volume(resource.id)
                    self._record_refusal(event, resource, applied)

            elif event.action == "modify_volumes":
                count = event.count or 1
                new_size_gb = getattr(event, "new_size_gb", None)
                if new_size_gb is None:
                    new_size_gb = getattr(event, "size_gb", None)
                new_iops = getattr(event, "iops", None)
                new_throughput = getattr(event, "throughput", None)
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.modify_volume(
                        resource.id,
                        new_size_gb=new_size_gb,
                        new_iops=new_iops,
                        new_throughput=new_throughput,
                    )
                    self._record_refusal(event, resource, applied)

            # EBS snapshot actions
            elif event.action == "create_snapshots":
                for resource in self._select_for_event(event, event.count or 1):
                    snapshot_id = self.create_snapshot(
                        resource.id,
                        stored_size_gb=event.stored_size_gb,
                        changed_percent=event.changed_percent,
                        full_size_gb=event.full_size_gb,
                        tags=event.tags or {},
                    )
                    self._record_refusal(event, resource, snapshot_id is not None)

            elif event.action == "archive_snapshots":
                selected = self._select_for_event(
                    event, event.count or 1, min_age_days=event.min_age_days
                )
                for resource in selected:
                    self._record_refusal(event, resource, self.archive_snapshot(resource.id))

            elif event.action == "restore_snapshots":
                selected = self._select_for_event(
                    event, event.count or 1, min_age_days=event.min_age_days
                )
                for resource in selected:
                    applied = self.restore_snapshot(resource.id, restore_days=event.restore_days)
                    self._record_refusal(event, resource, applied)

            elif event.action == "delete_snapshots":
                count = self._resolve_terminate_count(event)
                selected = self._select_for_event(event, count, min_age_days=event.min_age_days)
                for resource in selected:
                    self._record_refusal(event, resource, self.delete_snapshot(resource.id))

            elif event.action == "create_functions":
                count = event.count or 1
                runtime = getattr(event, "runtime", None) or "python3.12"
                memory_mb = getattr(event, "memory_mb", None)
                if memory_mb is None:
                    memory_mb = 128
                timeout_seconds = getattr(event, "timeout_seconds", None)
                if timeout_seconds is None:
                    timeout_seconds = 3
                handler = getattr(event, "handler", None) or "index.handler"
                invocations_per_hour = getattr(event, "invocations_per_hour", None)
                if invocations_per_hour is None:
                    invocations_per_hour = getattr(event, "invocation_count", None)
                if invocations_per_hour is None:
                    invocations_per_hour = 1000
                avg_duration_ms = getattr(event, "avg_duration_ms", None)
                if avg_duration_ms is None:
                    avg_duration_ms = 100
                tags = event.tags or {}

                for _ in range(count):
                    self.create_function(
                        function_name=self._generate_function_name(),
                        runtime=runtime,
                        memory_mb=memory_mb,
                        timeout_seconds=timeout_seconds,
                        account_id=account_id,
                        region=region,
                        tags=tags,
                        handler=handler,
                        invocations_per_hour=invocations_per_hour,
                        avg_duration_ms=avg_duration_ms,
                    )

            elif event.action == "delete_functions":
                count = self._resolve_terminate_count(event)
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.delete_function(resource.id)
                    self._record_refusal(event, resource, applied)

            elif event.action == "invoke_functions":
                invocations = getattr(event, "invocations_per_hour", None)
                if invocations is None:
                    invocations = getattr(event, "invocation_count", None)
                avg_duration_ms = getattr(event, "avg_duration_ms", None)
                if invocations is None and avg_duration_ms is None:
                    invocations = 1000
                selected = self._select_for_event(event, event.count or 1)
                for resource in selected:
                    applied = self.invoke_function(
                        resource.id,
                        count=invocations,
                        avg_duration_ms=avg_duration_ms,
                    )
                    self._record_refusal(event, resource, applied)

            elif event.action == "create_tables":
                count = event.count or 1
                billing_mode = getattr(event, "billing_mode", None) or "PROVISIONED"
                rcu = getattr(event, "rcu", None)
                if rcu is None:
                    rcu = 5
                wcu = getattr(event, "wcu", None)
                if wcu is None:
                    wcu = 5
                table_class = getattr(event, "table_class", None) or "STANDARD"
                storage_gb = getattr(event, "storage_gb", None)
                if storage_gb is None:
                    storage_gb = 1.0
                tags = event.tags or {}

                for _ in range(count):
                    self.create_table(
                        table_name=self._generate_table_name(),
                        billing_mode=billing_mode,
                        account_id=account_id,
                        region=region,
                        tags=tags,
                        rcu=rcu,
                        wcu=wcu,
                        table_class=table_class,
                        storage_gb=storage_gb,
                    )

            elif event.action == "delete_tables":
                count = self._resolve_terminate_count(event)
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.delete_table(resource.id)
                    self._record_refusal(event, resource, applied)

            elif event.action == "update_table_capacity":
                count = event.count or 1
                rcu = getattr(event, "rcu", None)
                wcu = getattr(event, "wcu", None)
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.update_table_capacity(resource.id, rcu=rcu, wcu=wcu)
                    self._record_refusal(event, resource, applied)

            # RDS actions
            elif event.action == "create_rds_instances":
                count = event.count or 1
                db_instance_class = getattr(event, "db_instance_class", None) or "db.t3.medium"
                db_engine = getattr(event, "engine", None) or "mysql"
                engine_version = getattr(event, "engine_version", None) or "8.0"
                allocated_storage = getattr(event, "allocated_storage", None)
                if allocated_storage is None:
                    allocated_storage = 20
                storage_type = getattr(event, "storage_type", None) or "gp2"
                iops = getattr(event, "iops", None)
                multi_az = getattr(event, "multi_az", None) or False
                extended_support = getattr(event, "extended_support", None) or False
                extended_support_tier = cast(
                    Literal["yr1_yr2", "yr3"],
                    getattr(event, "extended_support_tier", None) or "yr1_yr2",
                )
                tags = event.tags or {}

                for _ in range(count):
                    self.create_rds_instance(
                        db_instance_identifier=self._generate_rds_instance_identifier(),
                        db_instance_class=db_instance_class,
                        engine=db_engine,
                        engine_version=engine_version,
                        allocated_storage=allocated_storage,
                        storage_type=storage_type,
                        iops=iops,
                        multi_az=multi_az,
                        account_id=account_id,
                        region=region,
                        tags=tags,
                        extended_support=extended_support,
                        extended_support_tier=extended_support_tier,
                    )

            elif event.action == "delete_rds_instances":
                count = self._resolve_terminate_count(event)
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.delete_rds_instance(resource.id)
                    self._record_refusal(event, resource, applied)

            elif event.action == "stop_rds_instances":
                count = event.count or 1
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.stop_rds_instance(resource.id)
                    self._record_refusal(event, resource, applied)

            elif event.action == "start_rds_instances":
                count = event.count or 1
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.start_rds_instance(resource.id)
                    self._record_refusal(event, resource, applied)

            elif event.action == "update_rds_extended_support":
                count = event.count or 1
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.update_rds_extended_support(
                        resource.id,
                        extended_support=event.extended_support,
                        extended_support_tier=event.extended_support_tier,
                    )
                    self._record_refusal(event, resource, applied)

            # Aurora actions
            elif event.action == "create_aurora_clusters":
                count = event.count or 1
                for resolved_name in batch_names(
                    event.db_cluster_identifier,
                    count,
                    self._generate_aurora_cluster_identifier,
                    self.world.random,
                ):
                    self.create_aurora_cluster(
                        db_cluster_identifier=resolved_name,
                        account_id=account_id,
                        region=region,
                        engine=cast(AuroraEngine, event.engine or "aurora-mysql"),
                        db_instance_class=event.db_instance_class,
                        average_acu=event.average_acu,
                        reader_count=event.reader_count or 0,
                        storage_type=cast(AuroraStorageType, event.storage_type or AURORA_STANDARD),
                        storage_gb=10 if event.storage_gb is None else event.storage_gb,
                        monthly_io_requests=event.monthly_io_requests or 0,
                        backup_storage_gb=event.backup_storage_gb or 0,
                        tags=event.tags or {},
                    )

            elif event.action == "delete_aurora_clusters":
                count = self._resolve_terminate_count(event)
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.delete_aurora_cluster(resource.id)
                    self._record_refusal(event, resource, applied)

            elif event.action == "stop_aurora_clusters":
                count = event.count or 1
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.stop_aurora_cluster(resource.id)
                    self._record_refusal(event, resource, applied)

            elif event.action == "start_aurora_clusters":
                count = event.count or 1
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.start_aurora_cluster(resource.id)
                    self._record_refusal(event, resource, applied)

            elif event.action == "update_aurora_clusters":
                count = event.count or 1
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.update_aurora_cluster(
                        resource.id,
                        storage_type=cast(AuroraStorageType | None, event.storage_type),
                        storage_gb=event.storage_gb,
                        monthly_io_requests=event.monthly_io_requests,
                        backup_storage_gb=event.backup_storage_gb,
                    )
                    self._record_refusal(event, resource, applied)

            elif event.action == "add_aurora_readers":
                count = event.count or 1
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.add_aurora_readers(
                        resource.id,
                        reader_count=1 if event.reader_count is None else event.reader_count,
                        db_instance_class=event.db_instance_class,
                        average_acu=event.average_acu,
                        tags=event.tags,
                    )
                    self._record_refusal(event, resource, applied)

            elif event.action == "remove_aurora_readers":
                count = event.count or 1
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.remove_aurora_readers(
                        resource.id,
                        reader_count=1 if event.reader_count is None else event.reader_count,
                    )
                    self._record_refusal(event, resource, applied)

            elif event.action == "update_aurora_instances":
                count = event.count or 1
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.update_aurora_instance(
                        resource.id, average_acu=event.average_acu
                    )
                    self._record_refusal(event, resource, applied)

            # EKS actions
            elif event.action == "create_eks_clusters":
                count = event.count or 1
                cluster_name = getattr(event, "cluster_name", None)
                kubernetes_version = getattr(event, "kubernetes_version", None) or "1.29"
                extended_support = getattr(event, "extended_support", None) or False
                tags = event.tags or {}

                for resolved_name in batch_names(
                    cluster_name,
                    count,
                    self._generate_eks_cluster_name,
                    self.world.random,
                ):
                    self.create_eks_cluster(
                        cluster_name=resolved_name,
                        kubernetes_version=kubernetes_version,
                        account_id=account_id,
                        region=region,
                        tags=tags,
                        extended_support=extended_support,
                    )

            elif event.action == "delete_eks_clusters":
                count = self._resolve_terminate_count(event)
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.delete_eks_cluster(resource.id)
                    self._record_refusal(event, resource, applied)

            elif event.action == "update_eks_cluster_extended_support":
                count = event.count or 1
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.update_eks_cluster_extended_support(
                        resource.id, extended_support=event.extended_support
                    )
                    self._record_refusal(event, resource, applied)

            elif event.action == "create_eks_nodegroups":
                count = event.count or 1
                cluster_name = getattr(event, "cluster_name", None)
                nodegroup_name = getattr(event, "nodegroup_name", None)
                instance_types = getattr(event, "instance_types", None)
                if instance_types is None:
                    instance_types = ["t3.medium"]
                desired_size = getattr(event, "desired_size", None)
                if desired_size is None:
                    desired_size = 2
                min_size = getattr(event, "min_size", None)
                if min_size is None:
                    min_size = 1
                max_size = getattr(event, "max_size", None)
                if max_size is None:
                    max_size = 3
                disk_size = getattr(event, "disk_size", None)
                if disk_size is None:
                    disk_size = 20
                ami_type = getattr(event, "ami_type", None) or "AL2_x86_64"
                tags = event.tags or {}

                requested_cluster_name = cluster_name
                # Find cluster if not specified
                if not cluster_name:
                    eks_clusters = [
                        r
                        for r in self.world.resources.values()
                        if isinstance(r, EKSClusterResource)
                    ]
                    if eks_clusters:
                        cluster_name = eks_clusters[0].cluster_name

                if cluster_name:
                    if requested_cluster_name and not any(
                        isinstance(r, EKSClusterResource) and r.cluster_name == cluster_name
                        for r in self.world.resources.values()
                    ):
                        self._record_event_warning(
                            event,
                            f"cluster_name {requested_cluster_name!r} matches no existing EKS "
                            "cluster; node group created anyway",
                        )
                    for _ in range(count):
                        self.create_eks_nodegroup(
                            cluster_name=cluster_name,
                            nodegroup_name=nodegroup_name or self._generate_eks_nodegroup_name(),
                            instance_types=instance_types
                            if isinstance(instance_types, list)
                            else [instance_types],
                            desired_size=desired_size,
                            min_size=min_size,
                            max_size=max_size,
                            disk_size=disk_size,
                            ami_type=ami_type,
                            account_id=account_id,
                            region=region,
                            tags=tags,
                        )
                else:
                    self._record_event_warning(
                        event,
                        "no cluster_name and no existing EKS cluster; no node group was created",
                    )

            elif event.action == "delete_eks_nodegroups":
                count = self._resolve_terminate_count(event)
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.delete_eks_nodegroup(resource.id)
                    self._record_refusal(event, resource, applied)

            elif event.action == "scale_eks_nodegroups":
                count = event.count or 1
                desired_size = getattr(event, "desired_size", None)
                min_size = getattr(event, "min_size", None)
                max_size = getattr(event, "max_size", None)
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.scale_eks_nodegroup(
                        resource.id,
                        desired_size=desired_size,
                        min_size=min_size,
                        max_size=max_size,
                    )
                    self._record_refusal(event, resource, applied)

            # ECS actions
            elif event.action == "create_ecs_clusters":
                count = event.count or 1
                cluster_name = getattr(event, "cluster_name", None)
                tags = event.tags or {}

                for _ in range(count):
                    # A single explicit cluster_name is used as-is. With count > 1 it
                    # is treated as a base name and suffixed per instance (same
                    # base-name-or-generate idiom as every other create_* dispatcher
                    # in this file) so a batch create can't mint colliding ARNs -
                    # AWS cluster names must be unique per account+region.
                    resolved_cluster_name = (
                        self._generate_ecs_cluster_name(cluster_name)
                        if cluster_name and count > 1
                        else cluster_name or self._generate_ecs_cluster_name()
                    )
                    self.create_ecs_cluster(
                        cluster_name=resolved_cluster_name,
                        account_id=account_id,
                        region=region,
                        tags=tags,
                    )

            elif event.action == "delete_ecs_clusters":
                count = self._resolve_terminate_count(event)
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.delete_ecs_cluster(resource.id)
                    self._record_refusal(event, resource, applied)

            elif event.action == "create_ecs_services":
                count = event.count or 1
                cluster_name = getattr(event, "cluster_name", None)
                service_name = getattr(event, "service_name", None)
                task_definition = getattr(event, "task_definition", None) or "app-task:1"
                desired_count = getattr(event, "desired_size", None)
                if desired_count is None:
                    desired_count = 1
                launch_type = getattr(event, "launch_type", None) or "FARGATE"
                cpu = getattr(event, "cpu", None) or "256"
                memory = getattr(event, "memory", None) or "512"
                tags = event.tags or {}

                requested_cluster_name = cluster_name
                # Find cluster if not specified
                if not cluster_name:
                    ecs_clusters = [
                        r
                        for r in self.world.resources.values()
                        if isinstance(r, ECSClusterResource)
                    ]
                    if ecs_clusters:
                        cluster_name = ecs_clusters[0].cluster_name

                if cluster_name:
                    if requested_cluster_name and not any(
                        isinstance(r, ECSClusterResource) and r.cluster_name == cluster_name
                        for r in self.world.resources.values()
                    ):
                        self._record_event_warning(
                            event,
                            f"cluster_name {requested_cluster_name!r} matches no existing ECS "
                            "cluster; service created anyway",
                        )
                    for _ in range(count):
                        # A single explicit service_name is used as-is (the common
                        # case of naming one specific service). With count > 1 it is
                        # treated as a base name and suffixed per instance, same as
                        # every other base-name-or-generate helper in this file, so a
                        # batch create doesn't mint colliding ARNs - AWS requires
                        # service names to be unique per (cluster, ACTIVE service).
                        resolved_service_name = (
                            self._generate_ecs_service_name(service_name)
                            if service_name and count > 1
                            else service_name or self._generate_ecs_service_name()
                        )
                        self.create_ecs_service(
                            cluster_name=cluster_name,
                            service_name=resolved_service_name,
                            task_definition=task_definition,
                            desired_count=desired_count,
                            launch_type=launch_type,
                            cpu=cpu,
                            memory=memory,
                            account_id=account_id,
                            region=region,
                            tags=tags,
                        )
                else:
                    self._record_event_warning(
                        event,
                        "no cluster_name and no existing ECS cluster; no service was created",
                    )

            elif event.action == "delete_ecs_services":
                count = self._resolve_terminate_count(event)
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.delete_ecs_service(resource.id)
                    self._record_refusal(event, resource, applied)

            elif event.action == "update_ecs_services":
                count = event.count or 1
                desired_count = getattr(event, "desired_size", None)
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.update_ecs_service(resource.id, desired_count=desired_count)
                    self._record_refusal(event, resource, applied)

            elif event.action == "run_ecs_tasks":
                count = event.count or 1
                cluster_name = getattr(event, "cluster_name", None)
                task_definition = getattr(event, "task_definition", None) or "app-task:1"
                launch_type = getattr(event, "launch_type", None) or "FARGATE"
                cpu = getattr(event, "cpu", None) or "256"
                memory = getattr(event, "memory", None) or "512"
                tags = event.tags or {}

                requested_cluster_name = cluster_name
                # Find cluster if not specified
                if not cluster_name:
                    ecs_clusters = [
                        r
                        for r in self.world.resources.values()
                        if isinstance(r, ECSClusterResource)
                    ]
                    if ecs_clusters:
                        cluster_name = ecs_clusters[0].cluster_name

                if cluster_name:
                    if requested_cluster_name and not any(
                        isinstance(r, ECSClusterResource) and r.cluster_name == cluster_name
                        for r in self.world.resources.values()
                    ):
                        self._record_event_warning(
                            event,
                            f"cluster_name {requested_cluster_name!r} matches no existing ECS "
                            "cluster; task created anyway",
                        )
                    for _ in range(count):
                        self.run_ecs_task(
                            cluster_name=cluster_name,
                            task_definition=task_definition,
                            launch_type=launch_type,
                            cpu=cpu,
                            memory=memory,
                            account_id=account_id,
                            region=region,
                            tags=tags,
                        )
                else:
                    self._record_event_warning(
                        event,
                        "no cluster_name and no existing ECS cluster; no task was created",
                    )

            elif event.action == "stop_ecs_tasks":
                count = event.count or 1
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.stop_ecs_task(resource.id)
                    self._record_refusal(event, resource, applied)

            # ElastiCache actions
            elif event.action == "create_elasticache_clusters":
                count = event.count or 1
                engine = getattr(event, "engine", None) or "redis"
                node_type = getattr(event, "node_type", None) or "cache.t3.micro"
                num_cache_nodes = getattr(event, "num_cache_nodes", None)
                if num_cache_nodes is None:
                    num_cache_nodes = 1
                engine_version = getattr(event, "engine_version", None) or "7.0"
                tags = event.tags or {}

                for _ in range(count):
                    cluster_id = self._generate_elasticache_cluster_id()
                    self.create_elasticache_cluster(
                        cluster_id=cluster_id,
                        engine=engine,
                        node_type=node_type,
                        account_id=account_id,
                        region=region,
                        num_cache_nodes=num_cache_nodes,
                        engine_version=engine_version,
                        tags=tags,
                    )

            elif event.action == "delete_elasticache_clusters":
                count = self._resolve_terminate_count(event)
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.delete_elasticache_cluster(resource.id)
                    self._record_refusal(event, resource, applied)

            elif event.action == "modify_elasticache_clusters":
                count = event.count or 1
                num_cache_nodes = getattr(event, "num_cache_nodes", None)
                node_type = getattr(event, "node_type", None)
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.modify_elasticache_cluster(
                        resource.id,
                        num_cache_nodes=num_cache_nodes,
                        node_type=node_type,
                    )
                    self._record_refusal(event, resource, applied)

            # OpenSearch actions
            elif event.action == "create_opensearch_domains":
                count = event.count or 1
                domain_name = getattr(event, "domain_name", None)
                engine_version = getattr(event, "engine_version", None) or "OpenSearch_2.11"
                instance_type = getattr(event, "instance_type", None) or "m5.large.search"
                instance_count = getattr(event, "instance_count", None)
                if instance_count is None:
                    instance_count = 2
                ebs_volume_size = getattr(event, "ebs_volume_size", None)
                if ebs_volume_size is None:
                    ebs_volume_size = 100
                ebs_volume_type = getattr(event, "ebs_volume_type", None) or "gp3"
                dedicated_master_enabled = getattr(event, "dedicated_master_enabled", None) or False
                dedicated_master_type = getattr(event, "dedicated_master_type", None)
                dedicated_master_count = getattr(event, "dedicated_master_count", None)
                if dedicated_master_count is None:
                    dedicated_master_count = 0
                tags = event.tags or {}

                for resolved_name in batch_names(
                    domain_name,
                    count,
                    self._generate_opensearch_domain_name,
                    self.world.random,
                ):
                    self.create_opensearch_domain(
                        domain_name=resolved_name,
                        engine_version=engine_version,
                        instance_type=instance_type,
                        instance_count=instance_count,
                        account_id=account_id,
                        region=region,
                        tags=tags,
                        dedicated_master_enabled=dedicated_master_enabled,
                        dedicated_master_type=dedicated_master_type,
                        dedicated_master_count=dedicated_master_count,
                        ebs_enabled=True,
                        ebs_volume_type=ebs_volume_type,
                        ebs_volume_size=ebs_volume_size,
                    )

            elif event.action == "delete_opensearch_domains":
                count = self._resolve_terminate_count(event)
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.delete_opensearch_domain(resource.id)
                    self._record_refusal(event, resource, applied)

            elif event.action == "update_opensearch_domains":
                count = event.count or 1
                update_instance_type: str | None = getattr(event, "instance_type", None)
                update_instance_count: int | None = getattr(event, "instance_count", None)
                update_ebs_volume_size: int | None = getattr(event, "ebs_volume_size", None)
                update_ebs_volume_type: str | None = getattr(event, "ebs_volume_type", None)
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.update_opensearch_domain(
                        resource.id,
                        instance_type=update_instance_type,
                        instance_count=update_instance_count,
                        ebs_volume_size=update_ebs_volume_size,
                        ebs_volume_type=update_ebs_volume_type,
                    )
                    self._record_refusal(event, resource, applied)

            # S3 actions
            elif event.action == "create_s3_buckets":
                count = event.count or 1
                account, region = self._resolve_placement(event.account_id)
                data_transfer_gb = event.data_transfer_gb
                if data_transfer_gb is None:
                    data_transfer_gb = 0.0
                for resolved_name in batch_names(
                    event.bucket_name,
                    count,
                    lambda: friendly_name(self.world.random.randint(100000, 999999), "bucket"),
                    self.world.random,
                ):
                    self.create_s3_bucket(
                        bucket_name=resolved_name,
                        account_id=account.id,
                        region=region,
                        tags=event.tags or {},
                        storage_class=event.storage_class or "STANDARD",
                        versioning_enabled=event.versioning_enabled or False,
                        encryption_enabled=event.encryption_enabled or False,
                        storage_gb=event.storage_gb,
                        data_transfer_gb=data_transfer_gb,
                        object_count=event.object_count or 0,
                        retrieval_gb=event.retrieval_gb or 0.0,
                        retrieval_speed=event.retrieval_speed,
                        access_tiers=event.access_tiers,
                    )

            elif event.action == "delete_s3_buckets":
                count = self._resolve_terminate_count(event)
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.delete_s3_bucket(resource.id)
                    self._record_refusal(event, resource, applied)

            elif event.action == "update_s3_bucket_storage":
                count = event.count or 1
                storage_gb = event.storage_gb if event.storage_gb is not None else 100
                storage_bytes = storage_gb * 1_073_741_824  # Convert GB to bytes
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.update_s3_bucket_storage(
                        resource.id,
                        storage_bytes=storage_bytes,
                        object_count=event.object_count,
                        storage_class=event.storage_class,
                    )
                    self._record_refusal(event, resource, applied)

            elif event.action == "update_s3_bucket_access":
                selected = self._select_for_event(event, event.count or 1)
                for resource in selected:
                    applied = self.update_s3_bucket_access(
                        resource.id,
                        retrieval_gb=event.retrieval_gb,
                        retrieval_speed=event.retrieval_speed,
                        access_tiers=event.access_tiers,
                    )
                    self._record_refusal(event, resource, applied)

            elif event.action == "transition_s3_buckets":
                selected = self._select_for_event(event, event.count or 1)
                for resource in selected:
                    # Validated at load: a transition names the class to move into.
                    applied = self.transition_s3_bucket(resource.id, event.storage_class or "")
                    self._record_refusal(event, resource, applied)
                    if (
                        applied
                        and isinstance(resource, S3BucketResource)
                        and resource.storage_bytes
                        and not resource.object_count
                    ):
                        self._record_event_warning(
                            event,
                            f"bucket {resource.aws_id} has no object_count, so its "
                            "transition requests are not billed",
                        )

            # SQS actions
            elif event.action == "create_sqs_queues":
                count = event.count or 1
                account, region = self._resolve_placement(event.account_id)
                message_retention_seconds = event.message_retention_seconds
                if message_retention_seconds is None:
                    message_retention_seconds = 345600
                visibility_timeout = event.visibility_timeout
                if visibility_timeout is None:
                    visibility_timeout = 30
                monthly_requests = event.monthly_requests
                if monthly_requests is None:
                    monthly_requests = 1000000
                fifo_queue = event.fifo_queue or False
                for resolved_name in batch_names(
                    event.queue_name,
                    count,
                    lambda: friendly_name(self.world.random.randint(100000, 999999), "queue"),
                    self.world.random,
                    fifo=fifo_queue,
                ):
                    self.create_sqs_queue(
                        queue_name=resolved_name,
                        account_id=account.id,
                        region=region,
                        tags=event.tags or {},
                        fifo_queue=fifo_queue,
                        message_retention_seconds=message_retention_seconds,
                        visibility_timeout_seconds=visibility_timeout,
                        monthly_requests=monthly_requests,
                    )

            elif event.action == "delete_sqs_queues":
                count = self._resolve_terminate_count(event)
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.delete_sqs_queue(resource.id)
                    self._record_refusal(event, resource, applied)

            elif event.action == "update_sqs_queues":
                count = event.count or 1
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.update_sqs_queue(
                        resource.id, monthly_requests=event.monthly_requests
                    )
                    self._record_refusal(event, resource, applied)

            # SNS actions
            elif event.action == "create_sns_topics":
                count = event.count or 1
                account, region = self._resolve_placement(event.account_id)
                monthly_notifications = event.monthly_notifications
                if monthly_notifications is None:
                    monthly_notifications = 100000
                fifo_topic = event.fifo_topic or False
                for resolved_name in batch_names(
                    event.topic_name,
                    count,
                    lambda: friendly_name(self.world.random.randint(100000, 999999), "topic"),
                    self.world.random,
                    fifo=fifo_topic,
                ):
                    self.create_sns_topic(
                        topic_name=resolved_name,
                        account_id=account.id,
                        region=region,
                        tags=event.tags or {},
                        fifo_topic=fifo_topic,
                        monthly_notifications=monthly_notifications,
                    )

            elif event.action == "delete_sns_topics":
                count = self._resolve_terminate_count(event)
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.delete_sns_topic(resource.id)
                    self._record_refusal(event, resource, applied)

            elif event.action == "update_sns_topics":
                count = event.count or 1
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.update_sns_topic(
                        resource.id,
                        monthly_notifications=event.monthly_notifications,
                    )
                    self._record_refusal(event, resource, applied)

            # NAT Gateway actions
            elif event.action == "create_nat_gateways":
                count = event.count or 1
                account, region = self._resolve_placement(event.account_id)
                data_transfer_gb = event.data_transfer_gb
                if data_transfer_gb is None:
                    data_transfer_gb = 0.0
                for _ in range(count):
                    self.create_nat_gateway(
                        account_id=account.id,
                        region=region,
                        subnet_id=event.subnet_id
                        or f"subnet-{self.world.random.randint(100000, 999999):x}",
                        connectivity_type=cast(
                            Literal["public", "private"], event.connectivity_type or "public"
                        ),
                        tags=event.tags or {},
                        data_transfer_gb=data_transfer_gb,
                        allocation_id=event.allocation_id,
                    )

            elif event.action == "delete_nat_gateways":
                count = self._resolve_terminate_count(event)
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.delete_nat_gateway(resource.id)
                    self._record_refusal(event, resource, applied)

            elif event.action == "update_nat_gateways":
                count = event.count or 1
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.update_nat_gateway(
                        resource.id, data_processed_gb=event.data_transfer_gb
                    )
                    self._record_refusal(event, resource, applied)

            # Amazon VPC actions
            elif event.action == "create_public_ipv4_addresses":
                account, region = self._resolve_placement(event.account_id)
                for _ in range(event.count or 1):
                    self.create_public_ipv4_address(
                        account_id=account.id,
                        region=region,
                        address_status=event.address_status or "in_use",
                        tags=event.tags or {},
                    )

            elif event.action == "update_public_ipv4_addresses":
                for resource in self._select_for_event(event, event.count or 1):
                    applied = self.update_public_ipv4_address(
                        resource.id, address_status=event.address_status
                    )
                    self._record_refusal(event, resource, applied)

            elif event.action == "delete_public_ipv4_addresses":
                count = self._resolve_terminate_count(event)
                for resource in self._select_for_event(event, count):
                    applied = self.delete_public_ipv4_address(resource.id)
                    self._record_refusal(event, resource, applied)

            elif event.action == "create_vpc_endpoints":
                account, region = self._resolve_placement(event.account_id)
                for _ in range(event.count or 1):
                    self.create_vpc_endpoint(
                        account_id=account.id,
                        region=region,
                        vpc_id=event.vpc_id,
                        endpoint_service=event.endpoint_service or "secretsmanager",
                        availability_zone_count=event.availability_zone_count or 1,
                        gb_per_hour=event.gb_per_hour or 0.0,
                        tags=event.tags or {},
                    )

            elif event.action == "update_vpc_endpoints":
                for resource in self._select_for_event(event, event.count or 1):
                    applied = self.update_vpc_endpoint(
                        resource.id,
                        availability_zone_count=event.availability_zone_count,
                        gb_per_hour=event.gb_per_hour,
                    )
                    self._record_refusal(event, resource, applied)

            elif event.action == "delete_vpc_endpoints":
                count = self._resolve_terminate_count(event)
                for resource in self._select_for_event(event, count):
                    applied = self.delete_vpc_endpoint(resource.id)
                    self._record_refusal(event, resource, applied)

            elif event.action == "create_transit_gateways":
                account, region = self._resolve_placement(event.account_id)
                for resolved_name in batch_names(
                    event.transit_gateway_name,
                    event.count or 1,
                    lambda: friendly_name(
                        self.world.random.randint(100000, 999999), "transit-gateway"
                    ),
                    self.world.random,
                ):
                    self.create_transit_gateway(
                        account_id=account.id,
                        region=region,
                        transit_gateway_name=resolved_name,
                        tags=event.tags or {},
                    )

            elif event.action == "delete_transit_gateways":
                count = self._resolve_terminate_count(event)
                for resource in self._select_for_event(event, count):
                    applied = self.delete_transit_gateway(resource.id)
                    self._record_refusal(event, resource, applied)

            elif event.action == "create_transit_gateway_attachments":
                account, region = self._resolve_placement(event.account_id)
                transit_gateway = self.find_transit_gateway(region, event.transit_gateway_name)
                if transit_gateway is None:
                    wanted = (
                        f"Transit Gateway named {event.transit_gateway_name!r}"
                        if event.transit_gateway_name
                        else "Transit Gateway"
                    )
                    self._record_event_warning(
                        event, f"no {wanted} in {region}; no VPC was attached"
                    )
                    return
                for _ in range(event.count or 1):
                    self.create_transit_gateway_attachment(
                        account_id=account.id,
                        transit_gateway=transit_gateway,
                        vpc_id=event.vpc_id,
                        gb_per_hour=event.gb_per_hour or 0.0,
                        tags=event.tags or {},
                    )

            elif event.action == "update_transit_gateway_attachments":
                for resource in self._select_for_event(event, event.count or 1):
                    applied = self.update_transit_gateway_attachment(
                        resource.id, gb_per_hour=event.gb_per_hour
                    )
                    self._record_refusal(event, resource, applied)

            elif event.action == "delete_transit_gateway_attachments":
                count = self._resolve_terminate_count(event)
                for resource in self._select_for_event(event, count):
                    applied = self.delete_transit_gateway_attachment(resource.id)
                    self._record_refusal(event, resource, applied)

            # CloudWatch Logs actions
            elif event.action == "create_log_groups":
                count = event.count or 1
                account, region = self._resolve_placement(event.account_id)
                stored_bytes = event.stored_bytes if event.stored_bytes is not None else 0
                ingested_bytes = (
                    event.ingested_bytes_per_month
                    if event.ingested_bytes_per_month is not None
                    else 0
                )
                for resolved_name in batch_names(
                    event.log_group_name,
                    count,
                    lambda: friendly_name(self.world.random.randint(100000, 999999), "log-group"),
                    self.world.random,
                ):
                    self.create_log_group(
                        log_group_name=resolved_name,
                        account_id=account.id,
                        region=region,
                        tags=event.tags or {},
                        retention_days=event.retention_days,
                        stored_bytes=stored_bytes,
                        ingested_bytes_per_month=ingested_bytes,
                    )

            elif event.action == "delete_log_groups":
                count = self._resolve_terminate_count(event)
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.delete_log_group(resource.id)
                    self._record_refusal(event, resource, applied)

            elif event.action == "update_log_group_retention":
                count = event.count or 1
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.update_log_group_retention(
                        resource.id,
                        retention_days=(
                            event.retention_days if event.retention_days is not None else 30
                        ),
                    )
                    self._record_refusal(event, resource, applied)

            # CloudWatch metric, alarm and dashboard actions
            elif event.action == "create_cloudwatch_metrics":
                count = event.count or 1
                account, region = self._resolve_placement(event.account_id)
                for resolved_name in batch_names(
                    event.metric_namespace,
                    count,
                    lambda: friendly_name(self.world.random.randint(100000, 999999), "metrics"),
                    self.world.random,
                ):
                    self.create_cloudwatch_metrics(
                        metric_namespace=resolved_name,
                        account_id=account.id,
                        region=region,
                        tags=event.tags or {},
                        metric_count=event.metric_count if event.metric_count is not None else 10,
                        monthly_requests=event.monthly_requests or 0,
                        monthly_metrics_requested=event.monthly_metrics_requested or 0,
                    )

            elif event.action == "update_cloudwatch_metrics":
                count = event.count or 1
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.update_cloudwatch_metrics(
                        resource.id,
                        metric_count=event.metric_count,
                        monthly_requests=event.monthly_requests,
                        monthly_metrics_requested=event.monthly_metrics_requested,
                    )
                    self._record_refusal(event, resource, applied)

            elif event.action == "delete_cloudwatch_metrics":
                count = self._resolve_terminate_count(event)
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.delete_cloudwatch_metrics(resource.id)
                    self._record_refusal(event, resource, applied)

            elif event.action == "create_cloudwatch_alarms":
                count = event.count or 1
                account, region = self._resolve_placement(event.account_id)
                for resolved_name in batch_names(
                    event.alarm_name,
                    count,
                    lambda: friendly_name(self.world.random.randint(100000, 999999), "alarm"),
                    self.world.random,
                ):
                    self.create_cloudwatch_alarm(
                        alarm_name=resolved_name,
                        account_id=account.id,
                        region=region,
                        tags=event.tags or {},
                        alarm_type=event.alarm_type or "standard",
                        metric_count=event.metric_count if event.metric_count is not None else 1,
                    )

            elif event.action == "update_cloudwatch_alarms":
                count = event.count or 1
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.update_cloudwatch_alarm(
                        resource.id,
                        alarm_type=event.alarm_type,
                        metric_count=event.metric_count,
                    )
                    self._record_refusal(event, resource, applied)

            elif event.action == "delete_cloudwatch_alarms":
                count = self._resolve_terminate_count(event)
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.delete_cloudwatch_alarm(resource.id)
                    self._record_refusal(event, resource, applied)

            elif event.action == "create_cloudwatch_dashboards":
                count = event.count or 1
                account, _ = self._resolve_placement(event.account_id)
                for resolved_name in batch_names(
                    event.dashboard_name,
                    count,
                    lambda: friendly_name(self.world.random.randint(100000, 999999), "dashboard"),
                    self.world.random,
                ):
                    self.create_cloudwatch_dashboard(
                        dashboard_name=resolved_name,
                        account_id=account.id,
                        tags=event.tags or {},
                        metric_count=event.metric_count if event.metric_count is not None else 100,
                    )

            elif event.action == "update_cloudwatch_dashboards":
                count = event.count or 1
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.update_cloudwatch_dashboard(
                        resource.id,
                        metric_count=event.metric_count,
                    )
                    self._record_refusal(event, resource, applied)

            elif event.action == "delete_cloudwatch_dashboards":
                count = self._resolve_terminate_count(event)
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.delete_cloudwatch_dashboard(resource.id)
                    self._record_refusal(event, resource, applied)

            # API Gateway actions
            elif event.action == "create_api_gateways":
                count = event.count or 1
                account, region = self._resolve_placement(event.account_id)
                monthly_requests = event.monthly_requests
                if monthly_requests is None:
                    monthly_requests = 1000000
                for _ in range(count):
                    self.create_api_gateway(
                        api_type=cast(
                            Literal["REST", "HTTP", "WEBSOCKET"], event.api_type or "REST"
                        ),
                        account_id=account.id,
                        region=region,
                        tags=event.tags or {},
                        name=event.api_name
                        or friendly_name(self.world.random.randint(100000, 999999), "api"),
                        endpoint_type=cast(
                            Literal["REGIONAL", "EDGE", "PRIVATE"],
                            event.endpoint_type or "REGIONAL",
                        ),
                        monthly_requests=monthly_requests,
                    )

            elif event.action == "delete_api_gateways":
                count = self._resolve_terminate_count(event)
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.delete_api_gateway(resource.id)
                    self._record_refusal(event, resource, applied)

            elif event.action == "update_api_gateways":
                count = event.count or 1
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.update_api_gateway(
                        resource.id,
                        monthly_requests=event.monthly_requests,
                    )
                    self._record_refusal(event, resource, applied)

            # CloudFront actions
            elif event.action == "create_cloudfront_distributions":
                count = event.count or 1
                account, region = self._resolve_placement(event.account_id)
                monthly_requests = event.monthly_requests
                if monthly_requests is None:
                    monthly_requests = 1000000
                data_transfer_gb = event.data_transfer_gb
                if data_transfer_gb is None:
                    data_transfer_gb = 100.0
                for _ in range(count):
                    self.create_cloudfront_distribution(
                        account_id=account.id,
                        region=region,
                        origin_domain=event.origin_domain
                        or f"origin-{self.world.random.randint(100000, 999999)}.example.com",
                        price_class=cast(
                            Literal["PriceClass_All", "PriceClass_200", "PriceClass_100"],
                            event.price_class or "PriceClass_All",
                        ),
                        monthly_requests=monthly_requests,
                        data_transfer_gb=data_transfer_gb,
                        tags=event.tags or {},
                    )

            elif event.action == "delete_cloudfront_distributions":
                count = self._resolve_terminate_count(event)
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.delete_cloudfront_distribution(resource.id)
                    self._record_refusal(event, resource, applied)

            elif event.action == "disable_cloudfront_distributions":
                count = event.count or 1
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.disable_cloudfront_distribution(resource.id)
                    self._record_refusal(event, resource, applied)

            # Secrets Manager actions
            elif event.action == "create_secrets":
                count = event.count or 1
                account, region = self._resolve_placement(event.account_id)
                monthly_api_calls = event.monthly_api_calls
                if monthly_api_calls is None:
                    monthly_api_calls = 10000
                for _ in range(count):
                    self.create_secret(
                        secret_name=event.secret_name
                        or friendly_name(self.world.random.randint(100000, 999999), "secret"),
                        account_id=account.id,
                        region=region,
                        tags=event.tags or {},
                        rotation_enabled=event.rotation_enabled or False,
                        monthly_api_calls=monthly_api_calls,
                    )

            elif event.action == "delete_secrets":
                count = self._resolve_terminate_count(event)
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.delete_secret(resource.id)
                    self._record_refusal(event, resource, applied)

            elif event.action == "update_secrets":
                count = event.count or 1
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.update_secret(
                        resource.id,
                        monthly_api_calls=event.monthly_api_calls,
                        rotation_enabled=event.rotation_enabled,
                    )
                    self._record_refusal(event, resource, applied)

            # KMS actions
            elif event.action == "create_kms_keys":
                count = event.count or 1
                account, region = self._resolve_placement(event.account_id)
                monthly_requests = event.monthly_requests
                if monthly_requests is None:
                    monthly_requests = 10000
                key_manager = event.key_manager
                if key_manager is None:
                    key_manager = "CUSTOMER"
                for _ in range(count):
                    self.create_kms_key(
                        account_id=account.id,
                        region=region,
                        tags=event.tags or {},
                        key_spec=cast(
                            Literal["SYMMETRIC_DEFAULT", "RSA_2048", "RSA_4096", "ECC_NIST_P256"],
                            event.key_spec or "SYMMETRIC_DEFAULT",
                        ),
                        key_usage=cast(
                            Literal["ENCRYPT_DECRYPT", "SIGN_VERIFY"],
                            event.key_usage or "ENCRYPT_DECRYPT",
                        ),
                        key_manager=key_manager,
                        monthly_requests=monthly_requests,
                    )

            elif event.action == "delete_kms_keys":
                count = self._resolve_terminate_count(event)
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.delete_kms_key(
                        resource.id,
                        pending_window_days=(
                            event.pending_window_days
                            if event.pending_window_days is not None
                            else 30
                        ),
                    )
                    self._record_refusal(event, resource, applied)

            elif event.action == "cancel_kms_key_deletions":
                count = event.count or 1
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.cancel_kms_key_deletion(resource.id)
                    self._record_refusal(event, resource, applied)

            # Amazon Bedrock actions
            elif event.action == "create_bedrock_endpoints":
                count = event.count or 1
                account, region = self._resolve_placement(event.account_id)
                endpoint_name = getattr(event, "endpoint_name", None)
                for resolved_name in batch_names(
                    endpoint_name,
                    count,
                    lambda: friendly_name(self.world.random.randint(100000, 999999), "bedrock"),
                    self.world.random,
                ):
                    provider = getattr(event, "provider", None) or "Amazon"
                    model_id = (
                        getattr(event, "model_id", None)
                        or getattr(event, "model", None)
                        or "Nova 2.0 Lite"
                    )
                    tier = str(getattr(event, "tier", None) or "standard")
                    raw_in = getattr(event, "hourly_input_tokens", None)
                    hourly_in = int(raw_in) if raw_in is not None else 100000
                    raw_out = getattr(event, "hourly_output_tokens", None)
                    hourly_out = int(raw_out) if raw_out is not None else 20000
                    raw_cr = getattr(event, "hourly_cache_read_tokens", None)
                    hourly_cr = int(raw_cr) if raw_cr is not None else 0
                    raw_cw = getattr(event, "hourly_cache_write_tokens", None)
                    hourly_cw = int(raw_cw) if raw_cw is not None else 0
                    self.create_bedrock_endpoint(
                        endpoint_name=resolved_name,
                        account_id=account.id,
                        region=region,
                        provider=provider,
                        model_id=model_id,
                        tier=tier,
                        hourly_input_tokens=hourly_in,
                        hourly_output_tokens=hourly_out,
                        hourly_cache_read_tokens=hourly_cr,
                        hourly_cache_write_tokens=hourly_cw,
                        tags=event.tags or {},
                        iam_principal=getattr(event, "iam_principal", None),
                    )

            elif event.action == "delete_bedrock_endpoints":
                count = self._resolve_terminate_count(event)
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.delete_bedrock_endpoint(resource.id)
                    self._record_refusal(event, resource, applied)

            elif event.action == "update_bedrock_endpoints":
                count = event.count or 1
                selected = self._select_for_event(event, count)
                model_val = getattr(event, "model_id", None) or getattr(event, "model", None)
                for resource in selected:
                    applied = self.update_bedrock_endpoint(
                        resource.id,
                        provider=getattr(event, "provider", None),
                        model_id=model_val,
                        tier=getattr(event, "tier", None),
                        hourly_input_tokens=getattr(event, "hourly_input_tokens", None),
                        hourly_output_tokens=getattr(event, "hourly_output_tokens", None),
                        hourly_cache_read_tokens=getattr(event, "hourly_cache_read_tokens", None),
                        hourly_cache_write_tokens=getattr(event, "hourly_cache_write_tokens", None),
                        iam_principal=getattr(event, "iam_principal", None),
                    )
                    self._record_refusal(event, resource, applied)

            # Amazon Athena actions
            elif event.action == "create_athena_workgroups":
                count = event.count or 1
                account, region = self._resolve_placement(event.account_id)
                monthly_tb_scanned = event.monthly_tb_scanned
                if monthly_tb_scanned is None:
                    monthly_tb_scanned = 1.0
                for resolved_name in batch_names(
                    event.workgroup_name,
                    count,
                    lambda: friendly_name(self.world.random.randint(100000, 999999), "workgroup"),
                    self.world.random,
                ):
                    self.create_athena_workgroup(
                        workgroup_name=resolved_name,
                        account_id=account.id,
                        region=region,
                        monthly_tb_scanned=monthly_tb_scanned,
                        tags=event.tags or {},
                    )

            elif event.action == "delete_athena_workgroups":
                count = self._resolve_terminate_count(event)
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.delete_athena_workgroup(resource.id)
                    self._record_refusal(event, resource, applied)

            elif event.action == "update_athena_workgroups":
                count = event.count or 1
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.update_athena_workgroup(
                        resource.id, monthly_tb_scanned=event.monthly_tb_scanned
                    )
                    self._record_refusal(event, resource, applied)

            elif event.action == "create_athena_capacity_reservations":
                count = event.count or 1
                account, region = self._resolve_placement(event.account_id)
                for resolved_name in batch_names(
                    event.reservation_name,
                    count,
                    lambda: friendly_name(
                        self.world.random.randint(100000, 999999), "athena-capacity"
                    ),
                    self.world.random,
                ):
                    self.create_athena_capacity_reservation(
                        reservation_name=resolved_name,
                        account_id=account.id,
                        region=region,
                        dpus=event.dpus or ATHENA_MIN_RESERVED_DPUS,
                        tags=event.tags or {},
                    )

            elif event.action == "delete_athena_capacity_reservations":
                count = self._resolve_terminate_count(event)
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.delete_athena_capacity_reservation(resource.id)
                    self._record_refusal(event, resource, applied)

            elif event.action == "update_athena_capacity_reservations":
                count = event.count or 1
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.update_athena_capacity_reservation(resource.id, dpus=event.dpus)
                    self._record_refusal(event, resource, applied)

            # AWS Glue actions
            elif event.action == "create_glue_jobs":
                count = event.count or 1
                account, region = self._resolve_placement(event.account_id)
                for resolved_name in batch_names(
                    event.job_name,
                    count,
                    lambda: friendly_name(self.world.random.randint(100000, 999999), "glue-job"),
                    self.world.random,
                ):
                    self.create_glue_job(
                        job_name=resolved_name,
                        account_id=account.id,
                        region=region,
                        execution_class=event.execution_class or "STANDARD",
                        dpus=event.dpus or 10,
                        start_hour_utc=event.start_hour_utc or 0,
                        run_every_hours=event.run_every_hours or 24,
                        run_minutes=event.run_minutes or 60,
                        tags=event.tags or {},
                    )

            elif event.action == "delete_glue_jobs":
                count = self._resolve_terminate_count(event)
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.delete_glue_job(resource.id)
                    self._record_refusal(event, resource, applied)

            elif event.action == "update_glue_jobs":
                count = event.count or 1
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.update_glue_job(
                        resource.id,
                        execution_class=event.execution_class,
                        dpus=event.dpus,
                        start_hour_utc=event.start_hour_utc,
                        run_every_hours=event.run_every_hours,
                        run_minutes=event.run_minutes,
                    )
                    self._record_refusal(event, resource, applied)

            elif event.action == "create_glue_crawlers":
                count = event.count or 1
                account, region = self._resolve_placement(event.account_id)
                for resolved_name in batch_names(
                    event.crawler_name,
                    count,
                    lambda: friendly_name(
                        self.world.random.randint(100000, 999999), "glue-crawler"
                    ),
                    self.world.random,
                ):
                    self.create_glue_crawler(
                        crawler_name=resolved_name,
                        account_id=account.id,
                        region=region,
                        dpus=event.dpus or 2,
                        start_hour_utc=event.start_hour_utc or 0,
                        run_every_hours=event.run_every_hours or 24,
                        run_minutes=event.run_minutes or GLUE_MIN_CRAWLER_MINUTES,
                        tags=event.tags or {},
                    )

            elif event.action == "delete_glue_crawlers":
                count = self._resolve_terminate_count(event)
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.delete_glue_crawler(resource.id)
                    self._record_refusal(event, resource, applied)

            elif event.action == "update_glue_crawlers":
                count = event.count or 1
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.update_glue_crawler(
                        resource.id,
                        dpus=event.dpus,
                        start_hour_utc=event.start_hour_utc,
                        run_every_hours=event.run_every_hours,
                        run_minutes=event.run_minutes,
                    )
                    self._record_refusal(event, resource, applied)

            elif event.action == "create_glue_catalogs":
                # An account has one Data Catalog per region, so there is no count.
                account, region = self._resolve_placement(event.account_id)
                stored_objects = event.stored_objects
                if stored_objects is None:
                    stored_objects = 100_000
                monthly_requests = event.monthly_requests
                if monthly_requests is None:
                    monthly_requests = 1_000_000
                self.create_glue_catalog(
                    account_id=account.id,
                    region=region,
                    stored_objects=stored_objects,
                    monthly_requests=monthly_requests,
                    tags=event.tags or {},
                )

            elif event.action == "delete_glue_catalogs":
                count = self._resolve_terminate_count(event)
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.delete_glue_catalog(resource.id)
                    self._record_refusal(event, resource, applied)

            elif event.action == "update_glue_catalogs":
                count = event.count or 1
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.update_glue_catalog(
                        resource.id,
                        stored_objects=event.stored_objects,
                        monthly_requests=event.monthly_requests,
                    )
                    self._record_refusal(event, resource, applied)

            # Redshift actions
            elif event.action == "create_redshift_clusters":
                count = event.count or 1
                account, region = self._resolve_placement(event.account_id)
                number_of_nodes = event.number_of_nodes
                if number_of_nodes is None:
                    number_of_nodes = 2
                for _ in range(count):
                    self.create_redshift_cluster(
                        cluster_identifier=friendly_name(
                            self.world.random.randint(100000, 999999), "redshift"
                        ),
                        node_type=event.node_type or "dc2.large",
                        number_of_nodes=number_of_nodes,
                        account_id=account.id,
                        region=region,
                        tags=event.tags or {},
                    )

            elif event.action == "delete_redshift_clusters":
                count = self._resolve_terminate_count(event)
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.delete_redshift_cluster(resource.id)
                    self._record_refusal(event, resource, applied)

            elif event.action == "pause_redshift_clusters":
                count = event.count or 1
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.pause_redshift_cluster(resource.id)
                    self._record_refusal(event, resource, applied)

            elif event.action == "resume_redshift_clusters":
                count = event.count or 1
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.resume_redshift_cluster(resource.id)
                    self._record_refusal(event, resource, applied)

            # Amazon SageMaker actions
            elif event.action == "create_sagemaker_endpoints":
                count = event.count or 1
                account, region = self._resolve_placement(event.account_id)
                for resolved_name in batch_names(
                    event.endpoint_name,
                    count,
                    lambda: friendly_name(
                        self.world.random.randint(100000, 999999), "sagemaker-endpoint"
                    ),
                    self.world.random,
                ):
                    self.create_sagemaker_endpoint(
                        endpoint_name=resolved_name,
                        account_id=account.id,
                        region=region,
                        instance_type=event.instance_type or "ml.m5.xlarge",
                        instance_count=event.instance_count or 1,
                        tags=event.tags or {},
                    )

            elif event.action == "delete_sagemaker_endpoints":
                count = self._resolve_terminate_count(event)
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.delete_sagemaker_endpoint(resource.id)
                    self._record_refusal(event, resource, applied)

            elif event.action == "update_sagemaker_endpoints":
                count = event.count or 1
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.update_sagemaker_endpoint(
                        resource.id,
                        instance_type=event.instance_type,
                        instance_count=event.instance_count,
                    )
                    self._record_refusal(event, resource, applied)

            elif event.action == "create_sagemaker_notebooks":
                count = event.count or 1
                account, region = self._resolve_placement(event.account_id)
                for resolved_name in batch_names(
                    event.notebook_name,
                    count,
                    lambda: friendly_name(
                        self.world.random.randint(100000, 999999), "sagemaker-notebook"
                    ),
                    self.world.random,
                ):
                    self.create_sagemaker_notebook(
                        notebook_name=resolved_name,
                        account_id=account.id,
                        region=region,
                        instance_type=event.instance_type or "ml.t3.medium",
                        tags=event.tags or {},
                    )

            elif event.action == "delete_sagemaker_notebooks":
                count = self._resolve_terminate_count(event)
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.delete_sagemaker_notebook(resource.id)
                    self._record_refusal(event, resource, applied)

            elif event.action == "stop_sagemaker_notebooks":
                count = event.count or 1
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.stop_sagemaker_notebook(resource.id)
                    self._record_refusal(event, resource, applied)

            elif event.action == "start_sagemaker_notebooks":
                count = event.count or 1
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.start_sagemaker_notebook(resource.id)
                    self._record_refusal(event, resource, applied)

            elif event.action == "update_sagemaker_notebooks":
                count = event.count or 1
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.update_sagemaker_notebook(
                        resource.id, instance_type=event.instance_type
                    )
                    self._record_refusal(event, resource, applied)

            elif event.action == "create_sagemaker_jobs":
                if event.duration_hours is None:
                    self._record_event_warning(
                        event, "create_sagemaker_jobs has no duration_hours; no job was created"
                    )
                else:
                    count = event.count or 1
                    account, region = self._resolve_placement(event.account_id)
                    job_type = event.job_type or "training"
                    for _ in range(count):
                        self.create_sagemaker_job(
                            job_name=self._generate_sagemaker_job_name(event.job_name, job_type),
                            duration_hours=event.duration_hours,
                            account_id=account.id,
                            region=region,
                            job_type=job_type,
                            instance_type=event.instance_type or "ml.m5.xlarge",
                            instance_count=event.instance_count or 1,
                            tags=event.tags or {},
                        )

            elif event.action == "stop_sagemaker_jobs":
                count = event.count or 1
                selected = self._select_for_event(event, count)
                for resource in selected:
                    applied = self.stop_sagemaker_job(resource.id)
                    self._record_refusal(event, resource, applied)

            # Commitment actions
            elif event.action == "purchase_reserved_instance":
                self.purchase_reserved_instance(
                    service=event.service or "ec2",
                    region=event.region or region,
                    instance_type=event.instance_type or "m5.large",
                    count=event.count or 1,
                    owner_account_id=account_id,
                    name=event.name,
                    scope=event.scope or RIScope.REGION,
                    availability_zone=event.availability_zone,
                    operating_system=event.operating_system,
                    tenancy=event.tenancy,
                    engine=event.engine,
                    deployment_option=event.deployment_option,
                    offering_class=event.offering_class or RIOfferingClass.STANDARD,
                    term=event.term or CommitmentTerm.ONE_YEAR,
                    payment_option=event.payment_option,
                    duration_hours=event.duration_hours,
                    sharing_enabled=event.sharing_enabled
                    if event.sharing_enabled is not None
                    else True,
                    discount_rate=event.discount_rate,
                    effective_rate=event.effective_rate,
                    tags=event.tags or {},
                )

            elif event.action == "purchase_savings_plan":
                if event.hourly_commitment is None:
                    self._record_event_warning(
                        event,
                        "purchase_savings_plan has no hourly_commitment; nothing was purchased",
                    )
                else:
                    self.purchase_savings_plan(
                        hourly_commitment=event.hourly_commitment,
                        owner_account_id=account_id,
                        name=event.name,
                        offering_type=event.offering_type or SavingsPlanOfferingType.COMPUTE,
                        term=event.term or CommitmentTerm.ONE_YEAR,
                        payment_option=event.payment_option or PaymentOption.NO_UPFRONT,
                        region=event.region,
                        instance_type_family=event.instance_type_family,
                        duration_hours=event.duration_hours,
                        sharing_enabled=event.sharing_enabled
                        if event.sharing_enabled is not None
                        else True,
                        discount_rate=event.discount_rate,
                        effective_rate=event.effective_rate,
                        tags=event.tags or {},
                    )

            elif event.action == "exchange_reservation":
                if not event.source_commitments:
                    self._record_event_warning(
                        event,
                        "exchange_reservation has no source_commitments; nothing was exchanged",
                    )
                else:
                    try:
                        self.exchange_reservation(
                            event.source_commitments,
                            ExchangeTarget(
                                instance_type=event.instance_type,
                                operating_system=event.operating_system,
                                tenancy=event.tenancy,
                                scope=event.scope,
                                availability_zone=event.availability_zone,
                                payment_option=event.payment_option,
                                discount_rate=event.discount_rate,
                                effective_rate=event.effective_rate,
                            ),
                            name=event.name,
                            tags=event.tags,
                        )
                    except ReservationExchangeError as exc:
                        self._record_event_warning(event, f"nothing was exchanged: {exc}")

            elif event.action == "expire_commitment":
                identifier = event.commitment_id or event.name
                if identifier is None:
                    self._record_event_warning(
                        event,
                        "expire_commitment has no commitment_id or name; nothing was expired",
                    )
                elif not self.expire_commitment(identifier, self._get_simulation_time()):
                    self._record_event_warning(
                        event,
                        f"could not expire {identifier!r}: unknown identifier or timestamp "
                        "outside its open interval",
                    )

            self.total_events_executed += 1
            anomaly_stats = self._anomaly_stats_for(event)
            if anomaly_stats is not None:
                anomaly_stats["events_executed"] += 1

    def _execute_scripted_events(self, hour: int) -> None:
        """Execute all scripted events scheduled for the given hour.

        Args:
            hour: The simulation hour (0-indexed).

        Raises:
            ResourceExistsError: If an event creates a resource whose name is still in use.
        """
        events = self._get_events_for_hour(hour)
        for event in events:
            try:
                self._run_scripted_event(event)
            except ResourceExistsError as exc:
                raise ResourceExistsError(
                    f"scripted event at hour {event.hour} (action={event.action}): {exc}"
                ) from exc

    def _hour_tick_process(self) -> Generator[simpy.Event]:
        """SimPy process that advances simulation hour by hour.

        This process runs for the entire simulation duration, yielding
        at each hour boundary and notifying all observers. Executes any
        scripted events scheduled for each hour.

        Yields:
            SimPy timeout events (one hour at a time).
        """
        for hour in range(self.total_hours):
            self.current_hour = hour
            current_time = self._get_simulation_time()

            # Update world state current time
            self.world.current_time = current_time

            # Split active intervals at tagging activation boundaries before demand,
            # events or observer snapshots run, so rows on either side differ in tags.
            projector = self.tagging_projector
            if projector is not None and projector.has_activation_days:
                self._interval_ledger.refresh_tag_activation(self.world.resources, current_time)

            # Apply the demand curve first: a resource's metered attributes are repriced
            # before the hour's scripted events run (so a scripted event in the same hour
            # still wins, because it writes last) and before any observer takes its
            # hour-boundary snapshot (so the snapshot already reflects the new block).
            self._apply_demand(current_time)

            # Re-price Spot instances for the UTC day before events and the snapshot.
            self._apply_spot_prices(current_time)

            # Drop snapshot charges that billed the hour just ended, for the same reason.
            self.settle_snapshots(current_time)

            # Execute any scripted events for this hour
            self._execute_scripted_events(hour)

            # Start, continue or end scheduled Glue runs, with the hour's changes in force
            self._run_glue_schedules(current_time)

            # Re-price declared traffic for this hour
            self._update_traffic(hour, current_time)

            # Notify observers of hour boundary
            self._notify_hour_boundary(hour, current_time)

            # Report progress if callback is set
            if self.progress_callback is not None:
                self.progress_callback(hour, self.total_hours)

            # Wait for one hour (3600 seconds)
            yield self.env.timeout(SECONDS_PER_HOUR)

        # Final update after last hour
        self.current_hour = self.total_hours

    def _stochastic_process(self, timeline: list[StochasticEvent]) -> Generator[simpy.Event]:
        """SimPy process that executes pre-computed stochastic events.

        Iterates through the sorted timeline of stochastic events, yielding
        SimPy timeouts between events and executing the appropriate action
        at each event time. Supports EC2, Lambda, EBS, DynamoDB, and RDS.

        For lifecycle/delete events, resource selection happens at execution
        time using the current world state. Events are skipped and counted
        in ``stochastic_skipped`` if no eligible targets exist.

        Each executed event runs under the ``"stochastic_event"`` change cause,
        entered after the event's timeout and exited before the loop continues
        (including on every skip/``continue`` path), so the cause is never held
        across a yield and delayed transitions inherit it from ``WorldState``.

        Args:
            timeline: Sorted list of StochasticEvent to execute.

        Yields:
            SimPy timeout events.
        """
        last_time = 0
        account, default_region = self._resolve_placement()
        account_id = account.id

        for event in timeline:
            delay = event.sim_seconds - last_time
            if delay > 0:
                yield self.env.timeout(delay)
            last_time = event.sim_seconds

            with self._change_cause("stochastic_event"):
                # ----- EC2 events -----
                if event.action == "launch":
                    region = event.region or default_region
                    self.launch_instance(
                        instance_type=event.instance_type or "t3.micro",
                        account_id=account_id,
                        region=region,
                        tags=event.tags,
                    )

                elif event.action in ("terminate", "stop", "start"):
                    # Select eligible resources at execution time
                    candidates = select_resources(
                        self.world,
                        event.selector,
                        count=len(self.world.resources),
                        resource_type=EC2Resource,
                    )
                    # Filter by min_lifetime_hours
                    if event.min_lifetime_hours > 0:
                        current_time = self._get_simulation_time()
                        filtered = []
                        for r in candidates:
                            if hasattr(r, "launch_time") and r.launch_time is not None:
                                age_hours = (current_time - r.launch_time).total_seconds() / 3600
                                if age_hours >= event.min_lifetime_hours:
                                    filtered.append(r)
                        candidates = filtered

                    # Only consider resources the action can actually act on. A
                    # previous churn draw may have left a resource STOPPING/PENDING
                    # (e.g. terminate schedules TERMINATED 10-30s later), and the
                    # next event at the same instant would otherwise re-select it.
                    accepted_states = {
                        "terminate": (ResourceState.RUNNING, ResourceState.STOPPED),
                        "stop": (ResourceState.RUNNING,),
                        "start": (ResourceState.STOPPED,),
                    }[event.action]
                    candidates = [r for r in candidates if r.state in accepted_states]

                    if not candidates:
                        self.stochastic_skipped += 1
                        logger.debug(
                            "stochastic %s: no eligible resources (selector=%s, min_lifetime=%dh)",
                            event.action,
                            event.selector,
                            event.min_lifetime_hours,
                        )
                        continue

                    # Pick one target deterministically (first by sorted ID)
                    target = candidates[0]
                    # A stochastic lifecycle change is not an anomaly's doing, even
                    # when it touches a resource an anomaly event once created.
                    self._release_origin(target.id)

                    if event.action == "terminate":
                        self.terminate_instance(target.id)
                    elif event.action == "stop":
                        self.stop_instance(target.id)
                    elif event.action == "start":
                        self.start_instance(target.id)

                # ----- Lambda events -----
                elif event.action == "create_lambda":
                    region = event.region or default_region
                    memory_mb = event.memory_mb if event.memory_mb is not None else 128
                    self.create_function(
                        function_name=friendly_name(
                            self.world.random.randint(100000, 999999), "function"
                        ),
                        runtime=event.runtime or "python3.12",
                        memory_mb=memory_mb,
                        timeout_seconds=30,
                        account_id=account_id,
                        region=region,
                        tags=event.tags,
                    )

                elif event.action == "delete_lambda":
                    lambda_candidates: list[Resource] = [
                        r
                        for r in self.world.resources.values()
                        if isinstance(r, LambdaResource) and r.state != ResourceState.TERMINATED
                    ]
                    lambda_candidates = self._filter_stochastic_candidates(
                        lambda_candidates, event.selector
                    )
                    lambda_targets = self._filter_by_lifetime(
                        lambda_candidates, event.min_lifetime_hours
                    )
                    if not lambda_targets:
                        self.stochastic_skipped += 1
                        logger.debug(
                            "stochastic delete_lambda: no eligible Lambda functions (min_lifetime=%dh)",
                            event.min_lifetime_hours,
                        )
                        continue
                    target = sorted(lambda_targets, key=lambda r: r.id)[0]
                    self._release_origin(target.id)
                    self.delete_function(target.id)

                # ----- EBS events -----
                elif event.action == "create_ebs":
                    region = event.region or default_region
                    vol_type: EBSVolumeType = event.volume_type or "gp3"  # type: ignore[assignment]
                    size_gb = event.size_gb if event.size_gb is not None else 100
                    self.create_volume(
                        volume_type=vol_type,
                        size_gb=size_gb,
                        account_id=account_id,
                        region=region,
                        tags=event.tags,
                    )

                elif event.action == "delete_ebs":
                    ebs_candidates: list[Resource] = [
                        r
                        for r in self.world.resources.values()
                        if isinstance(r, EBSResource) and r.ebs_state == EBSState.AVAILABLE
                    ]
                    ebs_candidates = self._filter_stochastic_candidates(
                        ebs_candidates, event.selector
                    )
                    ebs_targets = self._filter_by_lifetime(ebs_candidates, event.min_lifetime_hours)
                    if not ebs_targets:
                        self.stochastic_skipped += 1
                        logger.debug(
                            "stochastic delete_ebs: no eligible EBS volumes (min_lifetime=%dh)",
                            event.min_lifetime_hours,
                        )
                        continue
                    target = sorted(ebs_targets, key=lambda r: r.id)[0]
                    self._release_origin(target.id)
                    self.delete_volume(target.id)

                # ----- DynamoDB events -----
                elif event.action == "create_dynamodb":
                    region = event.region or default_region
                    table_name = friendly_name(self.world.random.randint(100000, 999999), "table")
                    rcu = event.rcu if event.rcu is not None else 5
                    wcu = event.wcu if event.wcu is not None else 5
                    self.create_table(
                        table_name=table_name,
                        billing_mode=event.billing_mode or "PROVISIONED",
                        account_id=account_id,
                        region=region,
                        tags=event.tags,
                        rcu=rcu,
                        wcu=wcu,
                    )

                elif event.action == "delete_dynamodb":
                    ddb_candidates: list[Resource] = [
                        r
                        for r in self.world.resources.values()
                        if isinstance(r, DynamoDBResource) and r.state == ResourceState.ACTIVE
                    ]
                    ddb_candidates = self._filter_stochastic_candidates(
                        ddb_candidates, event.selector
                    )
                    ddb_targets = self._filter_by_lifetime(ddb_candidates, event.min_lifetime_hours)
                    if not ddb_targets:
                        self.stochastic_skipped += 1
                        logger.debug(
                            "stochastic delete_dynamodb: no eligible DynamoDB tables "
                            "(min_lifetime=%dh)",
                            event.min_lifetime_hours,
                        )
                        continue
                    target = sorted(ddb_targets, key=lambda r: r.id)[0]
                    self._release_origin(target.id)
                    self.delete_table(target.id)

                # ----- RDS events -----
                elif event.action == "create_rds":
                    region = event.region or default_region
                    db_id = friendly_name(self.world.random.randint(100000, 999999), "database")
                    allocated_storage = (
                        event.allocated_storage if event.allocated_storage is not None else 20
                    )
                    self.create_rds_instance(
                        db_instance_identifier=db_id,
                        db_instance_class=event.db_instance_class or "db.t3.micro",
                        engine=event.engine or "mysql",
                        account_id=account_id,
                        region=region,
                        tags=event.tags,
                        allocated_storage=allocated_storage,
                    )

                elif event.action == "delete_rds":
                    rds_candidates: list[Resource] = [
                        r
                        for r in self.world.resources.values()
                        if isinstance(r, RDSResource)
                        and r.rds_state in (RDSState.AVAILABLE, RDSState.STOPPED)
                    ]
                    rds_candidates = self._filter_stochastic_candidates(
                        rds_candidates, event.selector
                    )
                    rds_targets = self._filter_by_lifetime(rds_candidates, event.min_lifetime_hours)
                    if not rds_targets:
                        self.stochastic_skipped += 1
                        logger.debug(
                            "stochastic delete_rds: no eligible RDS instances (min_lifetime=%dh)",
                            event.min_lifetime_hours,
                        )
                        continue
                    target = sorted(rds_targets, key=lambda r: r.id)[0]
                    self._release_origin(target.id)
                    self.delete_rds_instance(target.id)

    def _filter_stochastic_candidates(
        self, resources: list[Resource], selector: str | None
    ) -> list[Resource]:
        """Apply a stochastic event's selector to its pre-filtered candidates.

        Stochastic delete branches build their candidate list from resource type
        and state first. A selector must narrow that list the way a scripted
        event's selector does, without disturbing the no-selector fast path:
        when ``selector`` is ``None`` the original list is returned unchanged,
        preserving its order and every random draw downstream of it.

        Args:
            resources: Candidates already filtered by service, state and type.
            selector: The event's resource selector, or ``None`` for all.

        Returns:
            The candidates whose IDs the selector matches, in the original order.
        """
        if selector is None:
            return resources
        matching_ids = {
            resource.id
            for resource in select_resources(self.world, selector, count=len(self.world.resources))
        }
        return [resource for resource in resources if resource.id in matching_ids]

    def _filter_by_lifetime(
        self, resources: Sequence[Resource], min_lifetime_hours: int
    ) -> list[Resource]:
        """Filter resources by minimum lifetime age.

        Args:
            resources: List of resources to filter.
            min_lifetime_hours: Minimum age in hours. If 0, no filtering is applied.

        Returns:
            Filtered list of resources meeting the minimum age requirement.
        """
        if min_lifetime_hours <= 0:
            return list(resources)
        current_time = self._get_simulation_time()
        filtered = []
        for r in resources:
            if hasattr(r, "created_at") and r.created_at is not None:
                age_hours = (current_time - r.created_at).total_seconds() / 3600
                if age_hours >= min_lifetime_hours:
                    filtered.append(r)
        return filtered

    # ========== Baseline Initialization Methods ==========

    def _initialize_baseline(self) -> None:
        """Initialize baseline resources that exist before simulation starts.

        Creates resources from the scenario's baseline configuration with
        backdated timestamps. Observer notifications are suppressed during
        this phase -- baseline resources should appear as pre-existing, not
        newly created.

        Rather than running the SimPy environment to complete state
        transitions (which would advance the simulation clock),
        resource final states are set directly after creation. The
        orphaned SimPy transition processes will see an unexpected state
        and harmlessly skip when the simulation runs.

        Commitments are registered in the same suppressed block, so their
        purchase does not look like a mid-run event either. A scenario with
        commitments but no ``baseline:`` block still registers them.
        """
        if not self.scenario.baseline and not self.scenario.commitments:
            return

        self._suppress_notifications = True

        try:
            if self.scenario.baseline:
                # Create baseline resources
                for res_config in self.scenario.baseline.resources:
                    created_at = self.scenario.simulation.start_date - timedelta(
                        days=res_config.age_days
                    )
                    account, region = self._resolve_placement(res_config.account_id)

                    zone = res_config.availability_zone
                    if zone is not None:
                        try:
                            validate_availability_zone(zone, region)
                        except ValueError as exc:
                            raise ValueError(
                                f"baseline resource group (service={res_config.service!r}): {exc}"
                            ) from exc

                    with self.world.pinned_availability_zone(zone):
                        for _ in range(res_config.count):
                            self._create_single_baseline_resource(
                                res_config, account, region, created_at
                            )

                # Create waste pattern resources
                for waste_config in self.scenario.baseline.waste:
                    created_at = self.scenario.simulation.start_date - timedelta(
                        days=waste_config.age_days
                    )
                    account, region = self._resolve_placement(waste_config.account_id)

                    for _ in range(waste_config.count):
                        self._create_single_waste_resource(
                            waste_config, account, region, created_at
                        )

            self.settle_baseline_capacity()
            self._initialize_baseline_commitments()

        finally:
            self._suppress_notifications = False

        if not self.scenario.baseline:
            if self.scenario.commitments:
                self._initialize_ground_truth_baseline_cost()
            return

        for resource in self.world.resources.values():
            self._record_billing_change(resource, self.scenario.simulation.start_date)

        # Initialize ground truth observer with baseline cost
        self._initialize_ground_truth_baseline_cost()

        logger.info(
            "Baseline initialized: %d resources in world state",
            len(self.world.resources),
        )

    def _create_single_baseline_resource(
        self,
        config: BaselineResource,
        account: AccountConfig,
        region: str,
        created_at: datetime,
    ) -> str | None:
        """Create a single baseline resource based on config.

        Args:
            config: Baseline resource configuration from the scenario.
            account: AWS account configuration.
            region: AWS region for the resource.
            created_at: Backdated creation timestamp.

        Returns:
            The resource ID of the created resource, or None if unsupported.
        """
        service = config.service
        tags = dict(config.tags)
        resource_id: str | None = None

        if service == "ec2":
            resource_id = self.launch_instance(
                instance_type=config.instance_type or "t3.micro",
                account_id=account.id,
                region=region,
                tags=tags,
                operating_system=config.operating_system or "Linux",
                tenancy=config.tenancy or "Shared",
                purchase_option=config.purchase_option,
            )
            resource = self.world.get_resource(resource_id)
            if resource is not None and isinstance(resource, EC2Resource):
                resource.launch_time = created_at
                resource.created_at = created_at
                # Set final state directly: RUNNING or STOPPED
                target_state = (
                    ResourceState.STOPPED if config.state == "stopped" else ResourceState.RUNNING
                )
                self.world.update_resource_state(resource_id, target_state, created_at)

        elif service == "capacity_reservation":
            resource_id = self.create_capacity_reservation(
                instance_type=config.instance_type or "",
                account_id=account.id,
                region=region,
                instance_count=config.instance_count or 1,
                operating_system=config.operating_system or "Linux",
                tenancy=config.tenancy or "Shared",
                tags=tags,
            )
            reservation = self.world.get_resource(resource_id)
            if reservation is not None:
                reservation.created_at = created_at

        elif service == "ebs":
            vol_type: EBSVolumeType = config.volume_type or "gp3"  # type: ignore[assignment]
            size_gb = config.size_gb if config.size_gb is not None else 100
            resource_id = self.create_volume(
                volume_type=vol_type,
                size_gb=size_gb,
                account_id=account.id,
                region=region,
                tags=tags,
                iops=config.iops,
                throughput=config.throughput,
            )
            resource = self.world.get_resource(resource_id)
            if resource is not None and isinstance(resource, EBSResource):
                resource.created_at = created_at
                # Set final state: ebs_state=AVAILABLE, base state=RUNNING
                resource.ebs_state = EBSState.AVAILABLE
                self.world.update_resource_state(resource_id, ResourceState.RUNNING, created_at)

        elif service == "ebs_snapshot":
            volume = self._baseline_snapshot_source(config.source_volume_name, account.id, region)
            resource_id = self.create_snapshot(
                volume.id,
                stored_size_gb=config.stored_size_gb,
                changed_percent=config.changed_percent,
                full_size_gb=config.full_size_gb,
                tags=tags,
            )
            snapshot = self.world.get_resource(resource_id or "")
            if not isinstance(snapshot, EBSSnapshotResource):
                raise ValueError(
                    f"baseline service 'ebs_snapshot': no snapshot of the {volume.size_gb} GB "
                    "volume can be taken with these sizes. The first snapshot of a volume is "
                    "full; each later one needs stored_size_gb or changed_percent, and none can "
                    "store more than the volume holds."
                )
            snapshot.created_at = created_at
            if config.storage_tier == "archive":
                self.archive_snapshot(snapshot.id)
                snapshot.archived_at = created_at

        elif service == "elb":
            lcu_hours = config.lcu_hours if config.lcu_hours is not None else 0.0
            resource_id = self.create_load_balancer(
                lb_type=config.lb_type or "application",
                scheme=config.scheme or "internet-facing",
                account_id=account.id,
                region=region,
                tags=tags,
                lcu_hours=lcu_hours,
            )
            resource = self.world.get_resource(resource_id)
            if resource is not None and isinstance(resource, ELBResource):
                resource.created_at = created_at
                # Set final state: ACTIVE
                self.world.update_resource_state(resource_id, ResourceState.ACTIVE, created_at)

        elif service == "lambda":
            invocations_per_hour = (
                config.invocations_per_hour if config.invocations_per_hour is not None else 1000
            )
            avg_duration_ms = config.avg_duration_ms if config.avg_duration_ms is not None else 100
            memory_mb = config.memory_mb if config.memory_mb is not None else 128
            timeout_seconds = config.timeout_seconds if config.timeout_seconds is not None else 3
            resource_id = self.create_function(
                function_name=friendly_name(self.world.random.randint(100000, 999999), "function"),
                runtime=config.runtime or "python3.12",
                memory_mb=memory_mb,
                timeout_seconds=timeout_seconds,
                account_id=account.id,
                region=region,
                tags=tags,
                handler=config.handler or "index.handler",
                invocations_per_hour=invocations_per_hour,
                avg_duration_ms=avg_duration_ms,
            )
            resource = self.world.get_resource(resource_id)
            if resource is not None and isinstance(resource, LambdaResource):
                resource.created_at = created_at
                # Set final state: ACTIVE
                resource.lambda_state = LambdaState.ACTIVE
                self.world.update_resource_state(resource_id, ResourceState.ACTIVE, created_at)

        elif service == "dynamodb":
            rcu = config.read_capacity_units if config.read_capacity_units is not None else 5
            wcu = config.write_capacity_units if config.write_capacity_units is not None else 5
            if config.storage_gb_ddb is not None:
                storage_gb = config.storage_gb_ddb
            elif config.storage_gb is not None:
                storage_gb = config.storage_gb
            else:
                storage_gb = 1.0
            resource_id = self.create_table(
                table_name=friendly_name(self.world.random.randint(100000, 999999), "table"),
                billing_mode=config.billing_mode or "PROVISIONED",
                rcu=rcu,
                wcu=wcu,
                table_class=config.table_class or "STANDARD",
                storage_gb=storage_gb,
                account_id=account.id,
                region=region,
                tags=tags,
            )
            resource = self.world.get_resource(resource_id)
            if resource is not None and isinstance(resource, DynamoDBResource):
                resource.created_at = created_at
                # Set final state: ACTIVE
                self.world.update_resource_state(resource_id, ResourceState.ACTIVE, created_at)

        elif service == "rds":
            allocated_storage = (
                config.allocated_storage if config.allocated_storage is not None else 20
            )
            resource_id = self.create_rds_instance(
                db_instance_identifier=friendly_name(
                    self.world.random.randint(100000, 999999), "database"
                ),
                db_instance_class=config.db_instance_class or "db.t3.medium",
                engine=config.engine or "mysql",
                engine_version=config.engine_version or "8.0",
                allocated_storage=allocated_storage,
                storage_type=config.storage_type or "gp2",
                iops=config.iops,
                multi_az=config.multi_az or False,
                extended_support=config.extended_support or False,
                extended_support_tier=config.extended_support_tier or "yr1_yr2",
                account_id=account.id,
                region=region,
                tags=tags,
            )
            resource = self.world.get_resource(resource_id)
            if resource is not None and isinstance(resource, RDSResource):
                resource.created_at = created_at
                if config.state == "stopped":
                    # Match a scripted stop_rds_instance's settled state so a later
                    # start_rds_instances event works on the baseline instance.
                    resource.rds_state = RDSState.STOPPED
                    self.world.update_resource_state(resource_id, ResourceState.STOPPED, created_at)
                    # A baseline stopped instance gets AWS's seven-day automatic
                    # restart counted from simulation start, not from the
                    # backdated created_at/age_days: the scenario does not say
                    # when it was stopped. The helper schedules the timer at the
                    # current SimPy time (0) and draws no random numbers.
                    self._schedule_rds_automatic_restart(resource_id)
                else:
                    # Set final state: rds_state=AVAILABLE, base state=ACTIVE
                    resource.rds_state = RDSState.AVAILABLE
                    self.world.update_resource_state(resource_id, ResourceState.ACTIVE, created_at)

        elif service == "elasticache":
            num_cache_nodes = config.num_cache_nodes if config.num_cache_nodes is not None else 1
            resource_id = self.create_elasticache_cluster(
                cluster_id=friendly_name(self.world.random.randint(100000, 999999), "cache"),
                engine=config.engine or "redis",
                node_type=config.node_type or "cache.t3.micro",
                num_cache_nodes=num_cache_nodes,
                account_id=account.id,
                region=region,
                tags=tags,
            )
            resource = self.world.get_resource(resource_id)
            if resource is not None and isinstance(resource, ElastiCacheResource):
                resource.created_at = created_at
                # Set final state: elasticache_state=AVAILABLE, base state=ACTIVE
                resource.elasticache_state = ElastiCacheState.AVAILABLE
                self.world.update_resource_state(resource_id, ResourceState.ACTIVE, created_at)

        elif service == "s3":
            bucket_name = config.bucket_name or friendly_name(
                self.world.random.randint(100000, 999999), "bucket"
            )
            data_transfer_gb = (
                config.data_transfer_gb if config.data_transfer_gb is not None else 0.0
            )
            resource_id = self.create_s3_bucket(
                bucket_name=bucket_name,
                account_id=account.id,
                region=region,
                tags=tags,
                storage_class=config.storage_class or "STANDARD",
                storage_gb=config.storage_gb,
                data_transfer_gb=data_transfer_gb,
                object_count=config.object_count or 0,
                retrieval_gb=config.retrieval_gb or 0.0,
                retrieval_speed=config.retrieval_speed,
                access_tiers=config.access_tiers,
            )
            resource = self.world.get_resource(resource_id)
            if resource is not None and isinstance(resource, S3BucketResource):
                resource.created_at = created_at
                # Set final state: s3_state=ACTIVE, base state=ACTIVE
                resource.s3_state = S3BucketState.ACTIVE
                self.world.update_resource_state(resource_id, ResourceState.ACTIVE, created_at)
                # Data that predates the window is past any minimum storage duration.
                self._s3_young_data[resource_id] = YoungData(resource.storage_bytes)

        elif service == "sagemaker_endpoint":
            resource_id = self._create_baseline_sagemaker_endpoint(
                account, region, created_at, tags, config.instance_type, config.instance_count
            )

        elif service == "sagemaker_notebook":
            resource_id = self._create_baseline_sagemaker_notebook(
                account,
                region,
                created_at,
                tags,
                config.instance_type,
                stopped=config.state == "stopped",
            )

        else:
            raise ValueError(
                f"Baseline: unsupported service {service!r}. This should have "
                "been rejected at scenario-load time by "
                "BaselineResource.validate_service (scenario.py) -- if it "
                "wasn't, that validator's valid_services set and this "
                "dispatcher have drifted apart."
            )

        return resource_id

    def _create_baseline_sagemaker_endpoint(
        self,
        account: AccountConfig,
        region: str,
        created_at: datetime,
        tags: dict[str, str],
        instance_type: str | None,
        instance_count: int | None,
    ) -> str:
        """Create an endpoint that was in service before the simulation started."""
        resource_id = self.create_sagemaker_endpoint(
            endpoint_name=friendly_name(
                self.world.random.randint(100000, 999999), "sagemaker-endpoint"
            ),
            account_id=account.id,
            region=region,
            instance_type=instance_type or "ml.m5.xlarge",
            instance_count=instance_count or 1,
            tags=tags,
        )
        self._settle_baseline_sagemaker(resource_id, created_at)
        return resource_id

    def _create_baseline_sagemaker_notebook(
        self,
        account: AccountConfig,
        region: str,
        created_at: datetime,
        tags: dict[str, str],
        instance_type: str | None,
        *,
        stopped: bool = False,
    ) -> str:
        """Create a notebook instance that existed before the simulation started."""
        resource_id = self.create_sagemaker_notebook(
            notebook_name=friendly_name(
                self.world.random.randint(100000, 999999), "sagemaker-notebook"
            ),
            account_id=account.id,
            region=region,
            instance_type=instance_type or "ml.t3.medium",
            tags=tags,
        )
        self._settle_baseline_sagemaker(resource_id, created_at, stopped=stopped)
        return resource_id

    def _settle_baseline_sagemaker(
        self, resource_id: str, created_at: datetime, *, stopped: bool = False
    ) -> None:
        """Put a backdated SageMaker resource straight into its final state."""
        resource = self.world.get_resource(resource_id)
        if resource is not None and isinstance(resource, SageMakerResource):
            resource.created_at = created_at
            resource.sagemaker_state = (
                SageMakerState.STOPPED if stopped else SageMakerState.IN_SERVICE
            )
            self.world.update_resource_state(
                resource_id,
                ResourceState.STOPPED if stopped else ResourceState.ACTIVE,
                created_at,
            )

    def _baseline_snapshot_source(
        self, volume_name: str | None, account_id: str, region: str
    ) -> EBSResource:
        """Return the baseline volume the next baseline snapshot is taken of.

        Snapshots spread evenly over the volumes created so far in the same account and
        region: each goes to the volume with the fewest, the earliest created first.

        Raises:
            ValueError: If no such volume exists.
        """
        volumes = [
            resource
            for resource in self.world.resources.values()
            if isinstance(resource, EBSResource)
            and (resource.account_id, resource.region) == (account_id, region)
            and volume_name in (None, resource.tags.get("Name"))
        ]
        if not volumes:
            named = f" named {volume_name!r}" if volume_name else ""
            raise ValueError(
                f"baseline service 'ebs_snapshot': account {account_id} has no baseline EBS "
                f"volume{named} in {region} before this entry. Add the volume above it, or use "
                "the waste type 'orphaned_snapshots' for a snapshot whose volume is gone."
            )
        return min(volumes, key=lambda volume: len(self._volume_snapshots.get(volume.id, ())))

    def _create_single_waste_resource(
        self,
        config: WastePattern,
        account: AccountConfig,
        region: str,
        created_at: datetime,
    ) -> None:
        """Create a single waste pattern resource.

        Args:
            config: Waste pattern configuration from the scenario.
            account: AWS account configuration.
            region: AWS region for the resource.
            created_at: Backdated creation timestamp.
        """
        waste_type = config.type
        tags = dict(config.tags)

        if waste_type == "stopped_instances":
            resource_id = self.launch_instance(
                instance_type=config.instance_type or "m5.large",
                account_id=account.id,
                region=region,
                tags=tags,
            )
            resource = self.world.get_resource(resource_id)
            if resource is not None and isinstance(resource, EC2Resource):
                resource.created_at = created_at
                resource.launch_time = created_at
                # Set to stopped state directly
                self.world.update_resource_state(resource_id, ResourceState.STOPPED, created_at)

        elif waste_type == "unattached_ebs":
            waste_vol_type: EBSVolumeType = config.volume_type or "gp3"  # type: ignore[assignment]
            waste_size_gb = config.size_gb if config.size_gb is not None else 500
            resource_id = self.create_volume(
                volume_type=waste_vol_type,
                size_gb=waste_size_gb,
                account_id=account.id,
                region=region,
                tags=tags,
            )
            resource = self.world.get_resource(resource_id)
            if resource is not None and isinstance(resource, EBSResource):
                resource.created_at = created_at
                # Set final state: unattached volume
                resource.ebs_state = EBSState.AVAILABLE
                self.world.update_resource_state(resource_id, ResourceState.RUNNING, created_at)

        elif waste_type == "orphaned_snapshots":
            resource_id = self.create_orphaned_snapshot(
                float(config.size_gb if config.size_gb is not None else 500),
                account.id,
                region,
                tags=tags,
            )
            resource = self.world.get_resource(resource_id)
            if resource is not None:
                resource.created_at = created_at

        elif waste_type == "unused_alb":
            resource_id = self.create_load_balancer(
                lb_type=config.lb_type or "application",
                scheme="internet-facing",
                account_id=account.id,
                region=region,
                tags=tags,
            )
            resource = self.world.get_resource(resource_id)
            if resource is not None and isinstance(resource, ELBResource):
                resource.created_at = created_at
                # Set final state: ACTIVE (unused but active ALB)
                self.world.update_resource_state(resource_id, ResourceState.ACTIVE, created_at)

        elif waste_type == "idle_rds":
            resource_id = self.create_rds_instance(
                db_instance_identifier=friendly_name(
                    self.world.random.randint(100000, 999999), "database"
                ),
                db_instance_class=config.db_instance_class or "db.t3.medium",
                engine=config.engine or "mysql",
                account_id=account.id,
                region=region,
                tags=tags,
            )
            resource = self.world.get_resource(resource_id)
            if resource is not None and isinstance(resource, RDSResource):
                resource.created_at = created_at
                # Set final state: available idle RDS
                resource.rds_state = RDSState.AVAILABLE
                self.world.update_resource_state(resource_id, ResourceState.ACTIVE, created_at)

        elif waste_type == "idle_sagemaker_endpoint":
            self._create_baseline_sagemaker_endpoint(
                account, region, created_at, tags, config.instance_type, None
            )

        elif waste_type == "forgotten_sagemaker_notebook":
            self._create_baseline_sagemaker_notebook(
                account, region, created_at, tags, config.instance_type
            )
        elif waste_type == "idle_public_ipv4":
            resource_id = self.create_public_ipv4_address(
                account_id=account.id, region=region, address_status="idle", tags=tags
            )
            resource = self.world.get_resource(resource_id)
            if resource is not None and isinstance(resource, PublicIPv4AddressResource):
                resource.created_at = created_at
                resource.vpc_state = VPCResourceState.AVAILABLE
                self.world.update_resource_state(resource_id, ResourceState.ACTIVE, created_at)

        else:
            raise ValueError(
                f"Baseline: unsupported waste type {waste_type!r}. This should "
                "have been rejected at scenario-load time by "
                "WastePattern.validate_type (scenario.py) -- if it wasn't, "
                "that validator's valid_types set and this dispatcher have "
                "drifted apart."
            )

    def _initialize_ground_truth_baseline_cost(self) -> None:
        """Prime the ground truth observer's cost state after baseline creation.

        Two things need priming, both because baseline resources are created
        under ``_suppress_notifications`` and so produce no ``on_state_change``
        the observer could learn from:

        - ``cost_delta_from_previous_hour`` at hour 0, so the first checkpoint
          shows delta=0 (steady state) instead of a massive positive delta from
          baseline creation. With an empty commitment ledger this is the plain
          on-demand total; with commitments the hour-0 baseline is the
          commitment-aware amortized total the observer will report, so both
          sides of the subtraction come from the same accounting model.
        - the observer's per-resource billed-cost ledger, so the first event
          touching a baseline resource measures from its actual current cost
          rather than from zero.

        A scenario with commitments but no ``baseline:`` block also reaches
        this method -- its commitments still need a seeded hour-0 baseline.
        """
        from curgen.observers.ground_truth import GroundTruthObserver

        sim_start = self.scenario.simulation.start_date
        for observer in self.observers:
            if isinstance(observer, GroundTruthObserver):
                observer.prime_baseline_costs()
                if observer.commitment_ledger.is_empty:
                    observer.previous_hour_cost = observer._calculate_total_expected_cost()
                else:
                    observer.prime_previous_hour_cost(sim_start)
                break

    def run(self) -> None:
        """Run the simulation for the configured duration.

        Advances the simulation hour by hour, notifying observers at each
        hour boundary. At the end, calls finalize() on all observers and
        generates the manifest file.
        """
        # Initialize baseline resources before simulation starts
        self._initialize_baseline()

        for observer in self.observers:
            observer.bind_billing_ledger(self._interval_ledger, self.scenario.simulation.start_date)
            observer.bind_anomaly_tracking(self._resource_origin, self._anomaly_event_stats)

        # Start the hour tick process (must start first for deterministic ordering)
        self.env.process(self._hour_tick_process())

        # Start the stochastic event process if timeline exists
        if self._stochastic_timeline:
            self.env.process(self._stochastic_process(self._stochastic_timeline))

        # Run the simulation for the total duration
        total_seconds = self.total_hours * SECONDS_PER_HOUR
        self.env.run(until=total_seconds)

        # Update final world state time
        self.world.current_time = self._get_simulation_time()

        sim_end_time = self.scenario.simulation.start_date + timedelta(hours=self.total_hours)
        self.close_billing_intervals(sim_end_time)

        # Finalize all observers
        for observer in self.observers:
            observer.finalize()

        # Generate manifest file (US-016)
        self._generate_manifest()


@functools.cache
def _accepts_demand_detail(observer_type: type[Observer]) -> bool:
    """Whether ``observer_type.on_demand_change`` accepts the ``detail`` argument.

    ``detail`` was added to :meth:`Observer.on_demand_change` after the hook shipped, so a
    third-party observer may still override it with ``(resource, timestamp)``. Checked once per
    observer class.

    Args:
        observer_type: The observer's class.

    Returns:
        ``True`` if the hook takes a third positional argument, a ``detail`` keyword, or
        ``*args``.
    """
    try:
        signature = inspect.signature(observer_type.on_demand_change)
    except (TypeError, ValueError):
        return True
    params = list(signature.parameters.values())
    if any(p.kind is inspect.Parameter.VAR_POSITIONAL for p in params):
        return True
    positional = [
        p
        for p in params
        if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    ]
    return len(positional) >= 4  # self, resource, timestamp, detail
