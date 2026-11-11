"""FluxDirector mixin: elasticache resource lifecycle methods.

Split out of the former monolithic director.py.
ElastiCacheDirectorMixin is mixed into curgen.director.core.FluxDirector alongside the
other per-service mixins; it inherits DirectorCoreMixin for the shared
attributes/helpers (self.world, self.pricing_loader, self._notify_state_change,
etc.) set up in FluxDirector.__init__.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import simpy

from curgen.models import (
    ElastiCacheResource,
    ElastiCacheState,
    ElastiCacheStateTransition,
    ResourceState,
)

if TYPE_CHECKING:
    from collections.abc import Generator

from curgen.director.core import DirectorCoreMixin

logger = logging.getLogger(__name__)


class ElastiCacheDirectorMixin(DirectorCoreMixin):
    # ========== ElastiCache Cluster Methods ==========

    def _generate_elasticache_cluster_id(self, base_name: str | None = None) -> str:
        """Generate a unique ElastiCache cluster ID.

        Args:
            base_name: Optional base name for the cluster.

        Returns:
            A unique cluster ID.
        """
        suffix = self.world.random.randbytes(4).hex()
        if base_name:
            return f"{base_name}-{suffix}"
        return f"cache-{suffix}"

    def _generate_elasticache_cluster_arn(
        self,
        cluster_id: str,
        account_id: str,
        region: str,
    ) -> str:
        """Generate an ARN for an ElastiCache cluster.

        Args:
            cluster_id: The cluster ID.
            account_id: The AWS account ID.
            region: The AWS region.

        Returns:
            The full cluster ARN.
        """
        return f"arn:aws:elasticache:{region}:{account_id}:cluster:{cluster_id}"

    def create_elasticache_cluster(
        self,
        cluster_id: str,
        engine: str,
        node_type: str,
        account_id: str,
        region: str,
        num_cache_nodes: int = 1,
        engine_version: str = "7.0",
        tags: dict[str, str] | None = None,
    ) -> str:
        """Create a new ElastiCache cluster.

        Creates a new ElastiCacheResource in CREATING state, adds it to the world state,
        notifies observers, and schedules the transition to AVAILABLE state.

        Args:
            cluster_id: Unique identifier for the cache cluster.
            engine: Cache engine type ('redis' or 'memcached').
            node_type: Instance type for cache nodes (e.g., 'cache.t3.micro').
            account_id: AWS account ID.
            region: AWS region.
            num_cache_nodes: Number of cache nodes (default 1).
            engine_version: Engine version (default '7.0' for Redis).
            tags: Optional tags.

        Returns:
            The resource ID (ARN) of the newly created cluster.
        """
        cluster_arn = self._generate_elasticache_cluster_arn(cluster_id, account_id, region)
        current_time = self._get_simulation_time()

        # Set default parameter group based on engine
        if engine == "redis":
            param_group = f"default.redis{engine_version.split('.')[0]}"
        else:
            param_group = f"default.memcached{engine_version.split('.')[0]}"

        resource = ElastiCacheResource(
            id=cluster_arn,
            resource_type="elasticache",
            account_id=account_id,
            region=region,
            state=ResourceState.CREATING,
            created_at=current_time,
            tags=tags or {},
            cluster_id=cluster_id,
            cluster_arn=cluster_arn,
            engine=engine,
            node_type=node_type,
            num_cache_nodes=num_cache_nodes,
            engine_version=engine_version,
            cache_parameter_group=param_group,
            elasticache_state=ElastiCacheState.CREATING,
        )

        resource.state_transitions.append(
            ElastiCacheStateTransition(state=ElastiCacheState.CREATING, timestamp=current_time)
        )

        self.world.add_resource(resource)
        self.total_resources_created += 1

        self._notify_state_change(
            resource, ResourceState.CREATING, ResourceState.CREATING, current_time
        )

        # ElastiCache cluster creation takes 5-10 minutes, simulate with 30-90 seconds
        delay_seconds = self.world.random.randint(30, 90)
        self.env.process(self._transition_elasticache_to_available(cluster_arn, delay_seconds))

        return cluster_arn

    def _transition_elasticache_to_available(
        self, resource_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to transition an ElastiCache cluster from CREATING to AVAILABLE."""
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, ElastiCacheResource):
            logger.warning(
                "Resource %s not found or wrong type for ElastiCache transition", resource_id
            )
            return

        if resource.elasticache_state != ElastiCacheState.CREATING:
            logger.debug(
                "Resource %s in unexpected state %s", resource_id, resource.elasticache_state
            )
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.elasticache_state = ElastiCacheState.AVAILABLE
        self.world.update_resource_state(resource.id, ResourceState.ACTIVE, current_time)
        resource.state_transitions.append(
            ElastiCacheStateTransition(state=ElastiCacheState.AVAILABLE, timestamp=current_time)
        )

        self._notify_state_change(resource, old_state, ResourceState.ACTIVE, current_time)

    def delete_elasticache_cluster(self, resource_id: str) -> bool:
        """Delete an ElastiCache cluster.

        Transitions the cluster from AVAILABLE to DELETING to DELETED states.
        Only AVAILABLE clusters can be deleted.

        Args:
            resource_id: The ID (ARN) of the cluster to delete.

        Returns:
            True if deletion was initiated, False otherwise.
        """
        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, ElastiCacheResource):
            logger.warning(
                "delete_elasticache_cluster: resource %s not found or not an ElastiCacheResource",
                resource_id,
            )
            return False

        if resource.elasticache_state != ElastiCacheState.AVAILABLE:
            logger.warning(
                "delete_elasticache_cluster: resource %s in state %s, expected AVAILABLE",
                resource_id,
                resource.elasticache_state,
            )
            return False

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.elasticache_state = ElastiCacheState.DELETING
        self.world.update_resource_state(resource.id, ResourceState.DELETING, current_time)
        resource.state_transitions.append(
            ElastiCacheStateTransition(state=ElastiCacheState.DELETING, timestamp=current_time)
        )
        self._notify_state_change(resource, old_state, ResourceState.DELETING, current_time)

        delay_seconds = self.world.random.randint(15, 45)
        self.env.process(self._transition_elasticache_to_deleted(resource_id, delay_seconds))

        return True

    def _transition_elasticache_to_deleted(
        self, resource_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to transition an ElastiCache cluster from DELETING to DELETED."""
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, ElastiCacheResource):
            logger.warning(
                "Resource %s not found or wrong type for ElastiCache transition", resource_id
            )
            return

        if resource.elasticache_state != ElastiCacheState.DELETING:
            logger.warning(
                "Resource %s in unexpected state %s", resource_id, resource.elasticache_state
            )
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.elasticache_state = ElastiCacheState.DELETED
        self.world.update_resource_state(resource.id, ResourceState.TERMINATED, current_time)
        resource.state_transitions.append(
            ElastiCacheStateTransition(state=ElastiCacheState.DELETED, timestamp=current_time)
        )

        self._notify_state_change(resource, old_state, ResourceState.TERMINATED, current_time)

    def modify_elasticache_cluster(
        self,
        resource_id: str,
        num_cache_nodes: int | None = None,
        node_type: str | None = None,
    ) -> bool:
        """Modify an ElastiCache cluster.

        Changes the number of nodes or node type for a cluster.
        The cluster must be in AVAILABLE state.

        Args:
            resource_id: The ID (ARN) of the cluster to modify.
            num_cache_nodes: New number of cache nodes (optional).
            node_type: New node type (optional).

        Returns:
            True if modification was initiated, False otherwise.
        """
        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, ElastiCacheResource):
            logger.warning(
                "modify_elasticache_cluster: resource %s not found or not an ElastiCacheResource",
                resource_id,
            )
            return False

        if resource.elasticache_state != ElastiCacheState.AVAILABLE:
            logger.warning(
                "modify_elasticache_cluster: resource %s in state %s, expected AVAILABLE",
                resource_id,
                resource.elasticache_state,
            )
            return False

        current_time = self._get_simulation_time()
        old_state = resource.state

        # Write the new priced attributes *before* notifying, so the update's
        # cost delta lands at the request rather than at completion. The update
        # window bills, and a checkpoint taken inside it must
        # agree with the deltas already emitted.
        if num_cache_nodes is not None:
            resource.num_cache_nodes = num_cache_nodes
        if node_type is not None:
            resource.node_type = node_type

        # Transition to MODIFYING
        resource.elasticache_state = ElastiCacheState.MODIFYING
        resource.state_transitions.append(
            ElastiCacheStateTransition(state=ElastiCacheState.MODIFYING, timestamp=current_time)
        )
        self._notify_state_change(resource, old_state, ResourceState.UPDATING, current_time)

        # Schedule transition back to AVAILABLE
        delay_seconds = self.world.random.randint(30, 60)
        self.env.process(self._transition_elasticache_modify_complete(resource_id, delay_seconds))

        return True

    def _transition_elasticache_modify_complete(
        self, resource_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to complete ElastiCache cluster modification."""
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, ElastiCacheResource):
            logger.warning(
                "Resource %s not found or wrong type for ElastiCache transition", resource_id
            )
            return

        if resource.elasticache_state != ElastiCacheState.MODIFYING:
            logger.warning(
                "Resource %s in unexpected state %s", resource_id, resource.elasticache_state
            )
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.elasticache_state = ElastiCacheState.AVAILABLE
        self.world.update_resource_state(resource.id, ResourceState.ACTIVE, current_time)
        resource.state_transitions.append(
            ElastiCacheStateTransition(state=ElastiCacheState.AVAILABLE, timestamp=current_time)
        )

        self._notify_state_change(resource, old_state, ResourceState.ACTIVE, current_time)
