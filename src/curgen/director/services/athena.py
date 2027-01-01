"""FluxDirector mixin: Amazon Athena resource lifecycle methods.

A workgroup bills the data its SQL queries scan, and a capacity reservation bills its
data processing units (DPUs) for every hour it is active. AWS does not charge for data
scanned by queries that run on reserved capacity. CURGen does not link the two, so a
scenario that moves a workgroup onto a reservation lowers the workgroup's
``monthly_tb_scanned`` itself.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import simpy

from curgen.models import (
    ATHENA_MIN_RESERVED_DPUS,
    AthenaCapacityReservationResource,
    AthenaCapacityReservationState,
    AthenaCapacityReservationStateTransition,
    AthenaWorkgroupResource,
    AthenaWorkgroupState,
    AthenaWorkgroupStateTransition,
    ResourceState,
)

if TYPE_CHECKING:
    from collections.abc import Generator

from curgen.director.core import DirectorCoreMixin

logger = logging.getLogger(__name__)


class AthenaDirectorMixin(DirectorCoreMixin):
    # ========== Amazon Athena Methods ==========

    def _generate_athena_arn(self, kind: str, name: str, account_id: str, region: str) -> str:
        """Generate an ARN for an Athena resource.

        Args:
            kind: The ARN's resource kind, ``workgroup`` or ``capacity-reservation``.
            name: The resource name.
            account_id: The AWS account ID.
            region: The AWS region.

        Returns:
            The full ARN.
        """
        return f"arn:aws:athena:{region}:{account_id}:{kind}/{name}"

    def create_athena_workgroup(
        self,
        workgroup_name: str,
        account_id: str,
        region: str,
        monthly_tb_scanned: float = 1.0,
        tags: dict[str, str] | None = None,
    ) -> str:
        """Create a new Athena workgroup, billed for the data its queries scan.

        Args:
            workgroup_name: Name of the workgroup.
            account_id: AWS account ID.
            region: AWS region.
            monthly_tb_scanned: Terabytes its queries scan in a 730-hour month.
            tags: Optional resource tags.

        Returns:
            The resource ID (ARN) of the new workgroup.
        """
        arn = self._generate_athena_arn("workgroup", workgroup_name, account_id, region)
        current_time = self._get_simulation_time()
        resource = AthenaWorkgroupResource(
            id=arn,
            account_id=account_id,
            region=region,
            state=ResourceState.CREATING,
            created_at=current_time,
            tags=tags or {},
            workgroup_name=workgroup_name,
            workgroup_arn=arn,
            monthly_tb_scanned=monthly_tb_scanned,
        )
        resource.state_transitions.append(
            AthenaWorkgroupStateTransition(
                state=AthenaWorkgroupState.CREATING, timestamp=current_time
            )
        )
        self.world.add_resource(resource)
        self.total_resources_created += 1
        self._notify_state_change(
            resource, ResourceState.CREATING, ResourceState.CREATING, current_time
        )
        delay_seconds = self.world.random.randint(1, 5)
        self.env.process(
            self._finish_athena_workgroup_transition(
                resource.id,
                delay_seconds,
                AthenaWorkgroupState.CREATING,
                AthenaWorkgroupState.ACTIVE,
                ResourceState.ACTIVE,
            )
        )
        return resource.id

    def _finish_athena_workgroup_transition(
        self,
        resource_id: str,
        delay_seconds: int,
        expected: AthenaWorkgroupState,
        target: AthenaWorkgroupState,
        target_state: ResourceState,
    ) -> Generator[simpy.Event]:
        """SimPy process to move a workgroup from ``expected`` to ``target`` after a delay."""
        yield self.env.timeout(delay_seconds)
        resource = self.world.get_resource(resource_id)
        if (
            not isinstance(resource, AthenaWorkgroupResource)
            or resource.workgroup_state != expected
        ):
            logger.warning("Athena workgroup %s is no longer %s", resource_id, expected.value)
            return
        current_time = self._get_simulation_time()
        old_state = resource.state
        resource.workgroup_state = target
        self.world.update_resource_state(resource.id, target_state, current_time)
        resource.state_transitions.append(
            AthenaWorkgroupStateTransition(state=target, timestamp=current_time)
        )
        self._notify_state_change(resource, old_state, target_state, current_time)

    def _active_athena_workgroup(
        self, resource_id: str, caller: str
    ) -> AthenaWorkgroupResource | None:
        """Return the workgroup if it exists and is ACTIVE; otherwise log why not."""
        resource = self.world.get_resource(resource_id)
        if not isinstance(resource, AthenaWorkgroupResource):
            logger.warning("%s: %s is not an Athena workgroup", caller, resource_id)
            return None
        if resource.workgroup_state != AthenaWorkgroupState.ACTIVE:
            logger.warning(
                "%s: resource %s in state %s, expected ACTIVE",
                caller,
                resource_id,
                resource.workgroup_state,
            )
            return None
        return resource

    def update_athena_workgroup(
        self, resource_id: str, monthly_tb_scanned: float | None = None
    ) -> bool:
        """Change how much data an Athena workgroup's queries scan.

        Args:
            resource_id: The ID (ARN) of the workgroup to update.
            monthly_tb_scanned: New terabytes scanned in a 730-hour month.

        Returns:
            True if the update was applied, False otherwise (not found, wrong
            type, or not ACTIVE).
        """
        resource = self._active_athena_workgroup(resource_id, "update_athena_workgroup")
        if resource is None:
            return False
        current_time = self._get_simulation_time()
        if monthly_tb_scanned is not None:
            resource.monthly_tb_scanned = monthly_tb_scanned
            self._demand_rebase(resource, "monthly_tb_scanned")
        self._record_billing_change(resource, current_time)
        self._notify_state_change(
            resource, ResourceState.ACTIVE, ResourceState.ACTIVE, current_time
        )
        return True

    def delete_athena_workgroup(self, resource_id: str) -> bool:
        """Delete an Athena workgroup.

        Args:
            resource_id: The ID (ARN) of the workgroup to delete.

        Returns:
            True if deletion was initiated, False otherwise (not found, wrong
            type, or not ACTIVE).
        """
        resource = self._active_athena_workgroup(resource_id, "delete_athena_workgroup")
        if resource is None:
            return False
        current_time = self._get_simulation_time()
        old_state = resource.state
        resource.workgroup_state = AthenaWorkgroupState.DELETING
        self.world.update_resource_state(resource.id, ResourceState.DELETING, current_time)
        resource.state_transitions.append(
            AthenaWorkgroupStateTransition(
                state=AthenaWorkgroupState.DELETING, timestamp=current_time
            )
        )
        self._notify_state_change(resource, old_state, ResourceState.DELETING, current_time)
        delay_seconds = self.world.random.randint(1, 3)
        self.env.process(
            self._finish_athena_workgroup_transition(
                resource_id,
                delay_seconds,
                AthenaWorkgroupState.DELETING,
                AthenaWorkgroupState.DELETED,
                ResourceState.TERMINATED,
            )
        )
        return True

    def create_athena_capacity_reservation(
        self,
        reservation_name: str,
        account_id: str,
        region: str,
        dpus: int = ATHENA_MIN_RESERVED_DPUS,
        tags: dict[str, str] | None = None,
    ) -> str:
        """Create a new Athena capacity reservation, billed per DPU-hour while active.

        Args:
            reservation_name: Name of the capacity reservation.
            account_id: AWS account ID.
            region: AWS region.
            dpus: Data processing units to reserve, in a size AWS sells.
            tags: Optional resource tags.

        Returns:
            The resource ID (ARN) of the new reservation.
        """
        arn = self._generate_athena_arn(
            "capacity-reservation", reservation_name, account_id, region
        )
        current_time = self._get_simulation_time()
        resource = AthenaCapacityReservationResource(
            id=arn,
            account_id=account_id,
            region=region,
            state=ResourceState.CREATING,
            created_at=current_time,
            tags=tags or {},
            reservation_name=reservation_name,
            reservation_arn=arn,
            dpus=dpus,
        )
        resource.state_transitions.append(
            AthenaCapacityReservationStateTransition(
                state=AthenaCapacityReservationState.CREATING, timestamp=current_time
            )
        )
        self.world.add_resource(resource)
        self.total_resources_created += 1
        self._notify_state_change(
            resource, ResourceState.CREATING, ResourceState.CREATING, current_time
        )
        delay_seconds = self.world.random.randint(30, 120)
        self.env.process(
            self._finish_athena_capacity_reservation_transition(
                resource.id,
                delay_seconds,
                AthenaCapacityReservationState.CREATING,
                AthenaCapacityReservationState.ACTIVE,
                ResourceState.ACTIVE,
            )
        )
        return resource.id

    def _finish_athena_capacity_reservation_transition(
        self,
        resource_id: str,
        delay_seconds: int,
        expected: AthenaCapacityReservationState,
        target: AthenaCapacityReservationState,
        target_state: ResourceState,
    ) -> Generator[simpy.Event]:
        """SimPy process to move a reservation from ``expected`` to ``target`` after a delay."""
        yield self.env.timeout(delay_seconds)
        resource = self.world.get_resource(resource_id)
        if (
            not isinstance(resource, AthenaCapacityReservationResource)
            or resource.reservation_state != expected
        ):
            logger.warning(
                "Athena capacity reservation %s is no longer %s", resource_id, expected.value
            )
            return
        current_time = self._get_simulation_time()
        old_state = resource.state
        resource.reservation_state = target
        self.world.update_resource_state(resource.id, target_state, current_time)
        resource.state_transitions.append(
            AthenaCapacityReservationStateTransition(state=target, timestamp=current_time)
        )
        self._notify_state_change(resource, old_state, target_state, current_time)

    def _active_athena_capacity_reservation(
        self, resource_id: str, caller: str
    ) -> AthenaCapacityReservationResource | None:
        """Return the reservation if it exists and is ACTIVE; otherwise log why not."""
        resource = self.world.get_resource(resource_id)
        if not isinstance(resource, AthenaCapacityReservationResource):
            logger.warning("%s: %s is not an Athena capacity reservation", caller, resource_id)
            return None
        if resource.reservation_state != AthenaCapacityReservationState.ACTIVE:
            logger.warning(
                "%s: resource %s in state %s, expected ACTIVE",
                caller,
                resource_id,
                resource.reservation_state,
            )
            return None
        return resource

    def update_athena_capacity_reservation(self, resource_id: str, dpus: int | None = None) -> bool:
        """Change how many DPUs an Athena capacity reservation holds.

        Args:
            resource_id: The ID (ARN) of the reservation to update.
            dpus: New data processing unit count, in a size AWS sells.

        Returns:
            True if the update was applied, False otherwise (not found, wrong
            type, or not ACTIVE).
        """
        resource = self._active_athena_capacity_reservation(
            resource_id, "update_athena_capacity_reservation"
        )
        if resource is None:
            return False
        current_time = self._get_simulation_time()
        if dpus is not None:
            resource.dpus = dpus
        self._record_billing_change(resource, current_time)
        self._notify_state_change(
            resource, ResourceState.ACTIVE, ResourceState.ACTIVE, current_time
        )
        return True

    def delete_athena_capacity_reservation(self, resource_id: str) -> bool:
        """Delete an Athena capacity reservation, which stops its DPU charge.

        Args:
            resource_id: The ID (ARN) of the reservation to delete.

        Returns:
            True if deletion was initiated, False otherwise (not found, wrong
            type, or not ACTIVE).
        """
        resource = self._active_athena_capacity_reservation(
            resource_id, "delete_athena_capacity_reservation"
        )
        if resource is None:
            return False
        current_time = self._get_simulation_time()
        old_state = resource.state
        resource.reservation_state = AthenaCapacityReservationState.DELETING
        self.world.update_resource_state(resource.id, ResourceState.DELETING, current_time)
        resource.state_transitions.append(
            AthenaCapacityReservationStateTransition(
                state=AthenaCapacityReservationState.DELETING, timestamp=current_time
            )
        )
        self._notify_state_change(resource, old_state, ResourceState.DELETING, current_time)
        delay_seconds = self.world.random.randint(1, 5)
        self.env.process(
            self._finish_athena_capacity_reservation_transition(
                resource_id,
                delay_seconds,
                AthenaCapacityReservationState.DELETING,
                AthenaCapacityReservationState.DELETED,
                ResourceState.TERMINATED,
            )
        )
        return True
