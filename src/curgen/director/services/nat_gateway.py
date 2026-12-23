"""FluxDirector mixin: nat_gateway resource lifecycle methods.

Split out of the former monolithic director.py.
NATGatewayDirectorMixin is mixed into curgen.director.core.FluxDirector alongside the
other per-service mixins; it inherits DirectorCoreMixin for the shared
attributes/helpers (self.world, self.pricing_loader, self._notify_state_change,
etc.) set up in FluxDirector.__init__.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Literal

import simpy

from curgen.models import (
    NATGatewayResource,
    NATGatewayState,
    NATGatewayStateTransition,
    ResourceState,
)

if TYPE_CHECKING:
    from collections.abc import Generator

from curgen.director.core import DirectorCoreMixin

logger = logging.getLogger(__name__)


class NATGatewayDirectorMixin(DirectorCoreMixin):
    # ========== NAT Gateway Methods ==========

    def _generate_nat_gateway_id(self) -> str:
        """Generate a unique NAT Gateway ID.

        Uses the seeded random generator to ensure deterministic IDs.

        Returns:
            A unique NAT Gateway ID in the format nat-{17 hex chars}.
        """
        return f"nat-{self.world.random.randbytes(9).hex()[:17]}"

    def _generate_nat_gateway_arn(
        self,
        nat_gateway_id: str,
        account_id: str,
        region: str,
    ) -> str:
        """Generate an ARN for a NAT Gateway.

        Args:
            nat_gateway_id: The NAT Gateway ID.
            account_id: The AWS account ID.
            region: The AWS region.

        Returns:
            The full NAT Gateway ARN.
        """
        return f"arn:aws:ec2:{region}:{account_id}:natgateway/{nat_gateway_id}"

    def _generate_vpc_id(self) -> str:
        """Generate a unique VPC ID.

        Returns:
            A unique VPC ID in the format vpc-{17 hex chars}.
        """
        return f"vpc-{self.world.random.randbytes(9).hex()[:17]}"

    def _generate_subnet_id(self) -> str:
        """Generate a unique subnet ID.

        Returns:
            A unique subnet ID in the format subnet-{17 hex chars}.
        """
        return f"subnet-{self.world.random.randbytes(9).hex()[:17]}"

    def _generate_eip_allocation_id(self) -> str:
        """Generate a unique Elastic IP allocation ID.

        Returns:
            A unique allocation ID in the format eipalloc-{17 hex chars}.
        """
        return f"eipalloc-{self.world.random.randbytes(9).hex()[:17]}"

    def create_nat_gateway(
        self,
        account_id: str,
        region: str,
        vpc_id: str | None = None,
        subnet_id: str | None = None,
        connectivity_type: Literal["public", "private"] = "public",
        tags: dict[str, str] | None = None,
        data_transfer_gb: float = 0.0,
        allocation_id: str | None = None,
    ) -> str:
        """Create a new NAT Gateway.

        Creates a new NATGatewayResource in PENDING state, adds it to the world state,
        notifies observers, and schedules the transition to AVAILABLE state.

        Args:
            account_id: AWS account ID for the NAT Gateway.
            region: AWS region for the NAT Gateway.
            vpc_id: VPC ID (generated if not provided).
            subnet_id: Subnet ID (generated if not provided).
            connectivity_type: Connectivity type ('public' or 'private').
            tags: Optional tags to apply to the NAT Gateway.
            data_transfer_gb: Initial monthly data processed in GB for cost calculation.
            allocation_id: Elastic IP allocation ID for a public NAT Gateway
                (generated if not provided).

        Returns:
            The resource ID of the newly created NAT Gateway.
        """
        nat_gateway_id = self._generate_nat_gateway_id()
        nat_gateway_arn = self._generate_nat_gateway_arn(nat_gateway_id, account_id, region)
        current_time = self._get_simulation_time()

        # Generate VPC and subnet IDs if not provided
        actual_vpc_id = vpc_id or self._generate_vpc_id()
        actual_subnet_id = subnet_id or self._generate_subnet_id()

        # Generate EIP allocation ID for public NAT Gateways
        elastic_ip_allocation_id = None
        if connectivity_type == "public":
            elastic_ip_allocation_id = (
                allocation_id if allocation_id is not None else self._generate_eip_allocation_id()
            )

        resource = NATGatewayResource(
            id=nat_gateway_arn,
            resource_type="natgateway",
            account_id=account_id,
            region=region,
            state=ResourceState.PENDING,
            created_at=current_time,
            tags=tags or {},
            nat_gateway_id=nat_gateway_id,
            nat_gateway_arn=nat_gateway_arn,
            vpc_id=actual_vpc_id,
            subnet_id=actual_subnet_id,
            connectivity_type=connectivity_type,
            elastic_ip_allocation_id=elastic_ip_allocation_id,
            data_processed_gb=data_transfer_gb,
            nat_state=NATGatewayState.PENDING,
        )

        resource.state_transitions.append(
            NATGatewayStateTransition(state=NATGatewayState.PENDING, timestamp=current_time)
        )

        self.world.add_resource(resource)
        self.total_resources_created += 1

        self._notify_state_change(
            resource, ResourceState.PENDING, ResourceState.PENDING, current_time
        )

        # NAT Gateway takes 1-3 minutes to become available, simulate with 30-90 seconds
        delay_seconds = self.world.random.randint(30, 90)
        self.env.process(self._transition_natgateway_to_available(nat_gateway_arn, delay_seconds))

        return nat_gateway_arn

    def _transition_natgateway_to_available(
        self, resource_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to transition a NAT Gateway from PENDING to AVAILABLE."""
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, NATGatewayResource):
            logger.warning(
                "Resource %s not found or wrong type for NATGateway transition", resource_id
            )
            return

        if resource.nat_state != NATGatewayState.PENDING:
            logger.debug("Resource %s in unexpected state %s", resource_id, resource.nat_state)
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.nat_state = NATGatewayState.AVAILABLE
        self.world.update_resource_state(resource.id, ResourceState.ACTIVE, current_time)
        resource.state_transitions.append(
            NATGatewayStateTransition(state=NATGatewayState.AVAILABLE, timestamp=current_time)
        )

        self._notify_state_change(resource, old_state, ResourceState.ACTIVE, current_time)

    def delete_nat_gateway(self, resource_id: str) -> bool:
        """Delete a NAT Gateway.

        Transitions the NAT Gateway from AVAILABLE to DELETING to DELETED states.
        Only AVAILABLE NAT Gateways can be deleted.

        Args:
            resource_id: The ID (ARN) of the NAT Gateway to delete.

        Returns:
            True if deletion was initiated, False otherwise.
        """
        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, NATGatewayResource):
            logger.warning(
                "delete_nat_gateway: resource %s not found or not a NATGatewayResource", resource_id
            )
            return False

        if resource.nat_state != NATGatewayState.AVAILABLE:
            logger.warning(
                "delete_nat_gateway: resource %s in state %s, expected AVAILABLE",
                resource_id,
                resource.nat_state,
            )
            return False

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.nat_state = NATGatewayState.DELETING
        self.world.update_resource_state(resource.id, ResourceState.DELETING, current_time)
        resource.state_transitions.append(
            NATGatewayStateTransition(state=NATGatewayState.DELETING, timestamp=current_time)
        )
        self._notify_state_change(resource, old_state, ResourceState.DELETING, current_time)

        # NAT Gateway deletion takes 1-2 minutes, simulate with 30-60 seconds
        delay_seconds = self.world.random.randint(30, 60)
        self.env.process(self._transition_natgateway_to_deleted(resource_id, delay_seconds))

        return True

    def _transition_natgateway_to_deleted(
        self, resource_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to transition a NAT Gateway from DELETING to DELETED."""
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, NATGatewayResource):
            logger.warning(
                "Resource %s not found or wrong type for NATGateway transition", resource_id
            )
            return

        if resource.nat_state != NATGatewayState.DELETING:
            logger.warning("Resource %s in unexpected state %s", resource_id, resource.nat_state)
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.nat_state = NATGatewayState.DELETED
        self.world.update_resource_state(resource.id, ResourceState.TERMINATED, current_time)
        resource.state_transitions.append(
            NATGatewayStateTransition(state=NATGatewayState.DELETED, timestamp=current_time)
        )

        self._notify_state_change(resource, old_state, ResourceState.TERMINATED, current_time)

    def update_nat_gateway(
        self,
        resource_id: str,
        data_processed_gb: float | None = None,
    ) -> bool:
        """Update a NAT Gateway's data processed volume.

        Represents billing drift: a workload's traffic through the NAT Gateway
        grows or shrinks over time, changing the bill without any infrastructure
        change. Unlike API Gateway's update, NAT Gateway has no UPDATING state,
        so this mutates the priced attribute synchronously (mirrors EC2's
        modify_instance_type).

        Args:
            resource_id: The ID (ARN) of the NAT Gateway to update.
            data_processed_gb: New monthly data processed volume in GB.

        Returns:
            True if the update was applied, False otherwise.
        """
        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, NATGatewayResource):
            logger.warning(
                "update_nat_gateway: resource %s not found or not a NATGatewayResource",
                resource_id,
            )
            return False

        if resource.nat_state != NATGatewayState.AVAILABLE:
            logger.warning(
                "update_nat_gateway: resource %s in state %s, expected AVAILABLE",
                resource_id,
                resource.nat_state,
            )
            return False

        current_time = self._get_simulation_time()

        if data_processed_gb is not None:
            resource.data_processed_gb = data_processed_gb
            self._demand_rebase(resource, "data_processed_gb")
        self._record_billing_change(resource, current_time)

        # Same-state "transition" purely to notify the ground-truth observer
        # of the attribute change (no state enum change to drive here).
        self._notify_state_change(
            resource, ResourceState.ACTIVE, ResourceState.ACTIVE, current_time
        )

        return True
