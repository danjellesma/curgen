"""FluxDirector mixin: lambda_function resource lifecycle methods.

Split out of the former monolithic director.py.
LambdaDirectorMixin is mixed into curgen.director.core.FluxDirector alongside the
other per-service mixins; it inherits DirectorCoreMixin for the shared
attributes/helpers (self.world, self.pricing_loader, self._notify_state_change,
etc.) set up in FluxDirector.__init__.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import simpy

from curgen.models import (
    LambdaResource,
    LambdaState,
    ResourceState,
)

if TYPE_CHECKING:
    from collections.abc import Generator

from curgen.director.core import DirectorCoreMixin

logger = logging.getLogger(__name__)


class LambdaDirectorMixin(DirectorCoreMixin):
    def _generate_function_name(self, base_name: str | None = None) -> str:
        """Generate a unique Lambda function name.

        Args:
            base_name: Optional base name for the function.

        Returns:
            A unique function name.
        """
        suffix = self.world.random.randbytes(4).hex()
        if base_name:
            return f"{base_name}-{suffix}"
        return f"function-{suffix}"

    def _generate_function_arn(
        self,
        function_name: str,
        account_id: str,
        region: str,
    ) -> str:
        """Generate an ARN for a Lambda function.

        Args:
            function_name: The function name.
            account_id: The AWS account ID.
            region: The AWS region.

        Returns:
            The full function ARN.
        """
        return f"arn:aws:lambda:{region}:{account_id}:function:{function_name}"

    # ========== Lambda Function Methods ==========

    def create_function(
        self,
        function_name: str,
        runtime: str,
        memory_mb: int,
        timeout_seconds: int,
        account_id: str,
        region: str,
        tags: dict[str, str] | None = None,
        handler: str = "index.handler",
    ) -> str:
        """Create a new Lambda function.

        Creates a new LambdaResource in PENDING state, adds it to the world state,
        notifies observers, and schedules the transition to ACTIVE state.

        Args:
            function_name: Name of the Lambda function.
            runtime: Runtime environment (e.g., 'python3.12', 'nodejs20.x').
            memory_mb: Memory allocation in MB (128-10240).
            timeout_seconds: Function timeout in seconds (1-900).
            account_id: AWS account ID for the function.
            region: AWS region for the function.
            tags: Optional tags to apply to the function.
            handler: Handler function path (default: 'index.handler').

        Returns:
            The resource ID of the newly created function.
        """
        actual_name = function_name or self._generate_function_name()
        function_arn = self._generate_function_arn(actual_name, account_id, region)
        resource_id = function_arn

        current_time = self._get_simulation_time()

        resource = LambdaResource(
            id=resource_id,
            resource_type="lambda",
            account_id=account_id,
            region=region,
            state=ResourceState.PENDING,
            created_at=current_time,
            tags=tags or {},
            function_name=actual_name,
            function_arn=function_arn,
            runtime=runtime,
            memory_mb=memory_mb,
            timeout_seconds=timeout_seconds,
            handler=handler,
            invocation_count=0,
            lambda_state=LambdaState.PENDING,
        )

        self.world.add_resource(resource)
        self.total_resources_created += 1

        self._notify_state_change(
            resource, ResourceState.PENDING, ResourceState.PENDING, current_time
        )

        delay_seconds = self.world.random.randint(5, 15)
        self.env.process(self._transition_lambda_to_active(resource_id, delay_seconds))

        return resource_id

    def _transition_lambda_to_active(
        self, resource_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to transition a Lambda function from PENDING to ACTIVE."""
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, LambdaResource):
            logger.warning("Resource %s not found or wrong type for Lambda transition", resource_id)
            return

        if resource.lambda_state != LambdaState.PENDING:
            logger.debug("Resource %s in unexpected state %s", resource_id, resource.lambda_state)
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.lambda_state = LambdaState.ACTIVE
        self.world.update_resource_state(resource_id, ResourceState.ACTIVE, current_time)
        self._notify_state_change(resource, old_state, ResourceState.ACTIVE, current_time)

    def delete_function(self, resource_id: str) -> bool:
        """Delete a Lambda function.

        Args:
            resource_id: The ID (ARN) of the function to delete.

        Returns:
            True if deletion was initiated, False otherwise.
        """
        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, LambdaResource):
            logger.warning(
                "delete_function: resource %s not found or not a LambdaResource", resource_id
            )
            return False

        if resource.lambda_state not in (LambdaState.ACTIVE, LambdaState.INACTIVE):
            logger.warning(
                "delete_function: resource %s in state %s, expected ACTIVE or INACTIVE",
                resource_id,
                resource.lambda_state,
            )
            return False

        current_time = self._get_simulation_time()
        old_state = resource.state

        self.world.update_resource_state(resource_id, ResourceState.TERMINATED, current_time)
        self._notify_state_change(resource, old_state, ResourceState.TERMINATED, current_time)

        return True

    def invoke_function(self, resource_id: str, count: int = 1) -> bool:
        """Simulate invocations of a Lambda function.

        Args:
            resource_id: The ID (ARN) of the function to invoke.
            count: Number of invocations to simulate.

        Returns:
            True if invocations were recorded, False otherwise.
        """
        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, LambdaResource):
            logger.warning(
                "invoke_function: resource %s not found or not a LambdaResource", resource_id
            )
            return False

        if resource.lambda_state != LambdaState.ACTIVE:
            logger.warning(
                "invoke_function: resource %s in state %s, expected ACTIVE",
                resource_id,
                resource.lambda_state,
            )
            return False

        resource.invocation_count += count

        current_time = self._get_simulation_time()
        old_tags = dict(resource.tags)
        new_tags = {**old_tags, "_last_invocation_count": str(count)}
        resource.tags = new_tags
        self._notify_tag_change(resource, old_tags, new_tags, current_time)
        resource.tags = old_tags

        return True
