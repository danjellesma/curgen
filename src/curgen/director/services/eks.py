"""FluxDirector mixin: eks resource lifecycle methods.

Split out of the former monolithic director.py.
EKSDirectorMixin is mixed into curgen.director.core.FluxDirector alongside the
other per-service mixins; it inherits DirectorCoreMixin for the shared
attributes/helpers (self.world, self.pricing_loader, self._notify_state_change,
etc.) set up in FluxDirector.__init__.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import simpy

from curgen.models import (
    EKSClusterResource,
    EKSClusterState,
    EKSClusterStateTransition,
    EKSNodeGroupResource,
    EKSNodeGroupState,
    EKSNodeGroupStateTransition,
    ResourceState,
)

if TYPE_CHECKING:
    from collections.abc import Generator

from curgen.director.core import DirectorCoreMixin

logger = logging.getLogger(__name__)


class EKSDirectorMixin(DirectorCoreMixin):
    # ========== EKS Cluster Methods ==========

    def _generate_eks_cluster_name(self, base_name: str | None = None) -> str:
        """Generate a unique EKS cluster name.

        Args:
            base_name: Optional base name for the cluster.

        Returns:
            A unique cluster name.
        """
        suffix = self.world.random.randbytes(4).hex()
        if base_name:
            return f"{base_name}-{suffix}"
        return f"eks-cluster-{suffix}"

    def _generate_eks_cluster_arn(
        self,
        cluster_name: str,
        account_id: str,
        region: str,
    ) -> str:
        """Generate an ARN for an EKS cluster.

        Args:
            cluster_name: The cluster name.
            account_id: The AWS account ID.
            region: The AWS region.

        Returns:
            The full cluster ARN.
        """
        return f"arn:aws:eks:{region}:{account_id}:cluster/{cluster_name}"

    def _generate_eks_endpoint(self, cluster_name: str, region: str) -> str:  # noqa: ARG002 - endpoint format does not include the cluster name
        """Generate an endpoint URL for an EKS cluster.

        Args:
            cluster_name: The cluster name.
            region: The AWS region.

        Returns:
            The Kubernetes API server endpoint URL.
        """
        endpoint_id = self.world.random.randbytes(16).hex()[:32]
        return f"https://{endpoint_id}.gr7.{region}.eks.amazonaws.com"

    def create_eks_cluster(
        self,
        cluster_name: str,
        kubernetes_version: str,
        account_id: str,
        region: str,
        tags: dict[str, str] | None = None,
        extended_support: bool = False,
    ) -> str:
        """Create a new EKS cluster.

        Creates a new EKSClusterResource in CREATING state, adds it to the world state,
        notifies observers, and schedules the transition to ACTIVE state.

        Args:
            cluster_name: Name of the EKS cluster.
            kubernetes_version: Kubernetes version (e.g., '1.29').
            account_id: AWS account ID for the cluster.
            region: AWS region for the cluster.
            tags: Optional tags to apply to the cluster.
            extended_support: Whether the cluster bills the extended-support surcharge.

        Returns:
            The resource ID of the newly created cluster.
        """
        cluster_arn = self._generate_eks_cluster_arn(cluster_name, account_id, region)
        endpoint = self._generate_eks_endpoint(cluster_name, region)
        role_arn = f"arn:aws:iam::{account_id}:role/eks-cluster-role"
        current_time = self._get_simulation_time()

        resource = EKSClusterResource(
            id=cluster_arn,
            resource_type="eks_cluster",
            account_id=account_id,
            region=region,
            state=ResourceState.CREATING,
            created_at=current_time,
            tags=tags or {},
            cluster_name=cluster_name,
            cluster_arn=cluster_arn,
            kubernetes_version=kubernetes_version,
            endpoint=endpoint,
            role_arn=role_arn,
            eks_state=EKSClusterState.CREATING,
            extended_support=extended_support,
        )

        resource.state_transitions.append(
            EKSClusterStateTransition(state=EKSClusterState.CREATING, timestamp=current_time)
        )

        self.world.add_resource(resource)
        self.total_resources_created += 1

        self._notify_state_change(
            resource, ResourceState.CREATING, ResourceState.CREATING, current_time
        )

        # EKS cluster creation takes 10-15 minutes, simulate with 60-180 seconds
        delay_seconds = self.world.random.randint(60, 180)
        self.env.process(self._transition_eks_cluster_to_active(resource.id, delay_seconds))

        return resource.id

    def _transition_eks_cluster_to_active(
        self, resource_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to transition an EKS cluster from CREATING to ACTIVE."""
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, EKSClusterResource):
            logger.warning(
                "Resource %s not found or wrong type for EKSCluster transition", resource_id
            )
            return

        if resource.eks_state != EKSClusterState.CREATING:
            logger.debug("Resource %s in unexpected state %s", resource_id, resource.eks_state)
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.eks_state = EKSClusterState.ACTIVE
        self.world.update_resource_state(resource.id, ResourceState.ACTIVE, current_time)
        resource.state_transitions.append(
            EKSClusterStateTransition(state=EKSClusterState.ACTIVE, timestamp=current_time)
        )

        self._notify_state_change(resource, old_state, ResourceState.ACTIVE, current_time)

    def delete_eks_cluster(self, resource_id: str) -> bool:
        """Delete an EKS cluster.

        Transitions the cluster from ACTIVE to DELETING to TERMINATED states.
        Only ACTIVE clusters whose node groups are all deleted, or being deleted,
        can be deleted.

        Args:
            resource_id: The ID (ARN) of the cluster to delete.

        Returns:
            True if deletion was initiated, False otherwise.
        """
        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, EKSClusterResource):
            logger.warning(
                "delete_eks_cluster: resource %s not found or not an EKSClusterResource",
                resource_id,
            )
            return False

        if resource.eks_state != EKSClusterState.ACTIVE:
            logger.warning(
                "delete_eks_cluster: resource %s in state %s, expected ACTIVE",
                resource_id,
                resource.eks_state,
            )
            return False

        node_groups = [
            node_group.nodegroup_name
            for node_group in self.world.resources.values()
            if isinstance(node_group, EKSNodeGroupResource)
            and node_group.cluster_name == resource.cluster_name
            and node_group.account_id == resource.account_id
            and node_group.region == resource.region
            and node_group.nodegroup_state != EKSNodeGroupState.DELETING
        ]
        if node_groups:
            logger.warning(
                "delete_eks_cluster: cluster %s still has node groups: %s",
                resource.cluster_name,
                ", ".join(node_groups),
            )
            return False

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.eks_state = EKSClusterState.DELETING
        self.world.update_resource_state(resource.id, ResourceState.DELETING, current_time)
        resource.state_transitions.append(
            EKSClusterStateTransition(state=EKSClusterState.DELETING, timestamp=current_time)
        )
        self._notify_state_change(resource, old_state, ResourceState.DELETING, current_time)

        delay_seconds = self.world.random.randint(30, 90)
        self.env.process(self._transition_eks_cluster_to_terminated(resource_id, delay_seconds))

        return True

    def _transition_eks_cluster_to_terminated(
        self, resource_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to transition an EKS cluster from DELETING to TERMINATED."""
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, EKSClusterResource):
            logger.warning(
                "Resource %s not found or wrong type for EKSCluster transition", resource_id
            )
            return

        if resource.eks_state != EKSClusterState.DELETING:
            logger.warning("Resource %s in unexpected state %s", resource_id, resource.eks_state)
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        self.world.update_resource_state(resource.id, ResourceState.TERMINATED, current_time)
        resource.state_transitions.append(
            EKSClusterStateTransition(state=EKSClusterState.DELETING, timestamp=current_time)
        )

        self._notify_state_change(resource, old_state, ResourceState.TERMINATED, current_time)

    def update_eks_cluster_extended_support(
        self,
        resource_id: str,
        extended_support: bool | None = None,
    ) -> bool:
        """Set an EKS cluster's extended-support billing state.

        Represents a cluster version falling outside standard support: the
        cluster hour keeps billing, and AWS adds a separate
        ``AmazonEKS-Hours:extendedSupport`` surcharge on top of it. EKS has no
        UPDATING state for a billing attribute, so this mutates synchronously
        (mirrors NAT Gateway's ``update_nat_gateway``).

        Args:
            resource_id: The ID (ARN) of the cluster to update.
            extended_support: Whether the extended-support surcharge should bill.

        Returns:
            True if the update was applied, False otherwise.
        """
        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, EKSClusterResource):
            logger.warning(
                "update_eks_cluster_extended_support: resource %s not found or not an "
                "EKSClusterResource",
                resource_id,
            )
            return False

        if resource.eks_state != EKSClusterState.ACTIVE:
            logger.warning(
                "update_eks_cluster_extended_support: resource %s in state %s, expected ACTIVE",
                resource_id,
                resource.eks_state,
            )
            return False

        if extended_support is None:
            logger.warning(
                "update_eks_cluster_extended_support: resource %s has nothing to update "
                "(no extended_support given)",
                resource_id,
            )
            return False

        current_time = self._get_simulation_time()

        resource.extended_support = extended_support
        self._record_billing_change(resource, current_time)

        # Same-state "transition" purely to notify the ground-truth observer
        # of the attribute change (no state enum change to drive here).
        self._notify_state_change(
            resource, ResourceState.ACTIVE, ResourceState.ACTIVE, current_time
        )

        return True

    # ========== EKS Node Group Methods ==========

    def _generate_eks_nodegroup_name(self, base_name: str | None = None) -> str:
        """Generate a unique EKS node group name."""
        suffix = self.world.random.randbytes(4).hex()
        if base_name:
            return f"{base_name}-{suffix}"
        return f"nodegroup-{suffix}"

    def _generate_eks_nodegroup_arn(
        self,
        cluster_name: str,
        nodegroup_name: str,
        account_id: str,
        region: str,
    ) -> str:
        """Generate an ARN for an EKS node group."""
        nodegroup_id = self.world.random.randbytes(8).hex()[:16]
        return f"arn:aws:eks:{region}:{account_id}:nodegroup/{cluster_name}/{nodegroup_name}/{nodegroup_id}"

    def create_eks_nodegroup(
        self,
        cluster_name: str,
        nodegroup_name: str,
        instance_types: list[str],
        desired_size: int,
        min_size: int,
        max_size: int,
        disk_size: int,
        account_id: str,
        region: str,
        tags: dict[str, str] | None = None,
        ami_type: str = "AL2_x86_64",
    ) -> str:
        """Create a new EKS node group.

        Args:
            cluster_name: Name of the parent EKS cluster.
            nodegroup_name: Name of the node group.
            instance_types: List of EC2 instance types.
            desired_size: Desired number of nodes.
            min_size: Minimum number of nodes.
            max_size: Maximum number of nodes.
            disk_size: Node disk size in GB.
            account_id: AWS account ID.
            region: AWS region.
            tags: Optional tags.
            ami_type: AMI type for the node group.

        Returns:
            The resource ID (ARN) of the newly created node group.
        """
        nodegroup_arn = self._generate_eks_nodegroup_arn(
            cluster_name, nodegroup_name, account_id, region
        )
        node_role_arn = f"arn:aws:iam::{account_id}:role/eks-node-role"
        current_time = self._get_simulation_time()

        resource = EKSNodeGroupResource(
            id=nodegroup_arn,
            resource_type="eks_nodegroup",
            account_id=account_id,
            region=region,
            state=ResourceState.CREATING,
            created_at=current_time,
            tags=tags or {},
            nodegroup_name=nodegroup_name,
            nodegroup_arn=nodegroup_arn,
            cluster_name=cluster_name,
            instance_types=instance_types,
            desired_size=desired_size,
            min_size=min_size,
            max_size=max_size,
            disk_size=disk_size,
            ami_type=ami_type,
            node_role_arn=node_role_arn,
            nodegroup_state=EKSNodeGroupState.CREATING,
        )

        resource.state_transitions.append(
            EKSNodeGroupStateTransition(state=EKSNodeGroupState.CREATING, timestamp=current_time)
        )

        self.world.add_resource(resource)
        self.total_resources_created += 1

        self._notify_state_change(
            resource, ResourceState.CREATING, ResourceState.CREATING, current_time
        )

        delay_seconds = self.world.random.randint(60, 180)
        self.env.process(self._transition_eks_nodegroup_to_active(nodegroup_arn, delay_seconds))

        return nodegroup_arn

    def _transition_eks_nodegroup_to_active(
        self, resource_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to transition an EKS node group from CREATING to ACTIVE."""
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, EKSNodeGroupResource):
            logger.warning(
                "Resource %s not found or wrong type for EKSNodeGroup transition", resource_id
            )
            return

        if resource.nodegroup_state != EKSNodeGroupState.CREATING:
            logger.debug(
                "Resource %s in unexpected state %s", resource_id, resource.nodegroup_state
            )
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.nodegroup_state = EKSNodeGroupState.ACTIVE
        self.world.update_resource_state(resource.id, ResourceState.ACTIVE, current_time)
        resource.state_transitions.append(
            EKSNodeGroupStateTransition(state=EKSNodeGroupState.ACTIVE, timestamp=current_time)
        )

        self._notify_state_change(resource, old_state, ResourceState.ACTIVE, current_time)

    def delete_eks_nodegroup(self, resource_id: str) -> bool:
        """Delete an EKS node group."""
        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, EKSNodeGroupResource):
            logger.warning(
                "delete_eks_nodegroup: resource %s not found or not an EKSNodeGroupResource",
                resource_id,
            )
            return False

        if resource.nodegroup_state != EKSNodeGroupState.ACTIVE:
            logger.warning(
                "delete_eks_nodegroup: resource %s in state %s, expected ACTIVE",
                resource_id,
                resource.nodegroup_state,
            )
            return False

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.nodegroup_state = EKSNodeGroupState.DELETING
        self.world.update_resource_state(resource.id, ResourceState.DELETING, current_time)
        resource.state_transitions.append(
            EKSNodeGroupStateTransition(state=EKSNodeGroupState.DELETING, timestamp=current_time)
        )
        self._notify_state_change(resource, old_state, ResourceState.DELETING, current_time)

        delay_seconds = self.world.random.randint(30, 90)
        self.env.process(self._transition_eks_nodegroup_to_terminated(resource_id, delay_seconds))

        return True

    def _transition_eks_nodegroup_to_terminated(
        self, resource_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to transition an EKS node group to TERMINATED."""
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, EKSNodeGroupResource):
            logger.warning(
                "Resource %s not found or wrong type for EKSNodeGroup transition", resource_id
            )
            return

        if resource.nodegroup_state != EKSNodeGroupState.DELETING:
            logger.warning(
                "Resource %s in unexpected state %s", resource_id, resource.nodegroup_state
            )
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        self.world.update_resource_state(resource.id, ResourceState.TERMINATED, current_time)
        self._notify_state_change(resource, old_state, ResourceState.TERMINATED, current_time)

    def scale_eks_nodegroup(
        self,
        resource_id: str,
        desired_size: int | None = None,
        min_size: int | None = None,
        max_size: int | None = None,
    ) -> bool:
        """Scale an EKS node group."""
        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, EKSNodeGroupResource):
            logger.warning(
                "scale_eks_nodegroup: resource %s not found or not an EKSNodeGroupResource",
                resource_id,
            )
            return False

        if resource.nodegroup_state != EKSNodeGroupState.ACTIVE:
            logger.warning(
                "scale_eks_nodegroup: resource %s in state %s, expected ACTIVE",
                resource_id,
                resource.nodegroup_state,
            )
            return False

        current_time = self._get_simulation_time()
        old_state = resource.state

        # Write the new priced attributes *before* notifying, so the update's
        # cost delta lands at the request rather than at completion. The update
        # window bills, and a checkpoint taken inside it must
        # agree with the deltas already emitted.
        if desired_size is not None:
            resource.desired_size = desired_size
        if min_size is not None:
            resource.min_size = min_size
        if max_size is not None:
            resource.max_size = max_size
        if desired_size is not None:
            self._demand_rebase(resource, "desired_size")

        resource.nodegroup_state = EKSNodeGroupState.UPDATING
        resource.state_transitions.append(
            EKSNodeGroupStateTransition(state=EKSNodeGroupState.UPDATING, timestamp=current_time)
        )
        self._notify_state_change(resource, old_state, ResourceState.UPDATING, current_time)

        delay_seconds = self.world.random.randint(30, 60)
        self.env.process(self._transition_eks_nodegroup_update_complete(resource_id, delay_seconds))

        return True

    def _transition_eks_nodegroup_update_complete(
        self, resource_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to complete EKS node group update."""
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, EKSNodeGroupResource):
            logger.warning(
                "Resource %s not found or wrong type for EKSNodeGroup transition", resource_id
            )
            return

        if resource.nodegroup_state != EKSNodeGroupState.UPDATING:
            logger.warning(
                "Resource %s in unexpected state %s", resource_id, resource.nodegroup_state
            )
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.nodegroup_state = EKSNodeGroupState.ACTIVE
        self.world.update_resource_state(resource.id, ResourceState.ACTIVE, current_time)
        resource.state_transitions.append(
            EKSNodeGroupStateTransition(state=EKSNodeGroupState.ACTIVE, timestamp=current_time)
        )

        self._notify_state_change(resource, old_state, ResourceState.ACTIVE, current_time)
