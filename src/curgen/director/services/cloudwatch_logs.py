"""FluxDirector mixin: cloudwatch_logs resource lifecycle methods.

Split out of the former monolithic director.py.
CloudWatchLogsDirectorMixin is mixed into curgen.director.core.FluxDirector alongside the
other per-service mixins; it inherits DirectorCoreMixin for the shared
attributes/helpers (self.world, self.pricing_loader, self._notify_state_change,
etc.) set up in FluxDirector.__init__.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import simpy

from curgen.models import (
    CloudWatchLogsResource,
    CloudWatchLogsState,
    CloudWatchLogsStateTransition,
    ResourceState,
)

if TYPE_CHECKING:
    from collections.abc import Generator

from curgen.director.core import DirectorCoreMixin
from curgen.naming import friendly_name

logger = logging.getLogger(__name__)


class CloudWatchLogsDirectorMixin(DirectorCoreMixin):
    # ========== CloudWatch Logs Methods ==========

    def _generate_log_group_arn(
        self,
        log_group_name: str,
        account_id: str,
        region: str,
    ) -> str:
        """Generate an ARN for a CloudWatch Logs log group.

        Args:
            log_group_name: The log group name.
            account_id: The AWS account ID.
            region: The AWS region.

        Returns:
            The full log group ARN.
        """
        return f"arn:aws:logs:{region}:{account_id}:log-group:{log_group_name}"

    def _generate_log_group_name(self, base_name: str | None = None) -> str:
        """Generate a unique CloudWatch Logs log group name.

        Args:
            base_name: Optional base name for the log group.

        Returns:
            A unique log group name.
        """
        raw = self.world.random.randbytes(4)
        suffix = raw.hex()
        if base_name:
            return f"/aws/lambda/{base_name}-{suffix}"
        return friendly_name(int.from_bytes(raw, "big"), "log-group")

    def create_log_group(
        self,
        log_group_name: str,
        account_id: str,
        region: str,
        tags: dict[str, str] | None = None,
        retention_days: int | None = None,
        kms_key_id: str | None = None,
        stored_bytes: int = 0,
        ingested_bytes_per_month: int = 0,
    ) -> str:
        """Create a new CloudWatch Logs log group.

        Creates a new CloudWatchLogsResource in CREATING state, adds it to the world state,
        notifies observers, and schedules the transition to ACTIVE state.

        Args:
            log_group_name: Name of the CloudWatch Logs log group.
            account_id: AWS account ID for the log group.
            region: AWS region for the log group.
            tags: Optional tags to apply to the log group.
            retention_days: Log retention period in days (None means never expire).
            kms_key_id: KMS key ID for encryption (optional).
            stored_bytes: Initial stored bytes for cost calculation.
            ingested_bytes_per_month: Estimated monthly log ingestion in bytes.

        Returns:
            The resource ID (ARN) of the newly created log group.
        """
        log_group_arn = self._generate_log_group_arn(log_group_name, account_id, region)
        current_time = self._get_simulation_time()

        resource = CloudWatchLogsResource(
            id=log_group_arn,
            resource_type="cloudwatchlogs",
            account_id=account_id,
            region=region,
            state=ResourceState.CREATING,
            created_at=current_time,
            tags=tags or {},
            log_group_name=log_group_name,
            log_group_arn=log_group_arn,
            retention_days=retention_days,
            kms_key_id=kms_key_id,
            stored_bytes=stored_bytes,
            ingested_bytes_per_month=ingested_bytes_per_month,
            logs_state=CloudWatchLogsState.CREATING,
        )

        resource.state_transitions.append(
            CloudWatchLogsStateTransition(
                state=CloudWatchLogsState.CREATING, timestamp=current_time
            )
        )

        self.world.add_resource(resource)
        self.total_resources_created += 1

        self._notify_state_change(
            resource, ResourceState.CREATING, ResourceState.CREATING, current_time
        )

        # CloudWatch Logs log groups are created almost instantly (1-5 seconds)
        delay_seconds = self.world.random.randint(1, 5)
        self.env.process(self._transition_cloudwatchlogs_to_active(log_group_arn, delay_seconds))

        return log_group_arn

    def _transition_cloudwatchlogs_to_active(
        self, resource_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to transition a CloudWatch Logs log group from CREATING to ACTIVE."""
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, CloudWatchLogsResource):
            logger.warning(
                "Resource %s not found or wrong type for CloudWatchLogs transition", resource_id
            )
            return

        if resource.logs_state != CloudWatchLogsState.CREATING:
            logger.debug("Resource %s in unexpected state %s", resource_id, resource.logs_state)
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.logs_state = CloudWatchLogsState.ACTIVE
        self.world.update_resource_state(resource.id, ResourceState.ACTIVE, current_time)
        resource.state_transitions.append(
            CloudWatchLogsStateTransition(state=CloudWatchLogsState.ACTIVE, timestamp=current_time)
        )

        self._notify_state_change(resource, old_state, ResourceState.ACTIVE, current_time)

    def delete_log_group(self, resource_id: str) -> bool:
        """Delete a CloudWatch Logs log group.

        Transitions the log group from ACTIVE to DELETING to DELETED states.
        Only ACTIVE log groups can be deleted.

        Args:
            resource_id: The ID (ARN) of the log group to delete.

        Returns:
            True if deletion was initiated, False otherwise.
        """
        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, CloudWatchLogsResource):
            logger.warning(
                "delete_log_group: resource %s not found or not a CloudWatchLogsResource",
                resource_id,
            )
            return False

        if resource.logs_state != CloudWatchLogsState.ACTIVE:
            logger.warning(
                "delete_log_group: resource %s in state %s, expected ACTIVE",
                resource_id,
                resource.logs_state,
            )
            return False

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.logs_state = CloudWatchLogsState.DELETING
        self.world.update_resource_state(resource.id, ResourceState.DELETING, current_time)
        resource.state_transitions.append(
            CloudWatchLogsStateTransition(
                state=CloudWatchLogsState.DELETING, timestamp=current_time
            )
        )
        self._notify_state_change(resource, old_state, ResourceState.DELETING, current_time)

        # CloudWatch Logs log group deletion is nearly instant (1-3 seconds)
        delay_seconds = self.world.random.randint(1, 3)
        self.env.process(self._transition_cloudwatchlogs_to_deleted(resource_id, delay_seconds))

        return True

    def _transition_cloudwatchlogs_to_deleted(
        self, resource_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to transition a CloudWatch Logs log group from DELETING to DELETED."""
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, CloudWatchLogsResource):
            logger.warning(
                "Resource %s not found or wrong type for CloudWatchLogs transition", resource_id
            )
            return

        if resource.logs_state != CloudWatchLogsState.DELETING:
            logger.warning("Resource %s in unexpected state %s", resource_id, resource.logs_state)
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.logs_state = CloudWatchLogsState.DELETED
        self.world.update_resource_state(resource.id, ResourceState.TERMINATED, current_time)
        resource.state_transitions.append(
            CloudWatchLogsStateTransition(state=CloudWatchLogsState.DELETED, timestamp=current_time)
        )

        self._notify_state_change(resource, old_state, ResourceState.TERMINATED, current_time)

    def update_log_group_retention(self, resource_id: str, retention_days: int | None) -> bool:
        """Update the retention policy of a CloudWatch Logs log group.

        Args:
            resource_id: The ID (ARN) of the log group to update.
            retention_days: New retention period in days (None means never expire).

        Returns:
            True if update was successful, False otherwise.
        """
        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, CloudWatchLogsResource):
            logger.warning(
                "update_log_group_retention: resource %s not found or not a CloudWatchLogsResource",
                resource_id,
            )
            return False

        if resource.logs_state != CloudWatchLogsState.ACTIVE:
            logger.warning(
                "update_log_group_retention: resource %s in state %s, expected ACTIVE",
                resource_id,
                resource.logs_state,
            )
            return False

        current_time = self._get_simulation_time()
        old_tags = dict(resource.tags)

        # Update retention
        resource.retention_days = retention_days

        # Notify via tag change (similar to how other services notify of updates)
        new_tags = {**old_tags, "_retention_updated": str(retention_days)}
        resource.tags = new_tags
        self._notify_tag_change(resource, old_tags, new_tags, current_time)
        resource.tags = old_tags

        return True
