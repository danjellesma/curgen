"""FluxDirector mixin: EC2 On-Demand Capacity Reservations.

A reservation holds capacity for one instance type and platform in one Availability
Zone. Every reservation here is open, so a running On-Demand instance with the same
attributes in the same account fills one automatically, and gives the capacity back
when it stops or terminates.

AWS does not say which reservation an instance fills when several match, or which
waiting instance takes capacity that comes free. Here the earliest reservation fills
first, and the instance launched first takes a free place.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import datetime

from curgen.director.core import DirectorCoreMixin
from curgen.models import CapacityReservationResource, EC2Resource, Resource, ResourceState
from curgen.zones import resolve_availability_zone

logger = logging.getLogger(__name__)

#: What an instance and a reservation must share: account, region, Availability Zone,
#: instance type and operating system. Tenancy is always Shared.
CapacityPool = tuple[str, str, str | None, str, str]


def _instance_pool(instance: EC2Resource) -> CapacityPool | None:
    """Return the pool an instance can fill, or ``None`` if it cannot use reservations."""
    if instance.purchase_option != "on_demand" or instance.tenancy != "Shared":
        return None
    return _pool(instance)


def _pool(resource: EC2Resource | CapacityReservationResource) -> CapacityPool:
    return (
        resource.account_id,
        resource.region,
        resolve_availability_zone(resource.aws_id, resource.region, resource.availability_zone),
        resource.instance_type,
        resource.operating_system,
    )


class CapacityReservationDirectorMixin(DirectorCoreMixin):
    """Create, resize and cancel capacity reservations, and match instances to them."""

    def create_capacity_reservation(
        self,
        instance_type: str,
        account_id: str,
        region: str,
        instance_count: int = 1,
        operating_system: str = "Linux",
        tenancy: str = "Shared",
        availability_zone: str | None = None,
        tags: dict[str, str] | None = None,
    ) -> str:
        """Create an open capacity reservation, active and billed at once.

        Matching instances that are already running start to fill it immediately, as on
        AWS.

        Args:
            instance_type: The EC2 instance type to reserve.
            account_id: AWS account that owns the reservation.
            region: AWS region of the reservation.
            instance_count: How many instances to reserve.
            operating_system: The platform to reserve (Linux, Windows, RHEL, SUSE).
            tenancy: The tenancy to reserve. Only ``Shared`` is modelled.
            availability_zone: The zone to reserve in. ``None`` takes the zone pinned by
                the event, or one derived from the ID.
            tags: Optional tags to apply to the reservation.

        Returns:
            The resource ID (ARN) of the new reservation.

        Raises:
            ValueError: If ``tenancy`` is not ``Shared``.
        """
        if tenancy != "Shared":
            raise ValueError(f"Only Shared tenancy capacity reservations are modelled: {tenancy!r}")
        reservation_id = f"cr-{self.world.random.randbytes(9).hex()[:17]}"
        current_time = self._get_simulation_time()
        reservation = CapacityReservationResource(
            id=f"arn:aws:ec2:{region}:{account_id}:capacity-reservation/{reservation_id}",
            account_id=account_id,
            region=region,
            state=ResourceState.ACTIVE,
            created_at=current_time,
            tags=tags or {},
            availability_zone=availability_zone,
            capacity_reservation_id=reservation_id,
            instance_type=instance_type,
            operating_system=operating_system,
            instance_count=instance_count,
        )
        self.world.add_resource(reservation)
        self.total_resources_created += 1
        pool = _pool(reservation)
        self._capacity_pools.setdefault(pool, []).append(reservation.id)
        # Baseline instances are still starting while the baseline is built; they are
        # matched together once it is complete (see settle_baseline_capacity).
        changed = [] if self._suppress_notifications else self._fill_capacity(pool)
        self._notify_state_change(
            reservation, ResourceState.PENDING, ResourceState.ACTIVE, current_time
        )
        self._notify_capacity_changes(changed, reservation, current_time)
        return reservation.id

    def modify_capacity_reservation(
        self, resource_id: str, instance_count: int | None = None
    ) -> bool:
        """Change how many instances an active reservation holds.

        A larger reservation takes in matching running instances. One reduced below the
        capacity in use releases the most recently launched instances, which keep running
        at the On-Demand rate.

        Args:
            resource_id: The ID (ARN) of the reservation.
            instance_count: The new number of instances. ``None`` changes nothing.

        Returns:
            True if the reservation is active, False otherwise.
        """
        reservation = self._active_reservation(resource_id, "modify_capacity_reservation")
        if reservation is None:
            return False
        if instance_count is None or instance_count == reservation.instance_count:
            return True
        current_time = self._get_simulation_time()
        reservation.instance_count = instance_count
        excess = reservation.used_count - instance_count
        changed: list[Resource] = []
        if excess > 0:
            occupants = self._capacity_occupants(reservation)
            changed.extend(self._release_capacity(occupants[-excess:]))
        changed.extend(self._fill_capacity(_pool(reservation)))
        self._notify_state_change(
            reservation, ResourceState.ACTIVE, ResourceState.ACTIVE, current_time
        )
        self._notify_capacity_changes(changed, reservation, current_time)
        return True

    def cancel_capacity_reservation(self, resource_id: str) -> bool:
        """Cancel an active reservation. Its instances keep running at the On-Demand rate.

        Args:
            resource_id: The ID (ARN) of the reservation.

        Returns:
            True if the reservation was cancelled, False if it was not active.
        """
        reservation = self._active_reservation(resource_id, "cancel_capacity_reservation")
        if reservation is None:
            return False
        current_time = self._get_simulation_time()
        pool = _pool(reservation)
        self._capacity_pools[pool].remove(reservation.id)
        changed = self._release_capacity(self._capacity_occupants(reservation))
        changed.extend(self._fill_capacity(pool))
        self.world.update_resource_state(reservation.id, ResourceState.TERMINATED, current_time)
        self._notify_state_change(
            reservation, ResourceState.ACTIVE, ResourceState.TERMINATED, current_time
        )
        self._notify_capacity_changes(changed, reservation, current_time)
        return True

    def settle_baseline_capacity(self) -> None:
        """Match the baseline's running instances to its reservations, once both exist."""
        for pool in self._capacity_pools:
            self._fill_capacity(pool)

    def _settle_instance_capacity(self, instance: EC2Resource) -> list[Resource]:
        """Give a running instance its reserved capacity, or take back a stopped one's.

        Args:
            instance: The instance whose state changed.

        Returns:
            Every resource this changed: the instance, its reservation, and the
            instances that took the capacity it freed.
        """
        running = instance.state == ResourceState.RUNNING
        if running == (instance.capacity_reservation_arn is not None):
            return []
        pool = _instance_pool(instance)
        if pool is None or pool not in self._capacity_pools:
            return []
        if running:
            return self._fill_capacity(pool, [instance])
        return [*self._release_capacity([instance]), *self._fill_capacity(pool)]

    def _active_reservation(
        self, resource_id: str, action: str
    ) -> CapacityReservationResource | None:
        """Return an active reservation, or log why ``action`` cannot apply to it."""
        resource = self.world.get_resource(resource_id)
        if not isinstance(resource, CapacityReservationResource):
            logger.warning("%s: %s is not a capacity reservation", action, resource_id)
            return None
        if resource.state != ResourceState.ACTIVE:
            logger.warning("%s: %s is %s, expected active", action, resource_id, resource.state)
            return None
        return resource

    def _capacity_occupants(self, reservation: CapacityReservationResource) -> list[EC2Resource]:
        """Return the instances filling a reservation, earliest launch first."""
        return sorted(
            (
                resource
                for resource in self.world.resources.values()
                if isinstance(resource, EC2Resource)
                and resource.capacity_reservation_arn == reservation.id
            ),
            key=lambda instance: (instance.launch_time, instance.id),
        )

    def _release_capacity(self, instances: Sequence[EC2Resource]) -> list[Resource]:
        """Take instances out of their reservations. Returns every resource changed."""
        changed: list[Resource] = []
        for instance in instances:
            reservation = self.world.get_resource(instance.capacity_reservation_arn or "")
            instance.capacity_reservation_arn = None
            changed.append(instance)
            if isinstance(reservation, CapacityReservationResource):
                reservation.used_count -= 1
                changed.append(reservation)
        return changed

    def _fill_capacity(
        self, pool: CapacityPool, waiting: Sequence[EC2Resource] | None = None
    ) -> list[Resource]:
        """Put waiting instances into a pool's free capacity.

        Args:
            pool: The pool to fill.
            waiting: The instances to place. ``None`` finds every running instance that
                matches and fills no reservation, earliest launch first.

        Returns:
            Every resource changed.
        """
        open_reservations = [
            reservation
            for reservation_id in self._capacity_pools.get(pool, ())
            if isinstance(
                reservation := self.world.get_resource(reservation_id),
                CapacityReservationResource,
            )
            and reservation.used_count < reservation.instance_count
        ]
        if not open_reservations:
            return []
        if waiting is None:
            waiting = sorted(
                (
                    resource
                    for resource in self.world.resources.values()
                    if isinstance(resource, EC2Resource)
                    and resource.state == ResourceState.RUNNING
                    and resource.capacity_reservation_arn is None
                    and _instance_pool(resource) == pool
                ),
                key=lambda instance: (instance.launch_time, instance.id),
            )
        changed: list[Resource] = []
        queue = iter(waiting)
        for reservation in open_reservations:
            while reservation.used_count < reservation.instance_count:
                instance = next(queue, None)
                if instance is None:
                    return changed
                instance.capacity_reservation_arn = reservation.id
                reservation.used_count += 1
                changed.extend((instance, reservation))
        return changed

    def _notify_capacity_changes(
        self, changed: Sequence[Resource], trigger: Resource, timestamp: datetime
    ) -> None:
        """Record and announce the resources a change of ``trigger`` moved.

        Args:
            changed: The resources whose reserved capacity changed. ``trigger`` itself is
                skipped, because its own notification covers it.
            trigger: The instance or reservation whose change moved them.
            timestamp: When the change occurred.
        """
        if self._suppress_notifications:
            return
        others = {resource.id: resource for resource in changed if resource is not trigger}
        # Capacity handed straight to another instance leaves the reservation's bill as it
        # was, so only resources whose billing interval split are announced.
        moved = [
            resource
            for resource in others.values()
            if self._interval_ledger.record_change(resource, timestamp) is not None
        ]
        for resource in moved:
            for observer in self.observers:
                observer.on_capacity_reservation_change(resource, timestamp, trigger)
