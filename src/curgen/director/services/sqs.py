"""FluxDirector mixin: sqs resource lifecycle methods.

Split out of the former monolithic director.py.
SQSDirectorMixin is mixed into curgen.director.core.FluxDirector alongside the
other per-service mixins; it inherits DirectorCoreMixin for the shared
attributes/helpers (self.world, self.pricing_loader, self._notify_state_change,
etc.) set up in FluxDirector.__init__.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import simpy

from curgen.models import (
    ResourceState,
    SQSQueueResource,
    SQSQueueState,
    SQSStateTransition,
)

if TYPE_CHECKING:
    from collections.abc import Generator

from curgen.director.core import DirectorCoreMixin

logger = logging.getLogger(__name__)


class SQSDirectorMixin(DirectorCoreMixin):
    # ========== SQS Queue Methods ==========

    def _generate_sqs_queue_name(self, base_name: str | None = None, fifo: bool = False) -> str:
        """Generate a unique SQS queue name.

        Args:
            base_name: Optional base name for the queue.
            fifo: Whether this is a FIFO queue (adds .fifo suffix).

        Returns:
            A unique queue name.
        """
        suffix = self.world.random.randbytes(4).hex()
        name = f"{base_name}-{suffix}" if base_name else f"queue-{suffix}"

        if fifo:
            name = f"{name}.fifo"
        return name

    def _generate_sqs_queue_arn(
        self,
        queue_name: str,
        account_id: str,
        region: str,
    ) -> str:
        """Generate an ARN for an SQS queue.

        Args:
            queue_name: The queue name.
            account_id: The AWS account ID.
            region: The AWS region.

        Returns:
            The full queue ARN.
        """
        return f"arn:aws:sqs:{region}:{account_id}:{queue_name}"

    def _generate_sqs_queue_url(
        self,
        queue_name: str,
        account_id: str,
        region: str,
    ) -> str:
        """Generate a URL for an SQS queue.

        Args:
            queue_name: The queue name.
            account_id: The AWS account ID.
            region: The AWS region.

        Returns:
            The queue URL.
        """
        return f"https://sqs.{region}.amazonaws.com/{account_id}/{queue_name}"

    def create_sqs_queue(
        self,
        queue_name: str,
        account_id: str,
        region: str,
        tags: dict[str, str] | None = None,
        fifo_queue: bool = False,
        content_based_deduplication: bool = False,
        visibility_timeout_seconds: int = 30,
        message_retention_seconds: int = 345600,
        delay_seconds: int = 0,
        monthly_requests: int = 1000000,
    ) -> str:
        """Create a new SQS queue.

        Creates a new SQSQueueResource in CREATING state, adds it to the world state,
        notifies observers, and schedules the transition to ACTIVE state.

        Args:
            queue_name: Name of the SQS queue.
            account_id: AWS account ID for the queue.
            region: AWS region for the queue.
            tags: Optional tags to apply to the queue.
            fifo_queue: Whether this is a FIFO queue.
            content_based_deduplication: Whether content-based deduplication is enabled.
            visibility_timeout_seconds: Default visibility timeout in seconds.
            message_retention_seconds: Message retention period in seconds.
            delay_seconds: Default delay for messages in seconds.
            monthly_requests: Estimated monthly API requests for cost calculation.

        Returns:
            The resource ID (ARN) of the newly created queue.
        """
        queue_arn = self._generate_sqs_queue_arn(queue_name, account_id, region)
        queue_url = self._generate_sqs_queue_url(queue_name, account_id, region)
        current_time = self._get_simulation_time()

        resource = SQSQueueResource(
            id=queue_arn,
            resource_type="sqs",
            account_id=account_id,
            region=region,
            state=ResourceState.CREATING,
            created_at=current_time,
            tags=tags or {},
            queue_name=queue_name,
            queue_arn=queue_arn,
            queue_url=queue_url,
            fifo_queue=fifo_queue,
            content_based_deduplication=content_based_deduplication,
            visibility_timeout_seconds=visibility_timeout_seconds,
            message_retention_seconds=message_retention_seconds,
            delay_seconds=delay_seconds,
            monthly_requests=monthly_requests,
            sqs_state=SQSQueueState.CREATING,
        )

        resource.state_transitions.append(
            SQSStateTransition(state=SQSQueueState.CREATING, timestamp=current_time)
        )

        self.world.add_resource(resource)
        self.total_resources_created += 1

        self._notify_state_change(
            resource, ResourceState.CREATING, ResourceState.CREATING, current_time
        )

        # SQS queue creation is nearly instant, simulate with 1-5 seconds delay
        delay_secs = self.world.random.randint(1, 5)
        self.env.process(self._transition_sqs_to_active(resource.id, delay_secs))

        return resource.id

    def _transition_sqs_to_active(
        self, resource_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to transition an SQS queue from CREATING to ACTIVE."""
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, SQSQueueResource):
            logger.warning(
                "Resource %s not found or wrong type for SQSQueue transition", resource_id
            )
            return

        if resource.sqs_state != SQSQueueState.CREATING:
            logger.debug("Resource %s in unexpected state %s", resource_id, resource.sqs_state)
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.sqs_state = SQSQueueState.ACTIVE
        self.world.update_resource_state(resource.id, ResourceState.ACTIVE, current_time)
        resource.state_transitions.append(
            SQSStateTransition(state=SQSQueueState.ACTIVE, timestamp=current_time)
        )

        self._notify_state_change(resource, old_state, ResourceState.ACTIVE, current_time)

    def delete_sqs_queue(self, resource_id: str) -> bool:
        """Delete an SQS queue.

        Transitions the queue from ACTIVE to DELETING to DELETED states.
        Only ACTIVE queues can be deleted.

        Args:
            resource_id: The ID (ARN) of the queue to delete.

        Returns:
            True if deletion was initiated, False otherwise.
        """
        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, SQSQueueResource):
            logger.warning(
                "delete_sqs_queue: resource %s not found or not an SQSQueueResource", resource_id
            )
            return False

        if resource.sqs_state != SQSQueueState.ACTIVE:
            logger.warning(
                "delete_sqs_queue: resource %s in state %s, expected ACTIVE",
                resource_id,
                resource.sqs_state,
            )
            return False

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.sqs_state = SQSQueueState.DELETING
        self.world.update_resource_state(resource.id, ResourceState.DELETING, current_time)
        resource.state_transitions.append(
            SQSStateTransition(state=SQSQueueState.DELETING, timestamp=current_time)
        )
        self._notify_state_change(resource, old_state, ResourceState.DELETING, current_time)

        # SQS queue deletion is nearly instant
        delay_secs = self.world.random.randint(1, 3)
        self.env.process(self._transition_sqs_to_deleted(resource_id, delay_secs))

        return True

    def _transition_sqs_to_deleted(
        self, resource_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to transition an SQS queue from DELETING to DELETED."""
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, SQSQueueResource):
            logger.warning(
                "Resource %s not found or wrong type for SQSQueue transition", resource_id
            )
            return

        if resource.sqs_state != SQSQueueState.DELETING:
            logger.warning("Resource %s in unexpected state %s", resource_id, resource.sqs_state)
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.sqs_state = SQSQueueState.DELETED
        self.world.update_resource_state(resource.id, ResourceState.TERMINATED, current_time)
        resource.state_transitions.append(
            SQSStateTransition(state=SQSQueueState.DELETED, timestamp=current_time)
        )

        self._notify_state_change(resource, old_state, ResourceState.TERMINATED, current_time)

    def update_sqs_queue(self, resource_id: str, monthly_requests: int | None = None) -> bool:
        """Update an SQS queue's usage-volume attribute.

        Unlike API Gateway's update, this has no transient state to move through:
        SQS has no UPDATING state, so the change is applied synchronously.

        Args:
            resource_id: The ID (ARN) of the queue to update.
            monthly_requests: New estimated monthly API requests for cost calculation.

        Returns:
            True if the update was applied, False otherwise (not found, wrong
            type, or not ACTIVE).
        """
        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, SQSQueueResource):
            logger.warning(
                "update_sqs_queue: resource %s not found or not an SQSQueueResource", resource_id
            )
            return False

        if resource.sqs_state != SQSQueueState.ACTIVE:
            logger.warning(
                "update_sqs_queue: resource %s in state %s, expected ACTIVE",
                resource_id,
                resource.sqs_state,
            )
            return False

        current_time = self._get_simulation_time()

        if monthly_requests is not None:
            resource.monthly_requests = monthly_requests
            self._demand_rebase(resource, "monthly_requests")
        self._record_billing_change(resource, current_time)

        self._notify_state_change(
            resource, ResourceState.ACTIVE, ResourceState.ACTIVE, current_time
        )

        return True
