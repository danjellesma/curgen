"""Abstract base class for CURGen observers.

Observers subscribe to World State changes and export data in various formats.
Each observer implements the Observer pattern, receiving notifications about
state changes and time boundaries from the FluxDirector.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from curgen.models import Resource, ResourceState
from curgen.world import WorldState

if TYPE_CHECKING:
    from curgen.billing_interval import IntervalLedger
    from curgen.commitments.models import Commitment


@dataclass(frozen=True, slots=True)
class DemandChangeDetail:
    """What the demand process changed on one resource.

    Carried by :meth:`Observer.on_demand_change` so an observer that prices resources itself
    can distinguish ordinary demand variation from a real change in capacity or configuration.
    The demand process owns the attributes in :attr:`attributes` on that resource; the baseline
    is the value the attribute would carry without the demand curve (the declared value, or the
    value a scripted ``update_*`` last set), and the value is what the curve just wrote.

    Attributes:
        factor: The elastic multiplier applied for the demand block. For a damped attribute
            (capacity that autoscales less than the load it serves) this is the damped
            multiplier actually applied. For a storage-only resource it is the cumulative
            growth against the baseline, i.e. ``value / baseline`` (``1.0`` when the baseline
            is zero).
        attributes: ``{attribute_name: (baseline, value)}`` for every metered attribute the
            demand process owns on this resource.
    """

    factor: float
    attributes: Mapping[str, tuple[float, float]]


class Observer(ABC):
    """Abstract base class for all CURGen observers.

    Observers are read-only plugins that subscribe to World State changes
    and export data in specific formats (CUR, ground truth, etc.).

    Attributes:
        output_dir: Directory where output files will be written.
        world_state: Reference to the shared WorldState container.
    """

    def __init__(self, output_dir: Path, world_state: WorldState) -> None:
        """Initialize the observer.

        Args:
            output_dir: Directory where output files will be written.
            world_state: Reference to the shared WorldState container.
        """
        self.output_dir = output_dir
        self.world_state = world_state

    @abstractmethod
    def on_state_change(
        self,
        resource: Resource,
        old_state: ResourceState,
        new_state: ResourceState,
        timestamp: datetime,
    ) -> None:
        """Handle a resource state change event.

        Called by the FluxDirector whenever a resource transitions between states.
        Implementations should record/export the state change as appropriate for
        their output format.

        Args:
            resource: The resource that changed state.
            old_state: The previous state of the resource.
            new_state: The new state of the resource.
            timestamp: The simulation time when the change occurred.
        """
        ...

    @abstractmethod
    def on_hour_boundary(
        self,
        hour: int,
        timestamp: datetime,
    ) -> None:
        """Handle an hour boundary event.

        Called by the FluxDirector at each hour boundary during simulation.
        Implementations may use this to generate periodic snapshots or
        accumulate hourly metrics.

        Args:
            hour: The hour of day (0-23) that just completed.
            timestamp: The simulation time at the hour boundary.
        """
        ...

    @abstractmethod
    def on_tag_change(
        self,
        resource: Resource,
        old_tags: dict[str, str],
        new_tags: dict[str, str],
        timestamp: datetime,
    ) -> None:
        """Handle a resource tag change event.

        Called by the FluxDirector whenever a resource's tags are modified.
        Implementations should record/export the tag change as appropriate for
        their output format.

        Args:
            resource: The resource whose tags changed.
            old_tags: The previous tags of the resource.
            new_tags: The new tags of the resource.
            timestamp: The simulation time when the change occurred.
        """
        ...

    def bind_billing_ledger(  # noqa: B027 - optional hook, no-op by default
        self,
        interval_ledger: IntervalLedger,
        simulation_start: datetime,
    ) -> None:
        """Receive the director's billing interval ledger before the run starts.

        The ledger is still empty of closed intervals here; read it at finalize.

        Args:
            interval_ledger: The ledger every bill renderer expands.
            simulation_start: The first instant of the simulation window.
        """

    def bind_anomaly_tracking(  # noqa: B027 - optional hook, no-op by default
        self,
        resource_origin: Mapping[str, int | None],
        event_stats: Mapping[int, Mapping[str, int]],
    ) -> None:
        """Receive the director's live anomaly attribution maps before the run starts.

        Args:
            resource_origin: ``resource_id -> anomaly index`` of the scripted event that last
                touched the resource, or ``None`` when no anomaly did.
            event_stats: Event counters per anomaly index.
        """

    def on_demand_change(  # noqa: B027, ARG002 - optional hook, no-op by default
        self,
        resource: Resource,
        timestamp: datetime,
        detail: DemandChangeDetail | None = None,
    ) -> None:
        """Handle a demand-driven re-pricing of a resource's metered attributes.

        Called by the FluxDirector when the demand process (see
        :mod:`curgen.director.demand`) changed a resource's metered attributes without changing
        its state. CUR 2.0 and FOCUS need nothing here -- they render from the interval ledger,
        which the same notification already split at ``timestamp`` -- but an observer that
        prices resources itself should treat it like a re-pricing state change. The default is
        a no-op, so observers that do not model demand need not implement it and existing
        subclasses, including third-party and test ones, keep working unchanged.

        Args:
            resource: The resource whose metered attributes were repriced.
            timestamp: The simulation time of the demand block boundary.
            detail: The multiplier and per-attribute baseline/value pairs behind the
                re-pricing, or ``None`` for a caller that does not have them.
        """
        ...

    def on_spot_price_change(  # noqa: B027, ARG002 - optional hook, no-op by default
        self,
        resource: Resource,
        timestamp: datetime,
    ) -> None:
        """Handle a daily EC2 Spot price re-pricing.

        Called by the FluxDirector when a Spot instance's UTC-day multiplier
        changes without any state change. CUR 2.0 and FOCUS render from the
        interval ledger, which the same notification already split; ground
        truth records a ``state_change`` with cause ``spot_price``.

        Args:
            resource: The Spot EC2 instance whose price was re-set.
            timestamp: The simulation time of the UTC day boundary.
        """
        ...

    def on_demand_rebase(  # noqa: B027, ARG002 - optional hook, no-op by default
        self,
        resource: Resource,
        attribute_names: Sequence[str],
    ) -> None:
        """Handle a scripted update explicitly writing demand-owned attributes.

        Called by the FluxDirector immediately after a scripted ``update_*`` handler writes the
        metered attributes it owns, even when the value equals what the demand process last
        wrote. Observers that track demand baselines can adopt the current value as the new
        baseline here. The default is a no-op, so observers that do not model demand need not
        implement it and existing subclasses, including third-party and test ones, keep
        working unchanged. No state-change event is emitted by the director for this hook; the
        handler's normal notification still follows.

        Args:
            resource: The resource whose metered attributes were written.
            attribute_names: The demand-owned attributes the update explicitly supplied.
        """
        ...

    def on_commitment_event(  # noqa: B027, ARG002 - optional hook, no-op by default
        self,
        event_type: str,
        commitment: Commitment,
        timestamp: datetime,
    ) -> None:
        """Handle a commitment being purchased, exchanged or ended.

        Called by the FluxDirector when a Reserved Instance or Savings Plan is
        purchased or expires, and once per exchange with the reservation it
        returned. The default is a no-op: observers that do not
        model commitments need not implement it, so existing subclasses --
        including third-party and test ones -- keep working unchanged.

        Args:
            event_type: ``"commitment_purchase"``, ``"commitment_exchange"`` or
                ``"commitment_expiration"``.
            commitment: The commitment that changed.
            timestamp: The simulation time when the event occurred.
        """
        ...

    @abstractmethod
    def finalize(self) -> None:
        """Finalize and flush all output data.

        Called at the end of the simulation to ensure all buffered data
        is written to disk. Implementations should close any open files
        and perform final cleanup.
        """
        ...

    def on_capacity_reservation_change(  # noqa: B027 - optional hook, no-op by default
        self,
        resource: Resource,
        timestamp: datetime,
        trigger: Resource,
    ) -> None:
        """Handle a change in reserved EC2 capacity caused by another resource.

        Called after ``trigger``'s own notification: a reservation when an instance
        starts or stops filling it, and an instance that was moved in or out of a
        reservation by someone else's change. The resource's state is unchanged. CUR 2.0
        and FOCUS render from the interval ledger, which is already split.

        Args:
            resource: The reservation or instance that changed.
            timestamp: The simulation time of the change.
            trigger: The instance or reservation whose change caused it.
        """
        ...
