"""FluxDirector mixin: sns resource lifecycle methods.

Split out of the former monolithic director.py.
SNSDirectorMixin is mixed into curgen.director.core.FluxDirector alongside the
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
    SNSStateTransition,
    SNSTopicResource,
    SNSTopicState,
)

if TYPE_CHECKING:
    from collections.abc import Generator

from curgen.director.core import DirectorCoreMixin

logger = logging.getLogger(__name__)


class SNSDirectorMixin(DirectorCoreMixin):
    # ========== SNS Topic Methods ==========

    def _generate_sns_topic_name(self, base_name: str | None = None) -> str:
        """Generate a unique SNS topic name.

        Args:
            base_name: Optional base name for the topic.

        Returns:
            A unique topic name.
        """
        suffix = self.world.random.randbytes(4).hex()
        if base_name:
            return f"{base_name}-{suffix}"
        return f"topic-{suffix}"

    def _generate_sns_topic_arn(
        self,
        topic_name: str,
        account_id: str,
        region: str,
    ) -> str:
        """Generate an ARN for an SNS topic.

        Args:
            topic_name: The topic name.
            account_id: The AWS account ID.
            region: The AWS region.

        Returns:
            The full topic ARN.
        """
        return f"arn:aws:sns:{region}:{account_id}:{topic_name}"

    def create_sns_topic(
        self,
        topic_name: str,
        account_id: str,
        region: str,
        tags: dict[str, str] | None = None,
        display_name: str = "",
        fifo_topic: bool = False,
        content_based_deduplication: bool = False,
        kms_master_key_id: str | None = None,
        monthly_notifications: int = 100000,
    ) -> str:
        """Create a new SNS topic.

        Creates a new SNSTopicResource in CREATING state, adds it to the world state,
        notifies observers, and schedules the transition to ACTIVE state.

        Args:
            topic_name: Name of the SNS topic.
            account_id: AWS account ID for the topic.
            region: AWS region for the topic.
            tags: Optional tags to apply to the topic.
            display_name: Display name for SMS subscriptions.
            fifo_topic: Whether this is a FIFO topic.
            content_based_deduplication: Whether content-based deduplication is enabled.
            kms_master_key_id: KMS key ID for server-side encryption.
            monthly_notifications: Estimated monthly notifications for cost calculation.

        Returns:
            The resource ID (ARN) of the newly created topic.
        """
        # FIFO topics must have .fifo suffix
        actual_topic_name = topic_name
        if fifo_topic and not topic_name.endswith(".fifo"):
            actual_topic_name = f"{topic_name}.fifo"

        topic_arn = self._generate_sns_topic_arn(actual_topic_name, account_id, region)
        current_time = self._get_simulation_time()

        resource = SNSTopicResource(
            id=topic_arn,
            resource_type="sns",
            account_id=account_id,
            region=region,
            state=ResourceState.CREATING,
            created_at=current_time,
            tags=tags or {},
            topic_name=actual_topic_name,
            topic_arn=topic_arn,
            display_name=display_name,
            fifo_topic=fifo_topic,
            content_based_deduplication=content_based_deduplication,
            kms_master_key_id=kms_master_key_id,
            monthly_notifications=monthly_notifications,
            sns_state=SNSTopicState.CREATING,
        )

        resource.state_transitions.append(
            SNSStateTransition(state=SNSTopicState.CREATING, timestamp=current_time)
        )

        self.world.add_resource(resource)
        self.total_resources_created += 1

        self._notify_state_change(
            resource, ResourceState.CREATING, ResourceState.CREATING, current_time
        )

        # SNS topic creation is very fast
        delay_seconds = self.world.random.randint(1, 3)
        self.env.process(self._transition_sns_to_active(resource.id, delay_seconds))

        return resource.id

    def _transition_sns_to_active(
        self, resource_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to transition an SNS topic from CREATING to ACTIVE."""
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, SNSTopicResource):
            logger.warning(
                "Resource %s not found or wrong type for SNSTopic transition", resource_id
            )
            return

        if resource.sns_state != SNSTopicState.CREATING:
            logger.debug("Resource %s in unexpected state %s", resource_id, resource.sns_state)
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.sns_state = SNSTopicState.ACTIVE
        self.world.update_resource_state(resource.id, ResourceState.ACTIVE, current_time)
        resource.state_transitions.append(
            SNSStateTransition(state=SNSTopicState.ACTIVE, timestamp=current_time)
        )

        self._notify_state_change(resource, old_state, ResourceState.ACTIVE, current_time)

    def delete_sns_topic(self, resource_id: str) -> bool:
        """Delete an SNS topic.

        Transitions the topic from ACTIVE to DELETING to DELETED states.
        Only ACTIVE topics can be deleted.

        Args:
            resource_id: The ID (ARN) of the topic to delete.

        Returns:
            True if deletion was initiated, False otherwise.
        """
        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, SNSTopicResource):
            logger.warning(
                "delete_sns_topic: resource %s not found or not an SNSTopicResource", resource_id
            )
            return False

        if resource.sns_state != SNSTopicState.ACTIVE:
            logger.warning(
                "delete_sns_topic: resource %s in state %s, expected ACTIVE",
                resource_id,
                resource.sns_state,
            )
            return False

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.sns_state = SNSTopicState.DELETING
        self.world.update_resource_state(resource.id, ResourceState.DELETING, current_time)
        resource.state_transitions.append(
            SNSStateTransition(state=SNSTopicState.DELETING, timestamp=current_time)
        )
        self._notify_state_change(resource, old_state, ResourceState.DELETING, current_time)

        # SNS topic deletion is nearly instant
        delay_seconds = self.world.random.randint(1, 3)
        self.env.process(self._transition_sns_to_deleted(resource_id, delay_seconds))

        return True

    def _transition_sns_to_deleted(
        self, resource_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to transition an SNS topic from DELETING to DELETED."""
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, SNSTopicResource):
            logger.warning(
                "Resource %s not found or wrong type for SNSTopic transition", resource_id
            )
            return

        if resource.sns_state != SNSTopicState.DELETING:
            logger.warning("Resource %s in unexpected state %s", resource_id, resource.sns_state)
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.sns_state = SNSTopicState.DELETED
        self.world.update_resource_state(resource.id, ResourceState.TERMINATED, current_time)
        resource.state_transitions.append(
            SNSStateTransition(state=SNSTopicState.DELETED, timestamp=current_time)
        )

        self._notify_state_change(resource, old_state, ResourceState.TERMINATED, current_time)

    def update_sns_topic(
        self,
        resource_id: str,
        monthly_notifications: int | None = None,
    ) -> bool:
        """Update an SNS topic's usage-volume attribute.

        Changes the estimated monthly notifications for an existing topic,
        which affects its billing. This is a synchronous update with no
        transient state change (SNS has no UPDATING state).

        Args:
            resource_id: The ID (ARN) of the topic to update.
            monthly_notifications: New estimated monthly notifications for cost
                calculation.

        Returns:
            True if the update was successful, False otherwise.
        """
        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, SNSTopicResource):
            logger.warning(
                "update_sns_topic: resource %s not found or not an SNSTopicResource",
                resource_id,
            )
            return False

        if resource.sns_state != SNSTopicState.ACTIVE:
            logger.warning(
                "update_sns_topic: resource %s in state %s, expected ACTIVE",
                resource_id,
                resource.sns_state,
            )
            return False

        current_time = self._get_simulation_time()

        if monthly_notifications is not None:
            resource.monthly_notifications = monthly_notifications
            self._demand_rebase(resource, "monthly_notifications")
        self._record_billing_change(resource, current_time)

        self._notify_state_change(
            resource, ResourceState.ACTIVE, ResourceState.ACTIVE, current_time
        )

        return True
