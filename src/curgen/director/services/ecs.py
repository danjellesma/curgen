"""FluxDirector mixin: ecs resource lifecycle methods.

Split out of the former monolithic director.py.
ECSDirectorMixin is mixed into curgen.director.core.FluxDirector alongside the
other per-service mixins; it inherits DirectorCoreMixin for the shared
attributes/helpers (self.world, self.pricing_loader, self._notify_state_change,
etc.) set up in FluxDirector.__init__.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import simpy

from curgen.models import (
    ECSClusterResource,
    ECSClusterState,
    ECSClusterStateTransition,
    ECSLaunchType,
    ECSServiceResource,
    ECSServiceState,
    ECSServiceStateTransition,
    ECSTaskResource,
    ECSTaskState,
    ECSTaskStateTransition,
    ResourceState,
)

if TYPE_CHECKING:
    from collections.abc import Generator

from curgen.director.core import DirectorCoreMixin

logger = logging.getLogger(__name__)

#: Seconds between a scripted ECS service scale-up and the pending tasks starting.
#: Fixed on purpose: drawing from ``self.world.random`` here would shift the
#: scenario's random stream and change unrelated output.
_ECS_SCALE_UP_DELAY_SECONDS = 20


class ECSDirectorMixin(DirectorCoreMixin):
    # ========== ECS Cluster Methods ==========

    def _generate_ecs_cluster_name(self, base_name: str | None = None) -> str:
        """Generate a unique ECS cluster name."""
        suffix = self.world.random.randbytes(4).hex()
        if base_name:
            return f"{base_name}-{suffix}"
        return f"ecs-cluster-{suffix}"

    def _generate_ecs_cluster_arn(
        self,
        cluster_name: str,
        account_id: str,
        region: str,
    ) -> str:
        """Generate an ARN for an ECS cluster."""
        return f"arn:aws:ecs:{region}:{account_id}:cluster/{cluster_name}"

    def create_ecs_cluster(
        self,
        cluster_name: str,
        account_id: str,
        region: str,
        tags: dict[str, str] | None = None,
        capacity_providers: list[str] | None = None,
    ) -> str:
        """Create a new ECS cluster.

        Args:
            cluster_name: Name of the ECS cluster.
            account_id: AWS account ID.
            region: AWS region.
            tags: Optional tags.
            capacity_providers: List of capacity providers.

        Returns:
            The resource ID (ARN) of the newly created cluster.
        """
        cluster_arn = self._generate_ecs_cluster_arn(cluster_name, account_id, region)
        current_time = self._get_simulation_time()

        resource = ECSClusterResource(
            id=cluster_arn,
            resource_type="ecs_cluster",
            account_id=account_id,
            region=region,
            state=ResourceState.PROVISIONING,
            created_at=current_time,
            tags=tags or {},
            cluster_name=cluster_name,
            cluster_arn=cluster_arn,
            capacity_providers=capacity_providers or ["FARGATE", "FARGATE_SPOT"],
            ecs_state=ECSClusterState.PROVISIONING,
        )

        resource.state_transitions.append(
            ECSClusterStateTransition(state=ECSClusterState.PROVISIONING, timestamp=current_time)
        )

        self.world.add_resource(resource)
        self.total_resources_created += 1

        self._notify_state_change(
            resource, ResourceState.PROVISIONING, ResourceState.PROVISIONING, current_time
        )

        delay_seconds = self.world.random.randint(5, 15)
        self.env.process(self._transition_ecs_cluster_to_active(resource.id, delay_seconds))

        return resource.id

    def _transition_ecs_cluster_to_active(
        self, resource_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to transition an ECS cluster from PROVISIONING to ACTIVE."""
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, ECSClusterResource):
            logger.warning(
                "Resource %s not found or wrong type for ECSCluster transition", resource_id
            )
            return

        if resource.ecs_state != ECSClusterState.PROVISIONING:
            logger.debug("Resource %s in unexpected state %s", resource_id, resource.ecs_state)
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.ecs_state = ECSClusterState.ACTIVE
        self.world.update_resource_state(resource.id, ResourceState.ACTIVE, current_time)
        resource.state_transitions.append(
            ECSClusterStateTransition(state=ECSClusterState.ACTIVE, timestamp=current_time)
        )

        self._notify_state_change(resource, old_state, ResourceState.ACTIVE, current_time)

    def delete_ecs_cluster(self, resource_id: str) -> bool:
        """Delete an ECS cluster."""
        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, ECSClusterResource):
            logger.warning(
                "delete_ecs_cluster: resource %s not found or not an ECSClusterResource",
                resource_id,
            )
            return False

        if resource.ecs_state != ECSClusterState.ACTIVE:
            logger.warning(
                "delete_ecs_cluster: resource %s in state %s, expected ACTIVE",
                resource_id,
                resource.ecs_state,
            )
            return False

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.ecs_state = ECSClusterState.DEPROVISIONING
        resource.state_transitions.append(
            ECSClusterStateTransition(state=ECSClusterState.DEPROVISIONING, timestamp=current_time)
        )
        self._notify_state_change(resource, old_state, ResourceState.STOPPING, current_time)

        delay_seconds = self.world.random.randint(5, 15)
        self.env.process(self._transition_ecs_cluster_to_terminated(resource_id, delay_seconds))

        return True

    def _transition_ecs_cluster_to_terminated(
        self, resource_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to transition an ECS cluster to TERMINATED."""
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, ECSClusterResource):
            logger.warning(
                "Resource %s not found or wrong type for ECSCluster transition", resource_id
            )
            return

        if resource.ecs_state != ECSClusterState.DEPROVISIONING:
            logger.warning("Resource %s in unexpected state %s", resource_id, resource.ecs_state)
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.ecs_state = ECSClusterState.INACTIVE
        self.world.update_resource_state(resource.id, ResourceState.TERMINATED, current_time)
        self._notify_state_change(resource, old_state, ResourceState.TERMINATED, current_time)

    # ========== ECS Service Methods ==========

    def _generate_ecs_service_name(self, base_name: str | None = None) -> str:
        """Generate a unique ECS service name."""
        suffix = self.world.random.randbytes(4).hex()
        if base_name:
            return f"{base_name}-{suffix}"
        return f"service-{suffix}"

    def _generate_ecs_service_arn(
        self,
        cluster_name: str,
        service_name: str,
        account_id: str,
        region: str,
    ) -> str:
        """Generate an ARN for an ECS service."""
        return f"arn:aws:ecs:{region}:{account_id}:service/{cluster_name}/{service_name}"

    def create_ecs_service(
        self,
        cluster_name: str,
        service_name: str,
        task_definition: str,
        desired_count: int,
        launch_type: str,
        cpu: str,
        memory: str,
        account_id: str,
        region: str,
        tags: dict[str, str] | None = None,
    ) -> str:
        """Create a new ECS service.

        Args:
            cluster_name: Name of the parent ECS cluster.
            service_name: Name of the service.
            task_definition: Task definition ARN or family:revision.
            desired_count: Desired number of tasks.
            launch_type: Launch type (FARGATE, EC2).
            cpu: Task CPU units.
            memory: Task memory in MB.
            account_id: AWS account ID.
            region: AWS region.
            tags: Optional tags.

        Returns:
            The resource ID (ARN) of the newly created service.
        """
        service_arn = self._generate_ecs_service_arn(cluster_name, service_name, account_id, region)
        cluster_arn = self._generate_ecs_cluster_arn(cluster_name, account_id, region)
        current_time = self._get_simulation_time()

        launch_type_enum = ECSLaunchType(launch_type)

        resource = ECSServiceResource(
            id=service_arn,
            resource_type="ecs_service",
            account_id=account_id,
            region=region,
            state=ResourceState.ACTIVE,
            created_at=current_time,
            tags=tags or {},
            service_name=service_name,
            service_arn=service_arn,
            cluster_arn=cluster_arn,
            task_definition=task_definition,
            desired_count=desired_count,
            running_count=0,
            pending_count=desired_count,
            launch_type=launch_type_enum,
            ecs_service_state=ECSServiceState.ACTIVE,
        )

        # Store CPU/memory in tags for cost calculation
        resource.tags["_cpu"] = cpu
        resource.tags["_memory"] = memory

        resource.state_transitions.append(
            ECSServiceStateTransition(state=ECSServiceState.ACTIVE, timestamp=current_time)
        )

        self.world.add_resource(resource)
        self.total_resources_created += 1

        self._notify_state_change(
            resource, ResourceState.ACTIVE, ResourceState.ACTIVE, current_time
        )

        # Schedule tasks to become running
        delay_seconds = self.world.random.randint(10, 30)
        self.env.process(self._transition_ecs_service_tasks_running(resource.id, delay_seconds))

        return resource.id

    def _transition_ecs_service_tasks_running(
        self,
        resource_id: str,
        delay_seconds: int,
        *,
        rebase_running_count: bool = False,
    ) -> Generator[simpy.Event]:
        """SimPy process to mark ECS service tasks as running."""
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, ECSServiceResource):
            logger.warning(
                "Resource %s not found or wrong type for ECSService transition", resource_id
            )
            return

        if resource.ecs_service_state != ECSServiceState.ACTIVE:
            # A delete or a previous lifecycle transition can land while tasks are
            # still pending; nothing is left to promote and this is a normal race,
            # not an unexpected state worth a warning.
            logger.debug(
                "Resource %s in state %s, skipping task promotion",
                resource_id,
                resource.ecs_service_state,
            )
            return

        if resource.running_count >= resource.desired_count:
            # A stale timer: an earlier timer, a scale-down or a scripted update
            # already left nothing pending. Do not emit a duplicate billing
            # change or a spurious observer notification.
            resource.pending_count = 0
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        # is_billable() requires running_count > 0 for an ECS service, so this
        # transition is the moment the service starts accruing cost. It used to
        # record the billing change without notifying observers, so ground truth
        # never saw the service start billing: 25 ECS services accounted for
        # the entire unreconciled cost in production_realistic_full.
        resource.running_count = resource.desired_count
        resource.pending_count = 0
        if rebase_running_count:
            # A scale-up promoted running_count to the new desired_count. The
            # demand process must adopt that as the new running baseline or it
            # would pull the service back toward the pre-scale size.
            self._demand_rebase(resource, "running_count")
        self._record_billing_change(resource, current_time)
        self._notify_state_change(resource, old_state, old_state, current_time)

    def delete_ecs_service(self, resource_id: str) -> bool:
        """Delete an ECS service."""
        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, ECSServiceResource):
            logger.warning(
                "delete_ecs_service: resource %s not found or not an ECSServiceResource",
                resource_id,
            )
            return False

        if resource.ecs_service_state != ECSServiceState.ACTIVE:
            logger.warning(
                "delete_ecs_service: resource %s in state %s, expected ACTIVE",
                resource_id,
                resource.ecs_service_state,
            )
            return False

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.ecs_service_state = ECSServiceState.DRAINING
        resource.state_transitions.append(
            ECSServiceStateTransition(state=ECSServiceState.DRAINING, timestamp=current_time)
        )
        self._notify_state_change(resource, old_state, ResourceState.STOPPING, current_time)

        delay_seconds = self.world.random.randint(10, 30)
        self.env.process(self._transition_ecs_service_to_terminated(resource_id, delay_seconds))

        return True

    def _transition_ecs_service_to_terminated(
        self, resource_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to transition an ECS service to TERMINATED."""
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, ECSServiceResource):
            logger.warning(
                "Resource %s not found or wrong type for ECSService transition", resource_id
            )
            return

        if resource.ecs_service_state != ECSServiceState.DRAINING:
            logger.warning(
                "Resource %s in unexpected state %s", resource_id, resource.ecs_service_state
            )
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.ecs_service_state = ECSServiceState.INACTIVE
        resource.running_count = 0
        resource.pending_count = 0
        self.world.update_resource_state(resource.id, ResourceState.TERMINATED, current_time)
        self._notify_state_change(resource, old_state, ResourceState.TERMINATED, current_time)

    def update_ecs_service(
        self,
        resource_id: str,
        desired_count: int | None = None,
    ) -> bool:
        """Update an ECS service."""
        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, ECSServiceResource):
            logger.warning(
                "update_ecs_service: resource %s not found or not an ECSServiceResource",
                resource_id,
            )
            return False

        if resource.ecs_service_state != ECSServiceState.ACTIVE:
            logger.warning(
                "update_ecs_service: resource %s in state %s, expected ACTIVE",
                resource_id,
                resource.ecs_service_state,
            )
            return False

        current_time = self._get_simulation_time()
        old_state = resource.state

        if desired_count is not None:
            old_count = resource.desired_count
            scaled_up = desired_count > old_count
            resource.desired_count = desired_count
            if scaled_up:
                resource.pending_count = max(desired_count - resource.running_count, 0)
            else:
                resource.running_count = min(resource.running_count, desired_count)
                resource.pending_count = max(desired_count - resource.running_count, 0)
            rebased = ["desired_count"]
            if resource.running_count == desired_count:
                rebased.append("running_count")
            self._demand_rebase(resource, *rebased)
        else:
            scaled_up = False

        self._record_billing_change(resource, current_time)

        # An ECS service's billed cost follows running_count, so a resize
        # changes cost without changing the base ResourceState. The tag-change
        # notification below records cost_delta 0.0 by construction, so without
        # this the resize would be invisible to ground truth. Pass old_state for
        # both ends: the base state genuinely does not move.
        self._notify_state_change(resource, old_state, old_state, current_time)

        old_tags = dict(resource.tags)
        self._notify_tag_change(resource, old_tags, resource.tags, current_time)

        if scaled_up:
            # Start scaling the extra pending tasks immediately, but let them come
            # up after a short fixed delay. Using a fixed delay (rather than
            # world.random) keeps the scenario's random stream unchanged.
            self.env.process(
                self._transition_ecs_service_tasks_running(
                    resource_id, _ECS_SCALE_UP_DELAY_SECONDS, rebase_running_count=True
                )
            )

        return True

    # ========== ECS Task Methods ==========

    def _generate_ecs_task_arn(
        self,
        cluster_name: str,
        account_id: str,
        region: str,
    ) -> str:
        """Generate an ARN for an ECS task."""
        task_id = self.world.random.randbytes(16).hex()[:32]
        return f"arn:aws:ecs:{region}:{account_id}:task/{cluster_name}/{task_id}"

    def run_ecs_task(
        self,
        cluster_name: str,
        task_definition: str,
        launch_type: str,
        cpu: str,
        memory: str,
        account_id: str,
        region: str,
        tags: dict[str, str] | None = None,
    ) -> str:
        """Run a standalone ECS task.

        Args:
            cluster_name: Name of the ECS cluster.
            task_definition: Task definition ARN or family:revision.
            launch_type: Launch type (FARGATE, EC2).
            cpu: Task CPU units.
            memory: Task memory in MB.
            account_id: AWS account ID.
            region: AWS region.
            tags: Optional tags.

        Returns:
            The resource ID (ARN) of the newly created task.
        """
        task_arn = self._generate_ecs_task_arn(cluster_name, account_id, region)
        cluster_arn = self._generate_ecs_cluster_arn(cluster_name, account_id, region)
        current_time = self._get_simulation_time()

        launch_type_enum = ECSLaunchType(launch_type)

        resource = ECSTaskResource(
            id=task_arn,
            resource_type="ecs_task",
            account_id=account_id,
            region=region,
            state=ResourceState.PENDING,
            created_at=current_time,
            tags=tags or {},
            task_arn=task_arn,
            task_definition_arn=task_definition,
            cluster_arn=cluster_arn,
            launch_type=launch_type_enum,
            cpu=cpu,
            memory=memory,
            ecs_task_state=ECSTaskState.PROVISIONING,
        )

        resource.state_transitions.append(
            ECSTaskStateTransition(state=ECSTaskState.PROVISIONING, timestamp=current_time)
        )

        self.world.add_resource(resource)
        self.total_resources_created += 1

        self._notify_state_change(
            resource, ResourceState.PENDING, ResourceState.PENDING, current_time
        )

        delay_seconds = self.world.random.randint(5, 15)
        self.env.process(self._transition_ecs_task_to_running(task_arn, delay_seconds))

        return task_arn

    def _transition_ecs_task_to_running(
        self, resource_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to transition an ECS task to RUNNING."""
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, ECSTaskResource):
            logger.warning(
                "Resource %s not found or wrong type for ECSTask transition", resource_id
            )
            return

        if resource.ecs_task_state != ECSTaskState.PROVISIONING:
            logger.debug("Resource %s in unexpected state %s", resource_id, resource.ecs_task_state)
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.ecs_task_state = ECSTaskState.RUNNING
        self.world.update_resource_state(resource.id, ResourceState.RUNNING, current_time)
        resource.started_at = current_time
        resource.state_transitions.append(
            ECSTaskStateTransition(state=ECSTaskState.RUNNING, timestamp=current_time)
        )

        self._notify_state_change(resource, old_state, ResourceState.RUNNING, current_time)

    def stop_ecs_task(self, resource_id: str, reason: str = "USER_STOPPED") -> bool:
        """Stop an ECS task."""
        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, ECSTaskResource):
            logger.warning(
                "stop_ecs_task: resource %s not found or not an ECSTaskResource", resource_id
            )
            return False

        if resource.ecs_task_state not in (
            ECSTaskState.RUNNING,
            ECSTaskState.PENDING,
            ECSTaskState.PROVISIONING,
        ):
            logger.warning(
                "stop_ecs_task: resource %s in state %s, expected RUNNING, PENDING, or PROVISIONING",
                resource_id,
                resource.ecs_task_state,
            )
            return False

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.ecs_task_state = ECSTaskState.STOPPING
        resource.stop_code = reason
        resource.state_transitions.append(
            ECSTaskStateTransition(state=ECSTaskState.STOPPING, timestamp=current_time)
        )
        self._notify_state_change(resource, old_state, ResourceState.STOPPING, current_time)

        delay_seconds = self.world.random.randint(5, 15)
        self.env.process(self._transition_ecs_task_to_stopped(resource_id, delay_seconds))

        return True

    def _transition_ecs_task_to_stopped(
        self, resource_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to transition an ECS task to STOPPED."""
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, ECSTaskResource):
            logger.warning(
                "Resource %s not found or wrong type for ECSTask transition", resource_id
            )
            return

        if resource.ecs_task_state != ECSTaskState.STOPPING:
            logger.warning(
                "Resource %s in unexpected state %s", resource_id, resource.ecs_task_state
            )
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.ecs_task_state = ECSTaskState.STOPPED
        self.world.update_resource_state(resource.id, ResourceState.TERMINATED, current_time)
        resource.stopped_at = current_time
        resource.state_transitions.append(
            ECSTaskStateTransition(state=ECSTaskState.STOPPED, timestamp=current_time)
        )

        self._notify_state_change(resource, old_state, ResourceState.TERMINATED, current_time)
