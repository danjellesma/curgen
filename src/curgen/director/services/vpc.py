"""FluxDirector mixin: the resources AWS bills as Amazon VPC.

Public IPv4 addresses, interface endpoints, Transit Gateways and the VPCs attached to them.
NAT gateways are in :mod:`curgen.director.services.nat_gateway`, because AWS bills those as
Amazon EC2.

Every resource here exists only when a scenario asks for it. Nothing else creates one: an
internet-facing load balancer, a public NAT gateway or an EC2 instance has no modelled public
IPv4 address.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from curgen.director.core import DirectorCoreMixin
from curgen.models import (
    PublicIPv4AddressResource,
    PublicIPv4Status,
    ResourceState,
    TransitGatewayAttachmentResource,
    TransitGatewayResource,
    VPCEndpointResource,
    VPCResourceState,
    VPCStateTransition,
)

if TYPE_CHECKING:
    from collections.abc import Generator
    from datetime import datetime

    import simpy

logger = logging.getLogger(__name__)

_VPCResource = (
    PublicIPv4AddressResource
    | VPCEndpointResource
    | TransitGatewayResource
    | TransitGatewayAttachmentResource
)

#: The resource state that goes with each lifecycle state.
_RESOURCE_STATES: dict[VPCResourceState, ResourceState] = {
    VPCResourceState.PENDING: ResourceState.PENDING,
    VPCResourceState.AVAILABLE: ResourceState.ACTIVE,
    VPCResourceState.DELETING: ResourceState.DELETING,
    VPCResourceState.DELETED: ResourceState.TERMINATED,
}


class VPCDirectorMixin(DirectorCoreMixin):
    """Create, change and delete Amazon VPC resources."""

    def _generate_vpc_resource_id(self, prefix: str) -> str:
        """Generate an ID like ``vpce-0a1b2c3d4e5f60718`` from the seeded generator."""
        return f"{prefix}-{self.world.random.randbytes(9).hex()[:17]}"

    def _add_vpc_resource(self, resource: _VPCResource, delay_seconds: int) -> str:
        """Add a pending resource to the world and schedule it to become available."""
        created_at = resource.created_at
        resource.state_transitions.append(
            VPCStateTransition(state=VPCResourceState.PENDING, timestamp=created_at)
        )
        self.world.add_resource(resource)
        self.total_resources_created += 1
        self._notify_state_change(
            resource, ResourceState.PENDING, ResourceState.PENDING, created_at
        )
        self.env.process(
            self._finish_vpc_transition(
                resource.id, VPCResourceState.PENDING, VPCResourceState.AVAILABLE, delay_seconds
            )
        )
        return resource.id

    def _set_vpc_state(
        self, resource: _VPCResource, state: VPCResourceState, current_time: datetime
    ) -> None:
        """Move a resource to ``state`` and tell the observers."""
        old_state, new_state = resource.state, _RESOURCE_STATES[state]
        resource.vpc_state = state
        self.world.update_resource_state(resource.id, new_state, current_time)
        resource.state_transitions.append(VPCStateTransition(state=state, timestamp=current_time))
        self._notify_state_change(resource, old_state, new_state, current_time)

    def _finish_vpc_transition(
        self,
        resource_id: str,
        from_state: VPCResourceState,
        to_state: VPCResourceState,
        delay_seconds: int,
    ) -> Generator[simpy.Event]:
        """SimPy process that moves a resource on, unless something else already has."""
        yield self.env.timeout(delay_seconds)
        resource = self.world.get_resource(resource_id)
        if not isinstance(resource, _VPCResource) or resource.vpc_state != from_state:
            logger.debug("Resource %s is no longer %s", resource_id, from_state)
            return
        self._set_vpc_state(resource, to_state, self._get_simulation_time())

    def _available_vpc_resource[T: _VPCResource](
        self, method: str, resource_id: str, resource_type: type[T]
    ) -> T | None:
        """Return the resource if ``method`` can act on it, else log why not."""
        resource = self.world.get_resource(resource_id)
        if not isinstance(resource, resource_type):
            logger.warning("%s: %s is not a %s", method, resource_id, resource_type.__name__)
            return None
        if resource.vpc_state != VPCResourceState.AVAILABLE:
            logger.warning(
                "%s: resource %s in state %s, expected AVAILABLE",
                method,
                resource_id,
                resource.vpc_state,
            )
            return None
        return resource

    def _delete_vpc_resource(
        self,
        method: str,
        resource_id: str,
        resource_type: type[_VPCResource],
        delay_range: tuple[int, int],
    ) -> bool:
        """Start deleting a resource, which stops billing at once."""
        resource = self._available_vpc_resource(method, resource_id, resource_type)
        if resource is None:
            return False
        self._set_vpc_state(resource, VPCResourceState.DELETING, self._get_simulation_time())
        self.env.process(
            self._finish_vpc_transition(
                resource_id,
                VPCResourceState.DELETING,
                VPCResourceState.DELETED,
                self.world.random.randint(*delay_range),
            )
        )
        return True

    def _record_vpc_update(self, resource: _VPCResource) -> None:
        """Re-price an updated resource, which stays available throughout."""
        current_time = self._get_simulation_time()
        self._record_billing_change(resource, current_time)
        self._notify_state_change(
            resource, ResourceState.ACTIVE, ResourceState.ACTIVE, current_time
        )

    # ========== Public IPv4 addresses ==========

    def create_public_ipv4_address(
        self,
        account_id: str,
        region: str,
        address_status: PublicIPv4Status = "in_use",
        tags: dict[str, str] | None = None,
    ) -> str:
        """Allocate a public IPv4 address as an Elastic IP address.

        Args:
            account_id: AWS account that holds the address.
            region: AWS region the address is in.
            address_status: ``in_use`` or ``idle``.
            tags: Tags to apply.

        Returns:
            The resource ID of the new address.
        """
        allocation_id = self._generate_vpc_resource_id("eipalloc")
        arn = f"arn:aws:ec2:{region}:{account_id}:elastic-ip/{allocation_id}"
        return self._add_vpc_resource(
            PublicIPv4AddressResource(
                id=arn,
                account_id=account_id,
                region=region,
                state=ResourceState.PENDING,
                created_at=self._get_simulation_time(),
                tags=tags or {},
                allocation_id=allocation_id,
                public_ipv4_arn=arn,
                address_status=address_status,
            ),
            delay_seconds=self.world.random.randint(1, 5),
        )

    def update_public_ipv4_address(
        self, resource_id: str, address_status: PublicIPv4Status | None = None
    ) -> bool:
        """Put a public IPv4 address to use, or leave it idle.

        Args:
            resource_id: The address to change.
            address_status: ``in_use`` or ``idle``.

        Returns:
            True if the address is available to change, False otherwise.
        """
        resource = self._available_vpc_resource(
            "update_public_ipv4_address", resource_id, PublicIPv4AddressResource
        )
        if resource is None:
            return False
        if address_status is not None:
            resource.address_status = address_status
        self._record_vpc_update(resource)
        return True

    def delete_public_ipv4_address(self, resource_id: str) -> bool:
        """Release a public IPv4 address.

        Args:
            resource_id: The address to release.

        Returns:
            True if the release started, False otherwise.
        """
        return self._delete_vpc_resource(
            "delete_public_ipv4_address", resource_id, PublicIPv4AddressResource, (1, 5)
        )

    # ========== Interface endpoints ==========

    def create_vpc_endpoint(
        self,
        account_id: str,
        region: str,
        vpc_id: str | None = None,
        endpoint_service: str = "secretsmanager",
        availability_zone_count: int = 1,
        gb_per_hour: float = 0.0,
        tags: dict[str, str] | None = None,
    ) -> str:
        """Create an interface VPC endpoint.

        Args:
            account_id: AWS account that owns the endpoint.
            region: AWS region of the endpoint.
            vpc_id: VPC to create it in (generated if not provided).
            endpoint_service: Service it reaches: a short AWS name such as ``ecr.dkr``, or a
                full one that starts with ``com.``.
            availability_zone_count: Availability Zones to place an interface in.
            gb_per_hour: GB it processes each hour.
            tags: Tags to apply.

        Returns:
            The resource ID of the new endpoint.
        """
        endpoint_id = self._generate_vpc_resource_id("vpce")
        arn = f"arn:aws:ec2:{region}:{account_id}:vpc-endpoint/{endpoint_id}"
        if not endpoint_service.startswith("com."):
            endpoint_service = f"com.amazonaws.{region}.{endpoint_service}"
        return self._add_vpc_resource(
            VPCEndpointResource(
                id=arn,
                account_id=account_id,
                region=region,
                state=ResourceState.PENDING,
                created_at=self._get_simulation_time(),
                tags=tags or {},
                vpc_endpoint_id=endpoint_id,
                vpc_endpoint_arn=arn,
                vpc_id=vpc_id or self._generate_vpc_resource_id("vpc"),
                endpoint_service=endpoint_service,
                availability_zone_count=availability_zone_count,
                gb_per_hour=gb_per_hour,
            ),
            delay_seconds=self.world.random.randint(30, 90),
        )

    def update_vpc_endpoint(
        self,
        resource_id: str,
        availability_zone_count: int | None = None,
        gb_per_hour: float | None = None,
    ) -> bool:
        """Change how many Availability Zones an endpoint is in, or the data it processes.

        Args:
            resource_id: The endpoint to change.
            availability_zone_count: New number of Availability Zones.
            gb_per_hour: New GB processed each hour.

        Returns:
            True if the endpoint is available to change, False otherwise.
        """
        resource = self._available_vpc_resource(
            "update_vpc_endpoint", resource_id, VPCEndpointResource
        )
        if resource is None:
            return False
        if availability_zone_count is not None:
            resource.availability_zone_count = availability_zone_count
        if gb_per_hour is not None:
            resource.gb_per_hour = gb_per_hour
            self._demand_rebase(resource, "gb_per_hour")
        self._record_vpc_update(resource)
        return True

    def delete_vpc_endpoint(self, resource_id: str) -> bool:
        """Delete an interface VPC endpoint.

        Args:
            resource_id: The endpoint to delete.

        Returns:
            True if the deletion started, False otherwise.
        """
        return self._delete_vpc_resource(
            "delete_vpc_endpoint", resource_id, VPCEndpointResource, (30, 60)
        )

    # ========== Transit Gateways ==========

    def create_transit_gateway(
        self,
        account_id: str,
        region: str,
        transit_gateway_name: str,
        tags: dict[str, str] | None = None,
    ) -> str:
        """Create a Transit Gateway. It bills nothing until a VPC is attached to it.

        Args:
            account_id: AWS account that owns the Transit Gateway.
            region: AWS region of the Transit Gateway.
            transit_gateway_name: Name that attachments refer to it by.
            tags: Tags to apply.

        Returns:
            The resource ID of the new Transit Gateway.
        """
        transit_gateway_id = self._generate_vpc_resource_id("tgw")
        arn = f"arn:aws:ec2:{region}:{account_id}:transit-gateway/{transit_gateway_id}"
        return self._add_vpc_resource(
            TransitGatewayResource(
                id=arn,
                account_id=account_id,
                region=region,
                state=ResourceState.PENDING,
                created_at=self._get_simulation_time(),
                tags=tags or {},
                transit_gateway_id=transit_gateway_id,
                transit_gateway_arn=arn,
                transit_gateway_name=transit_gateway_name,
            ),
            delay_seconds=self.world.random.randint(60, 180),
        )

    def delete_transit_gateway(self, resource_id: str) -> bool:
        """Delete a Transit Gateway that has no attachments left.

        AWS refuses while an attachment exists:
        https://docs.aws.amazon.com/vpc/latest/tgw/delete-tgw.html

        Args:
            resource_id: The Transit Gateway to delete.

        Returns:
            True if the deletion started, False otherwise.
        """
        resource = self.world.get_resource(resource_id)
        if isinstance(resource, TransitGatewayResource) and any(
            isinstance(other, TransitGatewayAttachmentResource)
            and other.transit_gateway_id == resource.transit_gateway_id
            and other.vpc_state != VPCResourceState.DELETED
            for other in self.world.resources.values()
        ):
            logger.warning("delete_transit_gateway: %s still has attachments", resource_id)
            return False
        return self._delete_vpc_resource(
            "delete_transit_gateway", resource_id, TransitGatewayResource, (60, 180)
        )

    def find_transit_gateway(self, region: str, name: str | None) -> TransitGatewayResource | None:
        """Find a Transit Gateway a VPC in ``region`` can attach to, in any account.

        Args:
            region: Region of the VPC. A VPC attaches within its own region only.
            name: Name to look for, or ``None`` for the first one created.

        Returns:
            The Transit Gateway, or ``None`` if none that is pending or available matches.
        """
        return next(
            (
                resource
                for resource in self.world.resources.values()
                if isinstance(resource, TransitGatewayResource)
                and resource.region == region
                and name in (None, resource.transit_gateway_name)
                and resource.vpc_state in (VPCResourceState.PENDING, VPCResourceState.AVAILABLE)
            ),
            None,
        )

    def create_transit_gateway_attachment(
        self,
        account_id: str,
        transit_gateway: TransitGatewayResource,
        vpc_id: str | None = None,
        gb_per_hour: float = 0.0,
        tags: dict[str, str] | None = None,
    ) -> str:
        """Attach a VPC to a Transit Gateway.

        Args:
            account_id: AWS account that owns the VPC, which AWS bills. It can differ from
                the account that owns the Transit Gateway.
            transit_gateway: The Transit Gateway to attach to.
            vpc_id: VPC to attach (generated if not provided).
            gb_per_hour: GB the VPC sends into the Transit Gateway each hour.
            tags: Tags to apply.

        Returns:
            The resource ID of the new attachment.
        """
        region = transit_gateway.region
        attachment_id = self._generate_vpc_resource_id("tgw-attach")
        arn = f"arn:aws:ec2:{region}:{account_id}:transit-gateway-attachment/{attachment_id}"
        return self._add_vpc_resource(
            TransitGatewayAttachmentResource(
                id=arn,
                account_id=account_id,
                region=region,
                state=ResourceState.PENDING,
                created_at=self._get_simulation_time(),
                tags=tags or {},
                transit_gateway_attachment_id=attachment_id,
                transit_gateway_attachment_arn=arn,
                transit_gateway_id=transit_gateway.transit_gateway_id,
                transit_gateway_name=transit_gateway.transit_gateway_name,
                vpc_id=vpc_id or self._generate_vpc_resource_id("vpc"),
                gb_per_hour=gb_per_hour,
            ),
            delay_seconds=self.world.random.randint(30, 90),
        )

    def update_transit_gateway_attachment(
        self, resource_id: str, gb_per_hour: float | None = None
    ) -> bool:
        """Change how much data an attached VPC sends.

        Args:
            resource_id: The attachment to change.
            gb_per_hour: New GB sent each hour.

        Returns:
            True if the attachment is available to change, False otherwise.
        """
        resource = self._available_vpc_resource(
            "update_transit_gateway_attachment", resource_id, TransitGatewayAttachmentResource
        )
        if resource is None:
            return False
        if gb_per_hour is not None:
            resource.gb_per_hour = gb_per_hour
            self._demand_rebase(resource, "gb_per_hour")
        self._record_vpc_update(resource)
        return True

    def delete_transit_gateway_attachment(self, resource_id: str) -> bool:
        """Detach a VPC from its Transit Gateway.

        Args:
            resource_id: The attachment to delete.

        Returns:
            True if the deletion started, False otherwise.
        """
        return self._delete_vpc_resource(
            "delete_transit_gateway_attachment",
            resource_id,
            TransitGatewayAttachmentResource,
            (30, 60),
        )
