"""FluxDirector mixin: bedrock resource lifecycle methods.

Amazon Bedrock foundation model endpoint / application lifecycle.
BedrockDirectorMixin is mixed into curgen.director.core.FluxDirector alongside the
other per-service mixins; it inherits DirectorCoreMixin for shared
attributes/helpers (self.world, self.pricing_loader, self._notify_state_change,
etc.) set up in FluxDirector.__init__.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import simpy

from curgen.models import (
    BedrockResource,
    BedrockState,
    BedrockStateTransition,
    ResourceState,
)

if TYPE_CHECKING:
    from collections.abc import Generator

from curgen.director.core import DirectorCoreMixin

logger = logging.getLogger(__name__)


class BedrockDirectorMixin(DirectorCoreMixin):
    # ========== Amazon Bedrock Methods ==========

    def _generate_bedrock_endpoint_name(self, base_name: str | None = None) -> str:
        """Generate a unique Bedrock endpoint/application name.

        Args:
            base_name: Optional base name.

        Returns:
            A unique Bedrock endpoint name.
        """
        suffix = self.world.random.randbytes(4).hex()
        if base_name:
            return f"{base_name}-{suffix}"
        return f"bedrock-endpoint-{suffix}"

    def _generate_bedrock_arn(
        self,
        endpoint_name: str,
        account_id: str,
        region: str,
    ) -> str:
        """Generate an ARN for an Amazon Bedrock model endpoint or application.

        Args:
            endpoint_name: The endpoint or application name.
            account_id: The AWS account ID.
            region: The AWS region.

        Returns:
            The full Bedrock endpoint ARN.
        """
        return f"arn:aws:bedrock:{region}:{account_id}:endpoint/{endpoint_name}"

    def create_bedrock_endpoint(
        self,
        endpoint_name: str,
        account_id: str,
        region: str,
        provider: str = "Amazon",
        model_id: str = "Nova 2.0 Lite",
        tier: str = "standard",
        hourly_input_tokens: int = 100000,
        hourly_output_tokens: int = 20000,
        hourly_cache_read_tokens: int = 0,
        hourly_cache_write_tokens: int = 0,
        tags: dict[str, str] | None = None,
        iam_principal: str | None = None,
    ) -> str:
        """Create a new Bedrock model endpoint / application.

        Creates a new BedrockResource in CREATING state, adds it to the world
        state, notifies observers, and schedules the transition to ACTIVE state.

        Args:
            endpoint_name: Name of the endpoint/application.
            account_id: AWS account ID.
            region: AWS region.
            provider: Model provider (e.g., 'Amazon', 'Anthropic', 'Meta').
            model_id: Model name/identifier (e.g., 'Nova 2.0 Lite', 'Claude Haiku 5.5').
            tier: Pricing tier ('standard', 'batch', 'global_standard', 'global_batch').
            hourly_input_tokens: Estimated hourly input/prompt tokens that are
                neither read from nor written to the prompt cache (AWS's
                ``inputTokens``); cache reads and writes are counted separately.
            hourly_output_tokens: Estimated hourly output/generation tokens.
            hourly_cache_read_tokens: Estimated hourly prompt cache read tokens.
            hourly_cache_write_tokens: Estimated hourly prompt cache write tokens.
            tags: Optional resource tags.
            iam_principal: ARN of the IAM principal that calls the model.

        Returns:
            The resource ID (ARN) of the newly created Bedrock endpoint.
        """
        actual_name = endpoint_name or self._generate_bedrock_endpoint_name()
        endpoint_arn = self._generate_bedrock_arn(actual_name, account_id, region)
        current_time = self._get_simulation_time()

        resource = BedrockResource(
            id=endpoint_arn,
            resource_type="bedrock",
            account_id=account_id,
            region=region,
            state=ResourceState.CREATING,
            created_at=current_time,
            tags=tags or {},
            endpoint_name=actual_name,
            endpoint_arn=endpoint_arn,
            provider=provider,
            model_id=model_id,
            tier=tier,
            hourly_input_tokens=hourly_input_tokens,
            hourly_output_tokens=hourly_output_tokens,
            hourly_cache_read_tokens=hourly_cache_read_tokens,
            hourly_cache_write_tokens=hourly_cache_write_tokens,
            iam_principal=iam_principal,
            bedrock_state=BedrockState.CREATING,
        )

        resource.state_transitions.append(
            BedrockStateTransition(state=BedrockState.CREATING, timestamp=current_time)
        )

        self.world.add_resource(resource)
        self.total_resources_created += 1

        self._notify_state_change(
            resource, ResourceState.CREATING, ResourceState.CREATING, current_time
        )

        # Transition to ACTIVE after a short delay (2 to 10 seconds)
        delay_seconds = self.world.random.randint(2, 10)
        self.env.process(self._transition_bedrock_to_active(resource.id, delay_seconds))

        return resource.id

    def _transition_bedrock_to_active(
        self, resource_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to transition a Bedrock endpoint from CREATING to ACTIVE."""
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, BedrockResource):
            logger.warning(
                "Resource %s not found or wrong type for Bedrock transition", resource_id
            )
            return

        if resource.bedrock_state != BedrockState.CREATING:
            logger.debug("Resource %s in unexpected state %s", resource_id, resource.bedrock_state)
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.bedrock_state = BedrockState.ACTIVE
        self.world.update_resource_state(resource.id, ResourceState.ACTIVE, current_time)
        resource.state_transitions.append(
            BedrockStateTransition(state=BedrockState.ACTIVE, timestamp=current_time)
        )

        self._notify_state_change(resource, old_state, ResourceState.ACTIVE, current_time)

    def delete_bedrock_endpoint(self, resource_id: str) -> bool:
        """Delete an Amazon Bedrock model endpoint.

        Transitions the endpoint from ACTIVE to DELETING to DELETED states.
        Only ACTIVE endpoints can be deleted.

        Args:
            resource_id: The ID (ARN) of the endpoint to delete.

        Returns:
            True if deletion was initiated, False otherwise.
        """
        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, BedrockResource):
            logger.warning(
                "delete_bedrock_endpoint: resource %s not found or not a BedrockResource",
                resource_id,
            )
            return False

        if resource.bedrock_state != BedrockState.ACTIVE:
            logger.warning(
                "delete_bedrock_endpoint: resource %s in state %s, expected ACTIVE",
                resource_id,
                resource.bedrock_state,
            )
            return False

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.bedrock_state = BedrockState.DELETING
        self.world.update_resource_state(resource.id, ResourceState.DELETING, current_time)
        resource.state_transitions.append(
            BedrockStateTransition(state=BedrockState.DELETING, timestamp=current_time)
        )
        self._notify_state_change(resource, old_state, ResourceState.DELETING, current_time)

        # Deletion transition
        delay_seconds = self.world.random.randint(2, 5)
        self.env.process(self._transition_bedrock_to_deleted(resource_id, delay_seconds))

        return True

    def _transition_bedrock_to_deleted(
        self, resource_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to transition a Bedrock endpoint from DELETING to DELETED."""
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, BedrockResource):
            logger.warning(
                "Resource %s not found or wrong type for Bedrock deletion transition", resource_id
            )
            return

        if resource.bedrock_state != BedrockState.DELETING:
            logger.warning(
                "Resource %s in unexpected state %s", resource_id, resource.bedrock_state
            )
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.bedrock_state = BedrockState.DELETED
        self.world.update_resource_state(resource.id, ResourceState.TERMINATED, current_time)
        resource.state_transitions.append(
            BedrockStateTransition(state=BedrockState.DELETED, timestamp=current_time)
        )

        self._notify_state_change(resource, old_state, ResourceState.TERMINATED, current_time)

    def update_bedrock_endpoint(
        self,
        resource_id: str,
        provider: str | None = None,
        model_id: str | None = None,
        tier: str | None = None,
        hourly_input_tokens: int | None = None,
        hourly_output_tokens: int | None = None,
        hourly_cache_read_tokens: int | None = None,
        hourly_cache_write_tokens: int | None = None,
        iam_principal: str | None = None,
    ) -> bool:
        """Update a Bedrock endpoint's model, token throughput or caller.

        Supports model swapping (e.g. from Claude 3.5 Sonnet to Haiku or Nova)
        as well as traffic volume scaling (input/output tokens per hour).

        Args:
            resource_id: The ID (ARN) of the endpoint to update.
            provider: Optional new model provider.
            model_id: Optional new model ID.
            tier: Optional new tier.
            hourly_input_tokens: Optional new input token rate: tokens neither
                read from nor written to the prompt cache (AWS's ``inputTokens``).
            hourly_output_tokens: Optional new output token rate.
            hourly_cache_read_tokens: Optional new cache read token rate.
            hourly_cache_write_tokens: Optional new cache write token rate.
            iam_principal: Optional new calling principal's ARN.

        Returns:
            True if the update was applied, False otherwise.
        """
        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, BedrockResource):
            logger.warning(
                "update_bedrock_endpoint: resource %s not found or not a BedrockResource",
                resource_id,
            )
            return False

        if resource.bedrock_state != BedrockState.ACTIVE:
            logger.warning(
                "update_bedrock_endpoint: resource %s in state %s, expected ACTIVE",
                resource_id,
                resource.bedrock_state,
            )
            return False

        current_time = self._get_simulation_time()

        if provider is not None:
            resource.provider = provider
        if model_id is not None:
            resource.model_id = model_id
        if tier is not None:
            resource.tier = tier
        if iam_principal is not None:
            resource.iam_principal = iam_principal
        rebased: list[str] = []
        if hourly_input_tokens is not None:
            resource.hourly_input_tokens = hourly_input_tokens
            rebased.append("hourly_input_tokens")
        if hourly_output_tokens is not None:
            resource.hourly_output_tokens = hourly_output_tokens
            rebased.append("hourly_output_tokens")
        if hourly_cache_read_tokens is not None:
            resource.hourly_cache_read_tokens = hourly_cache_read_tokens
            rebased.append("hourly_cache_read_tokens")
        if hourly_cache_write_tokens is not None:
            resource.hourly_cache_write_tokens = hourly_cache_write_tokens
            rebased.append("hourly_cache_write_tokens")
        if rebased:
            self._demand_rebase(resource, *rebased)

        self._record_billing_change(resource, current_time)

        self._notify_state_change(
            resource, ResourceState.ACTIVE, ResourceState.ACTIVE, current_time
        )

        return True
