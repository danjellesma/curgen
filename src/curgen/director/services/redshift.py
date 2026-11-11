"""FluxDirector mixin: redshift resource lifecycle methods.

Split out of the former monolithic director.py.
RedshiftDirectorMixin is mixed into curgen.director.core.FluxDirector alongside the
other per-service mixins; it inherits DirectorCoreMixin for the shared
attributes/helpers (self.world, self.pricing_loader, self._notify_state_change,
etc.) set up in FluxDirector.__init__.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import simpy

from curgen.models import (
    RedshiftResource,
    RedshiftState,
    RedshiftStateTransition,
    ResourceState,
)

if TYPE_CHECKING:
    from collections.abc import Generator

from curgen.director.core import DirectorCoreMixin

logger = logging.getLogger(__name__)


class RedshiftDirectorMixin(DirectorCoreMixin):
    # ========== Redshift Cluster Methods ==========

    def _generate_redshift_cluster_identifier(self, base_name: str | None = None) -> str:
        """Generate a unique Redshift cluster identifier.

        Args:
            base_name: Optional base name for the cluster.

        Returns:
            A unique cluster identifier.
        """
        suffix = self.world.random.randbytes(4).hex()
        if base_name:
            return f"{base_name}-{suffix}"
        return f"redshift-cluster-{suffix}"

    def _generate_redshift_cluster_arn(
        self,
        cluster_identifier: str,
        account_id: str,
        region: str,
    ) -> str:
        """Generate an ARN for a Redshift cluster.

        Args:
            cluster_identifier: The cluster identifier.
            account_id: The AWS account ID.
            region: The AWS region.

        Returns:
            The full cluster ARN.
        """
        return f"arn:aws:redshift:{region}:{account_id}:cluster:{cluster_identifier}"

    def create_redshift_cluster(
        self,
        cluster_identifier: str,
        node_type: str,
        number_of_nodes: int,
        account_id: str,
        region: str,
        tags: dict[str, str] | None = None,
        db_name: str = "dev",
        master_username: str = "admin",
        encrypted: bool = True,
        publicly_accessible: bool = False,
    ) -> str:
        """Create a new Redshift cluster.

        Creates a new RedshiftResource in CREATING state, adds it to the world state,
        notifies observers, and schedules the transition to AVAILABLE state.

        Args:
            cluster_identifier: Unique identifier for the cluster.
            node_type: Redshift node type (e.g., 'dc2.large', 'ra3.xlplus').
            number_of_nodes: Number of nodes in the cluster.
            account_id: AWS account ID for the cluster.
            region: AWS region for the cluster.
            tags: Optional tags to apply to the cluster.
            db_name: Default database name.
            master_username: Master user name.
            encrypted: Whether the cluster is encrypted.
            publicly_accessible: Whether the cluster is publicly accessible.

        Returns:
            The resource ID (ARN) of the newly created cluster.
        """
        cluster_arn = self._generate_redshift_cluster_arn(cluster_identifier, account_id, region)
        current_time = self._get_simulation_time()

        resource = RedshiftResource(
            id=cluster_arn,
            resource_type="redshift",
            account_id=account_id,
            region=region,
            state=ResourceState.CREATING,
            created_at=current_time,
            tags=tags or {},
            cluster_identifier=cluster_identifier,
            cluster_arn=cluster_arn,
            node_type=node_type,
            number_of_nodes=number_of_nodes,
            db_name=db_name,
            master_username=master_username,
            encrypted=encrypted,
            publicly_accessible=publicly_accessible,
            redshift_state=RedshiftState.CREATING,
        )

        resource.state_transitions.append(
            RedshiftStateTransition(state=RedshiftState.CREATING, timestamp=current_time)
        )

        self.world.add_resource(resource)
        self.total_resources_created += 1

        self._notify_state_change(
            resource, ResourceState.CREATING, ResourceState.CREATING, current_time
        )

        # Redshift cluster creation takes 10-20 minutes, simulate with 60-180 seconds
        delay_seconds = self.world.random.randint(60, 180)
        self.env.process(self._transition_redshift_to_available(cluster_arn, delay_seconds))

        return cluster_arn

    def _transition_redshift_to_available(
        self, resource_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to transition a Redshift cluster from CREATING to AVAILABLE."""
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, RedshiftResource):
            logger.warning(
                "Resource %s not found or wrong type for Redshift transition", resource_id
            )
            return

        if resource.redshift_state != RedshiftState.CREATING:
            logger.debug("Resource %s in unexpected state %s", resource_id, resource.redshift_state)
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.redshift_state = RedshiftState.AVAILABLE
        self.world.update_resource_state(resource.id, ResourceState.ACTIVE, current_time)
        resource.state_transitions.append(
            RedshiftStateTransition(state=RedshiftState.AVAILABLE, timestamp=current_time)
        )

        self._notify_state_change(resource, old_state, ResourceState.ACTIVE, current_time)

    def delete_redshift_cluster(self, resource_id: str) -> bool:
        """Delete a Redshift cluster.

        Transitions the cluster from AVAILABLE to DELETING to DELETED states.
        Only AVAILABLE or PAUSED clusters can be deleted.

        Args:
            resource_id: The ID (ARN) of the cluster to delete.

        Returns:
            True if deletion was initiated, False otherwise.
        """
        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, RedshiftResource):
            logger.warning(
                "delete_redshift_cluster: resource %s not found or not a RedshiftResource",
                resource_id,
            )
            return False

        if resource.redshift_state not in (RedshiftState.AVAILABLE, RedshiftState.PAUSED):
            logger.warning(
                "delete_redshift_cluster: resource %s in state %s, expected AVAILABLE or PAUSED",
                resource_id,
                resource.redshift_state,
            )
            return False

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.redshift_state = RedshiftState.DELETING
        self.world.update_resource_state(resource.id, ResourceState.DELETING, current_time)
        resource.state_transitions.append(
            RedshiftStateTransition(state=RedshiftState.DELETING, timestamp=current_time)
        )
        self._notify_state_change(resource, old_state, ResourceState.DELETING, current_time)

        delay_seconds = self.world.random.randint(30, 90)
        self.env.process(self._transition_redshift_to_deleted(resource_id, delay_seconds))

        return True

    def _transition_redshift_to_deleted(
        self, resource_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to transition a Redshift cluster from DELETING to DELETED."""
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, RedshiftResource):
            logger.warning(
                "Resource %s not found or wrong type for Redshift transition", resource_id
            )
            return

        if resource.redshift_state != RedshiftState.DELETING:
            logger.warning(
                "Resource %s in unexpected state %s", resource_id, resource.redshift_state
            )
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.redshift_state = RedshiftState.DELETED
        self.world.update_resource_state(resource.id, ResourceState.TERMINATED, current_time)
        resource.state_transitions.append(
            RedshiftStateTransition(state=RedshiftState.DELETED, timestamp=current_time)
        )

        self._notify_state_change(resource, old_state, ResourceState.TERMINATED, current_time)

    def pause_redshift_cluster(self, resource_id: str) -> bool:
        """Pause a Redshift cluster.

        Transitions the cluster from AVAILABLE to PAUSING to PAUSED states.
        Only AVAILABLE clusters can be paused.

        Args:
            resource_id: The ID (ARN) of the cluster to pause.

        Returns:
            True if pause was initiated, False otherwise.
        """
        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, RedshiftResource):
            logger.warning(
                "pause_redshift_cluster: resource %s not found or not a RedshiftResource",
                resource_id,
            )
            return False

        if resource.redshift_state != RedshiftState.AVAILABLE:
            logger.warning(
                "pause_redshift_cluster: resource %s in state %s, expected AVAILABLE",
                resource_id,
                resource.redshift_state,
            )
            return False

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.redshift_state = RedshiftState.PAUSING
        resource.state_transitions.append(
            RedshiftStateTransition(state=RedshiftState.PAUSING, timestamp=current_time)
        )
        self._notify_state_change(resource, old_state, ResourceState.STOPPING, current_time)

        delay_seconds = self.world.random.randint(60, 120)
        self.env.process(self._transition_redshift_to_paused(resource_id, delay_seconds))

        return True

    def _transition_redshift_to_paused(
        self, resource_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to transition a Redshift cluster from PAUSING to PAUSED."""
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, RedshiftResource):
            logger.warning(
                "Resource %s not found or wrong type for Redshift transition", resource_id
            )
            return

        if resource.redshift_state != RedshiftState.PAUSING:
            logger.warning(
                "Resource %s in unexpected state %s", resource_id, resource.redshift_state
            )
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.redshift_state = RedshiftState.PAUSED
        self.world.update_resource_state(resource.id, ResourceState.STOPPED, current_time)
        resource.state_transitions.append(
            RedshiftStateTransition(state=RedshiftState.PAUSED, timestamp=current_time)
        )

        self._notify_state_change(resource, old_state, ResourceState.STOPPED, current_time)

    def resume_redshift_cluster(self, resource_id: str) -> bool:
        """Resume a paused Redshift cluster.

        Transitions the cluster from PAUSED to RESUMING to AVAILABLE states.
        Only PAUSED clusters can be resumed.

        Args:
            resource_id: The ID (ARN) of the cluster to resume.

        Returns:
            True if resume was initiated, False otherwise.
        """
        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, RedshiftResource):
            logger.warning(
                "resume_redshift_cluster: resource %s not found or not a RedshiftResource",
                resource_id,
            )
            return False

        if resource.redshift_state != RedshiftState.PAUSED:
            logger.warning(
                "resume_redshift_cluster: resource %s in state %s, expected PAUSED",
                resource_id,
                resource.redshift_state,
            )
            return False

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.redshift_state = RedshiftState.RESUMING
        self.world.update_resource_state(resource.id, ResourceState.PENDING, current_time)
        resource.state_transitions.append(
            RedshiftStateTransition(state=RedshiftState.RESUMING, timestamp=current_time)
        )
        self._notify_state_change(resource, old_state, ResourceState.PENDING, current_time)

        delay_seconds = self.world.random.randint(60, 180)
        self.env.process(self._transition_redshift_resume_complete(resource_id, delay_seconds))

        return True

    def _transition_redshift_resume_complete(
        self, resource_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to complete Redshift cluster resume."""
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, RedshiftResource):
            logger.warning(
                "Resource %s not found or wrong type for Redshift transition", resource_id
            )
            return

        if resource.redshift_state != RedshiftState.RESUMING:
            logger.warning(
                "Resource %s in unexpected state %s", resource_id, resource.redshift_state
            )
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.redshift_state = RedshiftState.AVAILABLE
        self.world.update_resource_state(resource.id, ResourceState.ACTIVE, current_time)
        resource.state_transitions.append(
            RedshiftStateTransition(state=RedshiftState.AVAILABLE, timestamp=current_time)
        )

        self._notify_state_change(resource, old_state, ResourceState.ACTIVE, current_time)
