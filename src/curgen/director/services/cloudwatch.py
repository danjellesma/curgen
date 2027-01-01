"""FluxDirector mixin: CloudWatch custom metric, alarm and dashboard lifecycle methods.

Log groups, which bill under the same AWS product, are in
:mod:`curgen.director.services.cloudwatch_logs`. CloudWatchDirectorMixin is mixed into
curgen.director.core.FluxDirector alongside the other per-service mixins; it inherits
DirectorCoreMixin for the shared attributes/helpers (self.world, self._notify_state_change,
etc.) set up in FluxDirector.__init__.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import simpy

from curgen.models import (
    CloudWatchAlarmResource,
    CloudWatchAlarmType,
    CloudWatchDashboardResource,
    CloudWatchMetricGroupResource,
    CloudWatchState,
    CloudWatchStateTransition,
    ResourceState,
)

if TYPE_CHECKING:
    from collections.abc import Generator

from curgen.director.core import DirectorCoreMixin

logger = logging.getLogger(__name__)

_CloudWatchResource = (
    CloudWatchMetricGroupResource | CloudWatchAlarmResource | CloudWatchDashboardResource
)


def metric_group_id(metric_namespace: str, account_id: str, region: str) -> str:
    """Return the ID CURGen gives a metric group. It is not an ARN, because AWS has none."""
    return f"cloudwatch-metrics:{region}:{account_id}:{metric_namespace}"


def alarm_arn(alarm_name: str, account_id: str, region: str) -> str:
    """Return the ARN of a CloudWatch alarm."""
    return f"arn:aws:cloudwatch:{region}:{account_id}:alarm:{alarm_name}"


def dashboard_arn(dashboard_name: str, account_id: str) -> str:
    """Return the ARN of a CloudWatch dashboard, which has no region."""
    return f"arn:aws:cloudwatch::{account_id}:dashboard/{dashboard_name}"


class CloudWatchDirectorMixin(DirectorCoreMixin):
    """Creates, updates and deletes custom metric groups, alarms and dashboards."""

    def create_cloudwatch_metrics(
        self,
        metric_namespace: str,
        account_id: str,
        region: str,
        tags: dict[str, str] | None = None,
        metric_count: int = 10,
        monthly_requests: int = 0,
        monthly_metrics_requested: int = 0,
    ) -> str:
        """Start publishing a group of custom metrics to a namespace.

        Args:
            metric_namespace: Namespace the metrics are published to.
            account_id: AWS account ID the metrics belong to.
            region: AWS region the metrics are published in.
            tags: Optional tags, used by selectors and the ground truth. AWS cannot tag
                metrics, so the bill never shows them.
            metric_count: Custom metrics, counting each unique set of dimensions.
            monthly_requests: PutMetricData requests per month.
            monthly_metrics_requested: Metrics requested through GetMetricData per month.

        Returns:
            The resource ID of the new metric group.
        """
        return self._create_cloudwatch_resource(
            CloudWatchMetricGroupResource(
                id=metric_group_id(metric_namespace, account_id, region),
                account_id=account_id,
                region=region,
                state=ResourceState.CREATING,
                created_at=self._get_simulation_time(),
                tags=tags or {},
                metric_namespace=metric_namespace,
                metric_count=metric_count,
                monthly_requests=monthly_requests,
                monthly_metrics_requested=monthly_metrics_requested,
            )
        )

    def create_cloudwatch_alarm(
        self,
        alarm_name: str,
        account_id: str,
        region: str,
        tags: dict[str, str] | None = None,
        alarm_type: CloudWatchAlarmType = "standard",
        metric_count: int = 1,
    ) -> str:
        """Create a CloudWatch alarm.

        Args:
            alarm_name: Name of the alarm.
            account_id: AWS account ID for the alarm.
            region: AWS region for the alarm.
            tags: Optional tags to apply to the alarm.
            alarm_type: ``"standard"``, ``"high_resolution"`` or ``"composite"``.
            metric_count: Metrics the alarm evaluates. A composite alarm is billed once.

        Returns:
            The resource ID (ARN) of the new alarm.
        """
        return self._create_cloudwatch_resource(
            CloudWatchAlarmResource(
                id=alarm_arn(alarm_name, account_id, region),
                account_id=account_id,
                region=region,
                state=ResourceState.CREATING,
                created_at=self._get_simulation_time(),
                tags=tags or {},
                alarm_name=alarm_name,
                alarm_type=alarm_type,
                metric_count=metric_count,
            )
        )

    def create_cloudwatch_dashboard(
        self,
        dashboard_name: str,
        account_id: str,
        tags: dict[str, str] | None = None,
        metric_count: int = 100,
    ) -> str:
        """Create a CloudWatch dashboard, which belongs to an account but to no region.

        Args:
            dashboard_name: Name of the dashboard.
            account_id: AWS account ID for the dashboard.
            tags: Optional tags to apply to the dashboard.
            metric_count: Metrics the dashboard shows.

        Returns:
            The resource ID (ARN) of the new dashboard.
        """
        return self._create_cloudwatch_resource(
            CloudWatchDashboardResource(
                id=dashboard_arn(dashboard_name, account_id),
                account_id=account_id,
                region="",
                state=ResourceState.CREATING,
                created_at=self._get_simulation_time(),
                tags=tags or {},
                dashboard_name=dashboard_name,
                metric_count=metric_count,
            )
        )

    def update_cloudwatch_metrics(
        self,
        resource_id: str,
        metric_count: int | None = None,
        monthly_requests: int | None = None,
        monthly_metrics_requested: int | None = None,
    ) -> bool:
        """Change how many metrics a group publishes or how many requests are made for it.

        Args:
            resource_id: The ID of the metric group.
            metric_count: New number of custom metrics.
            monthly_requests: New PutMetricData requests per month.
            monthly_metrics_requested: New metrics requested through GetMetricData per month.

        Returns:
            True if the update was applied, False if the group is missing or not active.
        """
        group = self._active_cloudwatch_resource(
            "update_cloudwatch_metrics", resource_id, CloudWatchMetricGroupResource
        )
        if group is None:
            return False
        if metric_count is not None:
            group.metric_count = metric_count
        if monthly_requests is not None:
            group.monthly_requests = monthly_requests
        if monthly_metrics_requested is not None:
            group.monthly_metrics_requested = monthly_metrics_requested
        self._notify_cloudwatch_update(group)
        return True

    def update_cloudwatch_alarm(
        self,
        resource_id: str,
        alarm_type: CloudWatchAlarmType | None = None,
        metric_count: int | None = None,
    ) -> bool:
        """Change an alarm's resolution or the number of metrics it evaluates.

        Args:
            resource_id: The ID (ARN) of the alarm.
            alarm_type: ``"standard"`` or ``"high_resolution"``.
            metric_count: New number of metrics the alarm evaluates.

        Returns:
            True if the update was applied, False if the alarm is missing, not active, or a
            composite alarm, which has neither property and cannot become a metric alarm.
        """
        alarm = self._active_cloudwatch_resource(
            "update_cloudwatch_alarm", resource_id, CloudWatchAlarmResource
        )
        if alarm is None:
            return False
        if "composite" in (alarm.alarm_type, alarm_type):
            logger.warning(
                "update_cloudwatch_alarm: %s cannot change to or from a composite alarm, "
                "nor evaluate metrics as one",
                resource_id,
            )
            return False
        if alarm_type is not None:
            alarm.alarm_type = alarm_type
        if metric_count is not None:
            alarm.metric_count = metric_count
        self._notify_cloudwatch_update(alarm)
        return True

    def update_cloudwatch_dashboard(
        self, resource_id: str, metric_count: int | None = None
    ) -> bool:
        """Change how many metrics a dashboard shows.

        Args:
            resource_id: The ID (ARN) of the dashboard.
            metric_count: New number of metrics the dashboard shows.

        Returns:
            True if the update was applied, False if the dashboard is missing or not active.
        """
        dashboard = self._active_cloudwatch_resource(
            "update_cloudwatch_dashboard", resource_id, CloudWatchDashboardResource
        )
        if dashboard is None:
            return False
        if metric_count is not None:
            dashboard.metric_count = metric_count
        self._notify_cloudwatch_update(dashboard)
        return True

    def delete_cloudwatch_metrics(self, resource_id: str) -> bool:
        """Stop publishing a metric group, returning whether it was active."""
        return self._delete_cloudwatch_resource(
            "delete_cloudwatch_metrics", resource_id, CloudWatchMetricGroupResource
        )

    def delete_cloudwatch_alarm(self, resource_id: str) -> bool:
        """Delete an alarm, returning whether it was active."""
        return self._delete_cloudwatch_resource(
            "delete_cloudwatch_alarm", resource_id, CloudWatchAlarmResource
        )

    def delete_cloudwatch_dashboard(self, resource_id: str) -> bool:
        """Delete a dashboard, returning whether it was active."""
        return self._delete_cloudwatch_resource(
            "delete_cloudwatch_dashboard", resource_id, CloudWatchDashboardResource
        )

    def _create_cloudwatch_resource(self, resource: _CloudWatchResource) -> str:
        """Add a resource in CREATING state and schedule its activation."""
        current_time = resource.created_at
        resource.state_transitions.append(
            CloudWatchStateTransition(state=CloudWatchState.CREATING, timestamp=current_time)
        )
        self.world.add_resource(resource)
        self.total_resources_created += 1
        self._notify_state_change(
            resource, ResourceState.CREATING, ResourceState.CREATING, current_time
        )
        self.env.process(
            self._finish_cloudwatch_transition(
                resource.id,
                self.world.random.randint(1, 5),
                CloudWatchState.CREATING,
                CloudWatchState.ACTIVE,
                ResourceState.ACTIVE,
            )
        )
        return resource.id

    def _active_cloudwatch_resource[T: _CloudWatchResource](
        self, action: str, resource_id: str, resource_class: type[T]
    ) -> T | None:
        """Return the resource if it has the expected type and is active, else warn."""
        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, resource_class):
            logger.warning(
                "%s: resource %s not found or not a %s",
                action,
                resource_id,
                resource_class.__name__,
            )
            return None
        if resource.cloudwatch_state != CloudWatchState.ACTIVE:
            logger.warning(
                "%s: resource %s in state %s, expected ACTIVE",
                action,
                resource_id,
                resource.cloudwatch_state,
            )
            return None
        return resource

    def _notify_cloudwatch_update(self, resource: _CloudWatchResource) -> None:
        """Re-price a resource whose attributes changed. Updates take effect at once."""
        current_time = self._get_simulation_time()
        self._record_billing_change(resource, current_time)
        self._notify_state_change(
            resource, ResourceState.ACTIVE, ResourceState.ACTIVE, current_time
        )

    def _delete_cloudwatch_resource(
        self, action: str, resource_id: str, resource_class: type[_CloudWatchResource]
    ) -> bool:
        """Move an active resource to DELETING and schedule its removal."""
        resource = self._active_cloudwatch_resource(action, resource_id, resource_class)
        if resource is None:
            return False
        self._set_cloudwatch_state(resource, CloudWatchState.DELETING, ResourceState.DELETING)
        self.env.process(
            self._finish_cloudwatch_transition(
                resource_id,
                self.world.random.randint(1, 3),
                CloudWatchState.DELETING,
                CloudWatchState.DELETED,
                ResourceState.TERMINATED,
            )
        )
        return True

    def _finish_cloudwatch_transition(
        self,
        resource_id: str,
        delay_seconds: int,
        expected: CloudWatchState,
        target: CloudWatchState,
        target_state: ResourceState,
    ) -> Generator[simpy.Event]:
        """SimPy process to finish creating or deleting a resource after a delay."""
        yield self.env.timeout(delay_seconds)
        resource = self.world.get_resource(resource_id)
        if not isinstance(resource, _CloudWatchResource) or resource.cloudwatch_state != expected:
            logger.warning("Resource %s is no longer %s", resource_id, expected)
            return
        self._set_cloudwatch_state(resource, target, target_state)

    def _set_cloudwatch_state(
        self, resource: _CloudWatchResource, state: CloudWatchState, resource_state: ResourceState
    ) -> None:
        """Enter a lifecycle state, log it on the resource and notify observers."""
        current_time = self._get_simulation_time()
        old_state = resource.state
        resource.cloudwatch_state = state
        self.world.update_resource_state(resource.id, resource_state, current_time)
        resource.state_transitions.append(
            CloudWatchStateTransition(state=state, timestamp=current_time)
        )
        self._notify_state_change(resource, old_state, resource_state, current_time)
