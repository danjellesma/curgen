"""FluxDirector mixin: api_gateway resource lifecycle methods.

Split out of the former monolithic director.py.
APIGatewayDirectorMixin is mixed into curgen.director.core.FluxDirector alongside the
other per-service mixins; it inherits DirectorCoreMixin for the shared
attributes/helpers (self.world, self.pricing_loader, self._notify_state_change,
etc.) set up in FluxDirector.__init__.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import simpy

from curgen.models import (
    APIGatewayEndpointType,
    APIGatewayResource,
    APIGatewayState,
    APIGatewayStateTransition,
    APIGatewayType,
    ResourceState,
)

if TYPE_CHECKING:
    from collections.abc import Generator

from curgen.director.core import DirectorCoreMixin
from curgen.naming import friendly_name

logger = logging.getLogger(__name__)


class APIGatewayDirectorMixin(DirectorCoreMixin):
    # ========== API Gateway Methods ==========

    def _generate_api_gateway_id(self) -> str:
        """Generate a unique API Gateway API ID.

        Returns:
            A unique API ID in AWS format (10 alphanumeric characters).
        """
        return self.world.random.randbytes(5).hex()[:10]

    def _generate_api_gateway_arn(
        self,
        api_id: str,
        api_type: APIGatewayType,
        region: str,
    ) -> str:
        """Generate an ARN for an API Gateway API.

        Args:
            api_id: The API Gateway API ID.
            api_type: Type of API (REST, HTTP, WEBSOCKET).
            region: The AWS region.

        Returns:
            The full API Gateway ARN.
        """
        # REST APIs use /restapis/, HTTP and WebSocket use /apis/
        if api_type == "REST":
            return f"arn:aws:apigateway:{region}::/restapis/{api_id}"
        else:
            return f"arn:aws:apigateway:{region}::/apis/{api_id}"

    def _generate_api_gateway_name(self, base_name: str | None = None) -> str:
        """Generate a unique API Gateway API name.

        Args:
            base_name: Optional base name for the API.

        Returns:
            A unique API name.
        """
        raw = self.world.random.randbytes(4)
        suffix = raw.hex()
        if base_name:
            return f"{base_name}-{suffix}"
        return friendly_name(int.from_bytes(raw, "big"), "api")

    def create_api_gateway(
        self,
        api_type: APIGatewayType,
        account_id: str,
        region: str,
        tags: dict[str, str] | None = None,
        name: str | None = None,
        endpoint_type: APIGatewayEndpointType = "REGIONAL",
        monthly_requests: int = 1000000,
    ) -> str:
        """Create a new API Gateway API.

        Creates a new APIGatewayResource in CREATING state, adds it to the world state,
        notifies observers, and schedules the transition to ACTIVE state.

        Args:
            api_type: Type of API (REST, HTTP, WEBSOCKET).
            account_id: AWS account ID for the API.
            region: AWS region for the API.
            tags: Optional tags to apply to the API.
            name: Optional name for the API. If not provided, a name is generated.
            endpoint_type: Endpoint configuration type (REGIONAL, EDGE, PRIVATE).
            monthly_requests: Estimated monthly requests for cost calculation.

        Returns:
            The resource ID of the newly created API.
        """
        api_id = self._generate_api_gateway_id()
        api_arn = self._generate_api_gateway_arn(api_id, api_type, region)
        api_name = name or self._generate_api_gateway_name()
        current_time = self._get_simulation_time()

        resource = APIGatewayResource(
            id=f"apigw-{api_id}",
            resource_type="apigateway",
            account_id=account_id,
            region=region,
            state=ResourceState.CREATING,
            created_at=current_time,
            tags=tags or {},
            api_id=api_id,
            api_arn=api_arn,
            api_name=api_name,
            api_type=api_type,
            endpoint_type=endpoint_type,
            monthly_requests=monthly_requests,
            api_state=APIGatewayState.CREATING,
        )

        resource.state_transitions.append(
            APIGatewayStateTransition(state=APIGatewayState.CREATING, timestamp=current_time)
        )

        self.world.add_resource(resource)
        self.total_resources_created += 1

        self._notify_state_change(
            resource, ResourceState.CREATING, ResourceState.CREATING, current_time
        )

        # API Gateway creation is relatively fast (5-15 seconds)
        delay_seconds = self.world.random.randint(5, 15)
        self.env.process(self._transition_apigateway_to_active(resource.id, delay_seconds))

        return resource.id

    def _transition_apigateway_to_active(
        self, resource_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to transition an API Gateway from CREATING to ACTIVE."""
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, APIGatewayResource):
            logger.warning(
                "Resource %s not found or wrong type for APIGateway transition", resource_id
            )
            return

        if resource.api_state != APIGatewayState.CREATING:
            logger.debug("Resource %s in unexpected state %s", resource_id, resource.api_state)
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.api_state = APIGatewayState.ACTIVE
        self.world.update_resource_state(resource.id, ResourceState.ACTIVE, current_time)
        resource.state_transitions.append(
            APIGatewayStateTransition(state=APIGatewayState.ACTIVE, timestamp=current_time)
        )

        self._notify_state_change(resource, old_state, ResourceState.ACTIVE, current_time)

    def delete_api_gateway(self, resource_id: str) -> bool:
        """Delete an API Gateway API.

        Transitions the API from ACTIVE to DELETING to DELETED states.
        Only ACTIVE APIs can be deleted.

        Args:
            resource_id: The ID of the API to delete.

        Returns:
            True if deletion was initiated, False otherwise.
        """
        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, APIGatewayResource):
            logger.warning(
                "delete_api_gateway: resource %s not found or not an APIGatewayResource",
                resource_id,
            )
            return False

        if resource.api_state != APIGatewayState.ACTIVE:
            logger.warning(
                "delete_api_gateway: resource %s in state %s, expected ACTIVE",
                resource_id,
                resource.api_state,
            )
            return False

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.api_state = APIGatewayState.DELETING
        self.world.update_resource_state(resource.id, ResourceState.DELETING, current_time)
        resource.state_transitions.append(
            APIGatewayStateTransition(state=APIGatewayState.DELETING, timestamp=current_time)
        )
        self._notify_state_change(resource, old_state, ResourceState.DELETING, current_time)

        # API Gateway deletion is fast (3-10 seconds)
        delay_seconds = self.world.random.randint(3, 10)
        self.env.process(self._transition_apigateway_to_deleted(resource_id, delay_seconds))

        return True

    def _transition_apigateway_to_deleted(
        self, resource_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to transition an API Gateway from DELETING to DELETED."""
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, APIGatewayResource):
            logger.warning(
                "Resource %s not found or wrong type for APIGateway transition", resource_id
            )
            return

        if resource.api_state != APIGatewayState.DELETING:
            logger.warning("Resource %s in unexpected state %s", resource_id, resource.api_state)
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.api_state = APIGatewayState.DELETED
        self.world.update_resource_state(resource.id, ResourceState.TERMINATED, current_time)
        resource.state_transitions.append(
            APIGatewayStateTransition(state=APIGatewayState.DELETED, timestamp=current_time)
        )

        self._notify_state_change(resource, old_state, ResourceState.TERMINATED, current_time)

    def update_api_gateway(
        self,
        resource_id: str,
        monthly_requests: int | None = None,
    ) -> bool:
        """Update an API Gateway API configuration.

        Args:
            resource_id: The ID of the API to update.
            monthly_requests: New estimated monthly requests for cost calculation.

        Returns:
            True if update was successful, False otherwise.
        """
        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, APIGatewayResource):
            logger.warning(
                "update_api_gateway: resource %s not found or not an APIGatewayResource",
                resource_id,
            )
            return False

        if resource.api_state != APIGatewayState.ACTIVE:
            logger.warning(
                "update_api_gateway: resource %s in state %s, expected ACTIVE",
                resource_id,
                resource.api_state,
            )
            return False

        current_time = self._get_simulation_time()
        old_state = resource.state

        # Start updating
        resource.api_state = APIGatewayState.UPDATING
        resource.state_transitions.append(
            APIGatewayStateTransition(state=APIGatewayState.UPDATING, timestamp=current_time)
        )

        # Update configuration
        if monthly_requests is not None:
            resource.monthly_requests = monthly_requests
            self._demand_rebase(resource, "monthly_requests")
        self._record_billing_change(resource, current_time)

        # Notify of state change
        self._notify_state_change(resource, old_state, ResourceState.ACTIVE, current_time)

        # Schedule transition back to ACTIVE (update is fast)
        delay_seconds = self.world.random.randint(2, 5)
        self.env.process(self._transition_apigateway_update_complete(resource_id, delay_seconds))

        return True

    def _transition_apigateway_update_complete(
        self, resource_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to complete an API Gateway update."""
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, APIGatewayResource):
            logger.warning(
                "Resource %s not found or wrong type for APIGateway transition", resource_id
            )
            return

        if resource.api_state != APIGatewayState.UPDATING:
            logger.warning("Resource %s in unexpected state %s", resource_id, resource.api_state)
            return

        current_time = self._get_simulation_time()

        resource.api_state = APIGatewayState.ACTIVE
        resource.state_transitions.append(
            APIGatewayStateTransition(state=APIGatewayState.ACTIVE, timestamp=current_time)
        )
