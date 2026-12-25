"""FluxDirector mixin: opensearch resource lifecycle methods.

Split out of the former monolithic director.py.
OpenSearchDirectorMixin is mixed into curgen.director.core.FluxDirector alongside the
other per-service mixins; it inherits DirectorCoreMixin for the shared
attributes/helpers (self.world, self.pricing_loader, self._notify_state_change,
etc.) set up in FluxDirector.__init__.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import simpy

from curgen.models import (
    OpenSearchResource,
    OpenSearchState,
    OpenSearchStateTransition,
    ResourceState,
)

if TYPE_CHECKING:
    from collections.abc import Generator

from curgen.director.core import DirectorCoreMixin

logger = logging.getLogger(__name__)


class OpenSearchDirectorMixin(DirectorCoreMixin):
    # ========== OpenSearch Domain Methods ==========

    def _generate_opensearch_domain_name(self, base_name: str | None = None) -> str:
        """Generate a unique OpenSearch domain name.

        Args:
            base_name: Optional base name for the domain.

        Returns:
            A unique domain name.
        """
        suffix = self.world.random.randbytes(4).hex()
        if base_name:
            return f"{base_name}-{suffix}"
        return f"opensearch-{suffix}"

    def _generate_opensearch_domain_arn(
        self,
        domain_name: str,
        account_id: str,
        region: str,
    ) -> str:
        """Generate an ARN for an OpenSearch domain.

        Args:
            domain_name: The domain name.
            account_id: The AWS account ID.
            region: The AWS region.

        Returns:
            The full domain ARN.
        """
        return f"arn:aws:es:{region}:{account_id}:domain/{domain_name}"

    def create_opensearch_domain(
        self,
        domain_name: str,
        engine_version: str,
        instance_type: str,
        instance_count: int,
        account_id: str,
        region: str,
        tags: dict[str, str] | None = None,
        dedicated_master_enabled: bool = False,
        dedicated_master_type: str | None = None,
        dedicated_master_count: int = 0,
        ebs_enabled: bool = True,
        ebs_volume_type: str = "gp3",
        ebs_volume_size: int = 100,
        encryption_at_rest: bool = True,
        node_to_node_encryption: bool = True,
    ) -> str:
        """Create a new OpenSearch domain.

        Creates a new OpenSearchResource in CREATING state, adds it to the world state,
        notifies observers, and schedules the transition to ACTIVE state.

        Args:
            domain_name: Name of the OpenSearch domain.
            engine_version: OpenSearch engine version (e.g., 'OpenSearch_2.11').
            instance_type: Instance type for data nodes (e.g., 'm5.large.search').
            instance_count: Number of data node instances.
            account_id: AWS account ID for the domain.
            region: AWS region for the domain.
            tags: Optional tags to apply to the domain.
            dedicated_master_enabled: Whether dedicated master nodes are enabled.
            dedicated_master_type: Instance type for dedicated master nodes.
            dedicated_master_count: Number of dedicated master nodes.
            ebs_enabled: Whether EBS storage is enabled.
            ebs_volume_type: EBS volume type (gp3, gp2).
            ebs_volume_size: EBS volume size in GB per node.
            encryption_at_rest: Whether encryption at rest is enabled.
            node_to_node_encryption: Whether node-to-node encryption is enabled.

        Returns:
            The resource ID (ARN) of the newly created domain.
        """
        domain_arn = self._generate_opensearch_domain_arn(domain_name, account_id, region)
        current_time = self._get_simulation_time()

        resource = OpenSearchResource(
            id=domain_arn,
            resource_type="opensearch",
            account_id=account_id,
            region=region,
            state=ResourceState.CREATING,
            created_at=current_time,
            tags=tags or {},
            domain_name=domain_name,
            domain_arn=domain_arn,
            engine_version=engine_version,
            instance_type=instance_type,
            instance_count=instance_count,
            dedicated_master_enabled=dedicated_master_enabled,
            dedicated_master_type=dedicated_master_type,
            dedicated_master_count=dedicated_master_count,
            ebs_enabled=ebs_enabled,
            ebs_volume_type=ebs_volume_type,
            ebs_volume_size=ebs_volume_size,
            encryption_at_rest=encryption_at_rest,
            node_to_node_encryption=node_to_node_encryption,
            opensearch_state=OpenSearchState.CREATING,
        )

        resource.state_transitions.append(
            OpenSearchStateTransition(state=OpenSearchState.CREATING, timestamp=current_time)
        )

        self.world.add_resource(resource)
        self.total_resources_created += 1

        self._notify_state_change(
            resource, ResourceState.CREATING, ResourceState.CREATING, current_time
        )

        # OpenSearch domain creation takes 15-30 minutes, simulate with 60-180 seconds
        delay_seconds = self.world.random.randint(60, 180)
        self.env.process(self._transition_opensearch_to_active(resource.id, delay_seconds))

        return resource.id

    def _transition_opensearch_to_active(
        self, resource_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to transition an OpenSearch domain from CREATING to ACTIVE."""
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, OpenSearchResource):
            logger.warning(
                "Resource %s not found or wrong type for OpenSearch transition", resource_id
            )
            return

        if resource.opensearch_state != OpenSearchState.CREATING:
            logger.debug(
                "Resource %s in unexpected state %s", resource_id, resource.opensearch_state
            )
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.opensearch_state = OpenSearchState.ACTIVE
        self.world.update_resource_state(resource.id, ResourceState.ACTIVE, current_time)
        resource.state_transitions.append(
            OpenSearchStateTransition(state=OpenSearchState.ACTIVE, timestamp=current_time)
        )

        self._notify_state_change(resource, old_state, ResourceState.ACTIVE, current_time)

    def delete_opensearch_domain(self, resource_id: str) -> bool:
        """Delete an OpenSearch domain.

        Transitions the domain from ACTIVE to DELETING to DELETED states.
        Only ACTIVE domains can be deleted.

        Args:
            resource_id: The ID (ARN) of the domain to delete.

        Returns:
            True if deletion was initiated, False otherwise.
        """
        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, OpenSearchResource):
            logger.warning(
                "delete_opensearch_domain: resource %s not found or not an OpenSearchResource",
                resource_id,
            )
            return False

        if resource.opensearch_state != OpenSearchState.ACTIVE:
            logger.warning(
                "delete_opensearch_domain: resource %s in state %s, expected ACTIVE",
                resource_id,
                resource.opensearch_state,
            )
            return False

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.opensearch_state = OpenSearchState.DELETING
        self.world.update_resource_state(resource.id, ResourceState.DELETING, current_time)
        resource.state_transitions.append(
            OpenSearchStateTransition(state=OpenSearchState.DELETING, timestamp=current_time)
        )
        self._notify_state_change(resource, old_state, ResourceState.DELETING, current_time)

        delay_seconds = self.world.random.randint(30, 90)
        self.env.process(self._transition_opensearch_to_deleted(resource_id, delay_seconds))

        return True

    def _transition_opensearch_to_deleted(
        self, resource_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to transition an OpenSearch domain from DELETING to DELETED."""
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, OpenSearchResource):
            logger.warning(
                "Resource %s not found or wrong type for OpenSearch transition", resource_id
            )
            return

        if resource.opensearch_state != OpenSearchState.DELETING:
            logger.warning(
                "Resource %s in unexpected state %s", resource_id, resource.opensearch_state
            )
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.opensearch_state = OpenSearchState.DELETED
        self.world.update_resource_state(resource.id, ResourceState.TERMINATED, current_time)
        resource.state_transitions.append(
            OpenSearchStateTransition(state=OpenSearchState.DELETED, timestamp=current_time)
        )

        self._notify_state_change(resource, old_state, ResourceState.TERMINATED, current_time)

    def update_opensearch_domain(
        self,
        resource_id: str,
        instance_type: str | None = None,
        instance_count: int | None = None,
        ebs_volume_size: int | None = None,
        ebs_volume_type: str | None = None,
    ) -> bool:
        """Update an OpenSearch domain configuration.

        Changes the instance type, count, or EBS volume size/type for an existing
        domain. The domain must be in ACTIVE state.

        Args:
            resource_id: The ID (ARN) of the domain to update.
            instance_type: New instance type for data nodes (optional).
            instance_count: New number of data node instances (optional).
            ebs_volume_size: New EBS volume size in GB (optional).
            ebs_volume_type: New EBS volume type (optional).

        Returns:
            True if update was initiated, False otherwise.
        """
        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, OpenSearchResource):
            logger.warning(
                "update_opensearch_domain: resource %s not found or not an OpenSearchResource",
                resource_id,
            )
            return False

        if resource.opensearch_state != OpenSearchState.ACTIVE:
            logger.warning(
                "update_opensearch_domain: resource %s in state %s, expected ACTIVE",
                resource_id,
                resource.opensearch_state,
            )
            return False

        current_time = self._get_simulation_time()
        old_state = resource.state

        # Write the new priced attributes *before* notifying, so the update's
        # cost delta lands at the request rather than at completion. The update
        # window bills, and a checkpoint taken inside it must
        # agree with the deltas already emitted.
        if instance_type is not None:
            resource.instance_type = instance_type
        if instance_count is not None:
            resource.instance_count = instance_count
        if ebs_volume_size is not None:
            resource.ebs_volume_size = ebs_volume_size
        if ebs_volume_type is not None:
            resource.ebs_volume_type = ebs_volume_type

        # Transition to PROCESSING
        resource.opensearch_state = OpenSearchState.PROCESSING
        resource.state_transitions.append(
            OpenSearchStateTransition(state=OpenSearchState.PROCESSING, timestamp=current_time)
        )
        self._notify_state_change(resource, old_state, ResourceState.UPDATING, current_time)

        # Schedule transition back to ACTIVE
        delay_seconds = self.world.random.randint(30, 60)
        self.env.process(self._transition_opensearch_update_complete(resource_id, delay_seconds))

        return True

    def _transition_opensearch_update_complete(
        self, resource_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to transition an OpenSearch domain from PROCESSING to ACTIVE."""
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, OpenSearchResource):
            logger.warning(
                "Resource %s not found or wrong type for OpenSearch transition", resource_id
            )
            return

        if resource.opensearch_state != OpenSearchState.PROCESSING:
            logger.warning(
                "Resource %s in unexpected state %s", resource_id, resource.opensearch_state
            )
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.opensearch_state = OpenSearchState.ACTIVE
        self.world.update_resource_state(resource.id, ResourceState.ACTIVE, current_time)
        resource.state_transitions.append(
            OpenSearchStateTransition(state=OpenSearchState.ACTIVE, timestamp=current_time)
        )

        self._notify_state_change(resource, old_state, ResourceState.ACTIVE, current_time)
