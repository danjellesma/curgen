"""FluxDirector mixin: ebs resource lifecycle methods.

Split out of the former monolithic director.py.
EBSDirectorMixin is mixed into curgen.director.core.FluxDirector alongside the
other per-service mixins; it inherits DirectorCoreMixin for the shared
attributes/helpers (self.world, self.pricing_loader, self._notify_state_change,
etc.) set up in FluxDirector.__init__.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import simpy

from curgen.models import (
    EBSResource,
    EBSState,
    EBSStateTransition,
    EBSVolumeType,
    EC2Resource,
    ResourceState,
)

if TYPE_CHECKING:
    from collections.abc import Generator

from curgen.director.core import DirectorCoreMixin

logger = logging.getLogger(__name__)


class EBSDirectorMixin(DirectorCoreMixin):
    def _generate_volume_id(self) -> str:
        """Generate a unique EBS volume ID.

        Uses the seeded random generator to ensure deterministic IDs.

        Returns:
            A unique volume ID in the format vol-{17 hex chars}.
        """
        return f"vol-{self.world.random.randbytes(9).hex()[:17]}"

    # =========================================================================
    # EBS Volume Management
    # =========================================================================

    def create_volume(
        self,
        volume_type: EBSVolumeType,
        size_gb: int,
        account_id: str,
        region: str,
        tags: dict[str, str] | None = None,
        iops: int | None = None,
        throughput: int | None = None,
    ) -> str:
        """Create a new EBS volume.

        Creates a new EBSResource in CREATING state, adds it to the world state,
        notifies observers, and schedules the transition to AVAILABLE state.

        Args:
            volume_type: EBS volume type (gp3, gp2, io1, io2, st1, sc1).
            size_gb: Volume size in gigabytes.
            account_id: AWS account ID for the volume.
            region: AWS region for the volume.
            tags: Optional tags to apply to the volume.
            iops: Optional provisioned IOPS (for gp3/io1/io2).
            throughput: Optional provisioned throughput in MB/s (for gp3).

        Returns:
            The volume ID of the newly created volume.
        """
        volume_id = self._generate_volume_id()
        current_time = self._get_simulation_time()

        # Create the volume in CREATING state
        # EBS volumes use a separate state enum but we still need a ResourceState
        # for the base Resource class. We use PENDING to indicate non-terminated.
        resource = EBSResource(
            id=volume_id,
            resource_type="ebs",
            account_id=account_id,
            region=region,
            state=ResourceState.PENDING,  # Base state for tracking
            created_at=current_time,
            tags=tags or {},
            volume_type=volume_type,
            size_gb=size_gb,
            iops=iops,
            throughput=throughput,
            ebs_state=EBSState.CREATING,
        )

        # Add initial state transition
        resource.state_transitions.append(
            EBSStateTransition(state=EBSState.CREATING, timestamp=current_time)
        )

        # Add to world state
        self.world.add_resource(resource)

        # Track resource creation
        self.total_resources_created += 1

        # Notify observers of the creation (using ResourceState for compatibility)
        self._notify_state_change(
            resource, ResourceState.PENDING, ResourceState.PENDING, current_time
        )

        # Schedule transition to AVAILABLE (5-30 seconds delay for EBS)
        delay_seconds = self.world.random.randint(5, 30)
        self.env.process(self._transition_ebs_to_available(volume_id, delay_seconds))

        return volume_id

    def _transition_ebs_to_available(
        self, volume_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to transition a volume from CREATING to AVAILABLE.

        Args:
            volume_id: The ID of the volume to transition.
            delay_seconds: Delay in seconds before transition.

        Yields:
            SimPy timeout events.
        """
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(volume_id)
        if resource is None:
            logger.warning("Resource %s not found during transition", volume_id)
            return

        if not isinstance(resource, EBSResource):
            logger.warning("Resource %s is not a EBSResource", volume_id)
            return

        if resource.ebs_state != EBSState.CREATING:
            logger.debug("Resource %s in unexpected state %s", volume_id, resource.ebs_state)
            return

        current_time = self._get_simulation_time()

        # Update EBS state
        resource.ebs_state = EBSState.AVAILABLE
        resource.state_transitions.append(
            EBSStateTransition(state=EBSState.AVAILABLE, timestamp=current_time)
        )

        # Update base state to RUNNING to indicate it's active/billable
        old_state = resource.state
        self.world.update_resource_state(resource.id, ResourceState.RUNNING, current_time)
        self._notify_state_change(resource, old_state, ResourceState.RUNNING, current_time)

    def delete_volume(self, volume_id: str) -> bool:
        """Delete an EBS volume.

        Transitions the volume through DELETING to DELETED state.
        Only AVAILABLE (unattached) volumes can be deleted.

        Args:
            volume_id: The ID of the volume to delete.

        Returns:
            True if deletion was initiated, False if the volume
            cannot be deleted (not found, attached, or already deleted).
        """
        resource = self.world.get_resource(volume_id)
        if resource is None:
            logger.warning("delete_volume: resource %s not found", volume_id)
            return False

        if not isinstance(resource, EBSResource):
            logger.warning(
                "delete_volume: resource %s is %s, expected EBSResource",
                volume_id,
                type(resource).__name__,
            )
            return False

        if resource.ebs_state not in (EBSState.AVAILABLE,):
            logger.warning(
                "delete_volume: resource %s in state %s, expected AVAILABLE",
                volume_id,
                resource.ebs_state,
            )
            return False

        current_time = self._get_simulation_time()
        old_state = resource.state
        self._mark_source_volume_deleted(volume_id)

        # Transition to DELETING
        resource.ebs_state = EBSState.DELETING
        resource.state_transitions.append(
            EBSStateTransition(state=EBSState.DELETING, timestamp=current_time)
        )

        # Notify observers (using STOPPING to indicate deletion in progress)
        self.world.update_resource_state(resource.id, ResourceState.STOPPING, current_time)
        self._notify_state_change(resource, old_state, ResourceState.STOPPING, current_time)

        # Schedule transition to DELETED (5-15 seconds delay)
        delay_seconds = self.world.random.randint(5, 15)
        self.env.process(self._transition_ebs_to_deleted(volume_id, delay_seconds))

        return True

    def _transition_ebs_to_deleted(
        self, volume_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to transition a volume from DELETING to DELETED.

        Args:
            volume_id: The ID of the volume to transition.
            delay_seconds: Delay in seconds before transition.

        Yields:
            SimPy timeout events.
        """
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(volume_id)
        if resource is None:
            logger.warning("Resource %s not found during transition", volume_id)
            return

        if not isinstance(resource, EBSResource):
            logger.warning("Resource %s is not a EBSResource", volume_id)
            return

        if resource.ebs_state != EBSState.DELETING:
            logger.warning("Resource %s in unexpected state %s", volume_id, resource.ebs_state)
            return

        current_time = self._get_simulation_time()

        # Update EBS state
        resource.ebs_state = EBSState.DELETED
        resource.state_transitions.append(
            EBSStateTransition(state=EBSState.DELETED, timestamp=current_time)
        )

        # Update base state to TERMINATED
        old_state = resource.state
        self.world.update_resource_state(resource.id, ResourceState.TERMINATED, current_time)
        self._notify_state_change(resource, old_state, ResourceState.TERMINATED, current_time)

    def attach_volume(self, volume_id: str, instance_id: str) -> bool:
        """Attach an EBS volume to an EC2 instance.

        Transitions the volume from AVAILABLE to IN_USE state.

        Args:
            volume_id: The ID of the volume to attach.
            instance_id: The ID of the instance to attach to.

        Returns:
            True if attachment was initiated, False if the volume
            cannot be attached (not found, not available, or instance not found or terminated).
        """
        resource = self.world.get_resource(volume_id)
        if resource is None:
            logger.warning("attach_volume: volume %s not found", volume_id)
            return False

        if not isinstance(resource, EBSResource):
            logger.warning(
                "attach_volume: resource %s is %s, expected EBSResource",
                volume_id,
                type(resource).__name__,
            )
            return False

        if resource.ebs_state != EBSState.AVAILABLE:
            logger.warning(
                "attach_volume: volume %s in state %s, expected AVAILABLE",
                volume_id,
                resource.ebs_state,
            )
            return False

        # Verify instance exists
        instance = self.world.get_resource(instance_id)
        if instance is None:
            logger.warning("attach_volume: instance %s not found", instance_id)
            return False

        if not isinstance(instance, EC2Resource):
            logger.warning(
                "attach_volume: instance %s is %s, expected EC2Resource",
                instance_id,
                type(instance).__name__,
            )
            return False

        if instance.state == ResourceState.TERMINATED:
            logger.warning("attach_volume: instance %s is terminated", instance_id)
            return False

        current_time = self._get_simulation_time()

        # Update volume state
        resource.ebs_state = EBSState.IN_USE
        resource.attached_instance_id = instance_id
        self._attached_volumes.setdefault(instance_id, []).append(volume_id)
        resource.state_transitions.append(
            EBSStateTransition(state=EBSState.IN_USE, timestamp=current_time)
        )

        # Notify observers
        self._notify_state_change(
            resource, ResourceState.RUNNING, ResourceState.RUNNING, current_time
        )

        return True

    def detach_volume(self, volume_id: str) -> bool:
        """Detach an EBS volume from an EC2 instance.

        Transitions the volume from IN_USE to AVAILABLE state.

        Args:
            volume_id: The ID of the volume to detach.

        Returns:
            True if detachment was initiated, False if the volume
            cannot be detached (not found or not attached).
        """
        resource = self.world.get_resource(volume_id)
        if resource is None:
            logger.warning("detach_volume: resource %s not found", volume_id)
            return False

        if not isinstance(resource, EBSResource):
            logger.warning(
                "detach_volume: resource %s is %s, expected EBSResource",
                volume_id,
                type(resource).__name__,
            )
            return False

        if resource.ebs_state != EBSState.IN_USE:
            logger.warning(
                "detach_volume: resource %s in state %s, expected IN_USE",
                volume_id,
                resource.ebs_state,
            )
            return False

        current_time = self._get_simulation_time()

        # Update volume state
        resource.ebs_state = EBSState.AVAILABLE
        if resource.attached_instance_id is not None:
            self._attached_volumes[resource.attached_instance_id].remove(volume_id)
        resource.attached_instance_id = None
        resource.state_transitions.append(
            EBSStateTransition(state=EBSState.AVAILABLE, timestamp=current_time)
        )

        # Notify observers
        self._notify_state_change(
            resource, ResourceState.RUNNING, ResourceState.RUNNING, current_time
        )

        return True

    def _detach_volumes_from(self, instance_id: str) -> None:
        """Detach every volume of an instance that has terminated.

        The volumes stay, unattached and still billed, until something deletes them. Each
        detachment carries the cause of the termination.

        Args:
            instance_id: The ID of the terminated instance.
        """
        with self._change_cause(self.world.change_cause(instance_id)):
            for volume_id in list(self._attached_volumes.get(instance_id, ())):
                self.detach_volume(volume_id)
        self._attached_volumes.pop(instance_id, None)

    def modify_volume(
        self,
        volume_id: str,
        new_size_gb: int | None = None,
        new_iops: int | None = None,
        new_throughput: int | None = None,
    ) -> bool:
        """Modify an EBS volume's size, IOPS, or throughput.

        Updates the specified attributes on the volume and notifies observers
        of the change. Only volumes in RUNNING state with an EBS state of
        AVAILABLE or IN_USE can be modified.

        Args:
            volume_id: The ID of the volume to modify.
            new_size_gb: Optional new volume size in gigabytes.
            new_iops: Optional new provisioned IOPS.
            new_throughput: Optional new provisioned throughput in MB/s.

        Returns:
            True if the volume was modified, False if the volume
            cannot be modified (not found, wrong type, or invalid state).
        """
        resource = self.world.get_resource(volume_id)
        if resource is None:
            logger.warning("modify_volume: resource %s not found", volume_id)
            return False

        if not isinstance(resource, EBSResource):
            logger.warning(
                "modify_volume: resource %s is %s, expected EBSResource",
                volume_id,
                type(resource).__name__,
            )
            return False

        if resource.state != ResourceState.RUNNING:
            logger.warning(
                "modify_volume: resource %s in state %s, expected RUNNING",
                volume_id,
                resource.state,
            )
            return False

        if resource.ebs_state not in (EBSState.AVAILABLE, EBSState.IN_USE):
            logger.warning(
                "modify_volume: resource %s in ebs_state %s, expected AVAILABLE or IN_USE",
                volume_id,
                resource.ebs_state,
            )
            return False

        current_time = self._get_simulation_time()

        # Update volume attributes
        if new_size_gb is not None:
            resource.size_gb = new_size_gb
        if new_iops is not None:
            resource.iops = new_iops
        if new_throughput is not None:
            resource.throughput = new_throughput
        self._record_billing_change(resource, current_time)

        # Notify observers of the modification
        self._notify_state_change(
            resource, ResourceState.RUNNING, ResourceState.RUNNING, current_time
        )

        return True
