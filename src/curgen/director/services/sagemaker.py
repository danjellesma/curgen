"""FluxDirector mixin: Amazon SageMaker resource lifecycle methods.

SageMakerDirectorMixin is mixed into curgen.director.core.FluxDirector alongside the
other per-service mixins; it inherits DirectorCoreMixin for the shared
attributes/helpers (self.world, self.pricing_loader, self._notify_state_change,
etc.) set up in FluxDirector.__init__.

Three resource types bill by the instance hour:

* A real-time endpoint bills from InService until it is deleted, used or not.
* A notebook instance bills while InService and stops billing while Stopped.
* A job bills while InProgress and ends on its own after its declared duration.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import simpy

from curgen.models import (
    ResourceState,
    SageMakerEndpointResource,
    SageMakerJobResource,
    SageMakerJobType,
    SageMakerNotebookResource,
    SageMakerResource,
    SageMakerState,
    SageMakerStateTransition,
)

if TYPE_CHECKING:
    from collections.abc import Generator

from curgen.director.core import DirectorCoreMixin
from curgen.naming import friendly_name

logger = logging.getLogger(__name__)

_SECONDS_PER_HOUR = 3600


class SageMakerDirectorMixin(DirectorCoreMixin):
    # ========== Shared SageMaker Helpers ==========

    def _generate_sagemaker_arn(
        self, resource_path: str, name: str, account_id: str, region: str
    ) -> str:
        """Generate the ARN of a SageMaker resource.

        Args:
            resource_path: AWS's resource path (e.g. 'endpoint', 'training-job').
            name: Name of the resource.
            account_id: The AWS account ID.
            region: The AWS region.

        Returns:
            The full ARN.
        """
        return f"arn:aws:sagemaker:{region}:{account_id}:{resource_path}/{name}"

    def _enter_sagemaker_state(
        self,
        resource: SageMakerResource,
        sagemaker_state: SageMakerState,
        state: ResourceState,
    ) -> None:
        """Move a resource to a new state, record it and notify the observers."""
        current_time = self._get_simulation_time()
        old_state = resource.state
        resource.sagemaker_state = sagemaker_state
        self.world.update_resource_state(resource.id, state, current_time)
        resource.state_transitions.append(
            SageMakerStateTransition(state=sagemaker_state, timestamp=current_time)
        )
        self._notify_state_change(resource, old_state, state, current_time)

    def _add_sagemaker_resource(self, resource: SageMakerResource) -> None:
        """Add a new resource to the world in its first state and notify the observers."""
        resource.state_transitions.append(
            SageMakerStateTransition(state=resource.sagemaker_state, timestamp=resource.created_at)
        )
        self.world.add_resource(resource)
        self.total_resources_created += 1
        self._notify_state_change(resource, resource.state, resource.state, resource.created_at)

    def _schedule_sagemaker_transition(
        self,
        resource_id: str,
        delay_seconds: int,
        expected: SageMakerState,
        sagemaker_state: SageMakerState,
        state: ResourceState,
    ) -> None:
        """Move a resource on after a delay, if it is still in the expected state."""
        self.env.process(
            self._transition_sagemaker(resource_id, delay_seconds, expected, sagemaker_state, state)
        )

    def _transition_sagemaker(
        self,
        resource_id: str,
        delay_seconds: int,
        expected: SageMakerState,
        sagemaker_state: SageMakerState,
        state: ResourceState,
    ) -> Generator[simpy.Event]:
        """SimPy process behind :meth:`_schedule_sagemaker_transition`."""
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, SageMakerResource):
            logger.warning(
                "Resource %s not found or wrong type for SageMaker transition", resource_id
            )
            return
        if resource.sagemaker_state != expected:
            # A job stopped early leaves its completion timer behind.
            logger.debug(
                "Resource %s in state %s, expected %s",
                resource_id,
                resource.sagemaker_state,
                expected,
            )
            return
        self._enter_sagemaker_state(resource, sagemaker_state, state)

    def _get_sagemaker_in_state[ResourceT: SageMakerResource](
        self,
        caller: str,
        resource_id: str,
        resource_class: type[ResourceT],
        allowed: tuple[SageMakerState, ...],
    ) -> ResourceT | None:
        """Return the resource if it exists and is in an allowed state, else log why not."""
        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, resource_class):
            logger.warning(
                "%s: resource %s not found or not a %s",
                caller,
                resource_id,
                resource_class.__name__,
            )
            return None
        if resource.sagemaker_state not in allowed:
            logger.warning(
                "%s: resource %s in state %s, expected %s",
                caller,
                resource_id,
                resource.sagemaker_state,
                " or ".join(allowed),
            )
            return None
        return resource

    # ========== SageMaker Endpoint Methods ==========

    def create_sagemaker_endpoint(
        self,
        endpoint_name: str,
        account_id: str,
        region: str,
        instance_type: str = "ml.m5.xlarge",
        instance_count: int = 1,
        tags: dict[str, str] | None = None,
    ) -> str:
        """Create a real-time inference endpoint.

        The endpoint starts in CREATING and bills from IN_SERVICE until it is
        deleted, whether or not anything calls it.

        Args:
            endpoint_name: Name of the endpoint.
            account_id: AWS account ID for the endpoint.
            region: AWS region for the endpoint.
            instance_type: ML instance type (e.g. 'ml.m5.xlarge').
            instance_count: Number of instances behind the endpoint.
            tags: Optional tags to apply to the endpoint.

        Returns:
            The resource ID (ARN) of the new endpoint.
        """
        resource = SageMakerEndpointResource(
            id=self._generate_sagemaker_arn("endpoint", endpoint_name, account_id, region),
            account_id=account_id,
            region=region,
            state=ResourceState.CREATING,
            created_at=self._get_simulation_time(),
            tags=tags or {},
            endpoint_name=endpoint_name,
            instance_type=instance_type,
            instance_count=instance_count,
            sagemaker_state=SageMakerState.CREATING,
        )
        self._add_sagemaker_resource(resource)
        # AWS takes several minutes to bring an endpoint up.
        self._schedule_sagemaker_transition(
            resource.id,
            self.world.random.randint(180, 480),
            SageMakerState.CREATING,
            SageMakerState.IN_SERVICE,
            ResourceState.ACTIVE,
        )
        return resource.id

    def update_sagemaker_endpoint(
        self,
        resource_id: str,
        instance_type: str | None = None,
        instance_count: int | None = None,
    ) -> bool:
        """Move an endpoint to another instance type or count.

        AWS keeps the endpoint serving while it updates, so it bills throughout.

        Args:
            resource_id: The ID (ARN) of the endpoint to update.
            instance_type: New ML instance type (optional).
            instance_count: New number of instances (optional).

        Returns:
            True if the update was initiated, False otherwise.
        """
        resource = self._get_sagemaker_in_state(
            "update_sagemaker_endpoint",
            resource_id,
            SageMakerEndpointResource,
            (SageMakerState.IN_SERVICE,),
        )
        if resource is None:
            return False

        # Write the new priced attributes *before* notifying, so the update's
        # cost delta lands at the request rather than at completion.
        if instance_type is not None:
            resource.instance_type = instance_type
        if instance_count is not None:
            resource.instance_count = instance_count
        self._enter_sagemaker_state(resource, SageMakerState.UPDATING, ResourceState.UPDATING)
        self._schedule_sagemaker_transition(
            resource_id,
            self.world.random.randint(180, 480),
            SageMakerState.UPDATING,
            SageMakerState.IN_SERVICE,
            ResourceState.ACTIVE,
        )
        return True

    def delete_sagemaker_endpoint(self, resource_id: str) -> bool:
        """Delete an endpoint, which ends its billing.

        Args:
            resource_id: The ID (ARN) of the endpoint to delete.

        Returns:
            True if deletion was initiated, False otherwise.
        """
        return self._delete_sagemaker_resource(
            "delete_sagemaker_endpoint",
            resource_id,
            SageMakerEndpointResource,
            SageMakerState.IN_SERVICE,
        )

    def _delete_sagemaker_resource(
        self,
        caller: str,
        resource_id: str,
        resource_class: type[SageMakerResource],
        required: SageMakerState,
    ) -> bool:
        """Delete an endpoint or notebook instance that is in the state AWS requires."""
        resource = self._get_sagemaker_in_state(caller, resource_id, resource_class, (required,))
        if resource is None:
            return False
        self._enter_sagemaker_state(resource, SageMakerState.DELETING, ResourceState.DELETING)
        self._schedule_sagemaker_transition(
            resource_id,
            self.world.random.randint(30, 90),
            SageMakerState.DELETING,
            SageMakerState.DELETED,
            ResourceState.TERMINATED,
        )
        return True

    # ========== SageMaker Notebook Instance Methods ==========

    def create_sagemaker_notebook(
        self,
        notebook_name: str,
        account_id: str,
        region: str,
        instance_type: str = "ml.t3.medium",
        tags: dict[str, str] | None = None,
    ) -> str:
        """Create a notebook instance, which bills while it is in service.

        Args:
            notebook_name: Name of the notebook instance.
            account_id: AWS account ID for the notebook instance.
            region: AWS region for the notebook instance.
            instance_type: ML instance type (e.g. 'ml.t3.medium').
            tags: Optional tags to apply to the notebook instance.

        Returns:
            The resource ID (ARN) of the new notebook instance.
        """
        resource = SageMakerNotebookResource(
            id=self._generate_sagemaker_arn("notebook-instance", notebook_name, account_id, region),
            account_id=account_id,
            region=region,
            state=ResourceState.PENDING,
            created_at=self._get_simulation_time(),
            tags=tags or {},
            notebook_name=notebook_name,
            instance_type=instance_type,
            sagemaker_state=SageMakerState.PENDING,
        )
        self._add_sagemaker_resource(resource)
        self._schedule_notebook_in_service(resource.id)
        return resource.id

    def _schedule_notebook_in_service(self, resource_id: str) -> None:
        """Bring a pending notebook instance into service after AWS's usual wait."""
        self._schedule_sagemaker_transition(
            resource_id,
            self.world.random.randint(120, 300),
            SageMakerState.PENDING,
            SageMakerState.IN_SERVICE,
            ResourceState.ACTIVE,
        )

    def stop_sagemaker_notebook(self, resource_id: str) -> bool:
        """Stop a notebook instance, which ends its instance-hour billing.

        Args:
            resource_id: The ID (ARN) of the notebook instance to stop.

        Returns:
            True if the stop was initiated, False otherwise.
        """
        return self._stop_sagemaker_resource(
            "stop_sagemaker_notebook",
            resource_id,
            SageMakerNotebookResource,
            SageMakerState.IN_SERVICE,
            ResourceState.STOPPED,
        )

    def _stop_sagemaker_resource(
        self,
        caller: str,
        resource_id: str,
        resource_class: type[SageMakerResource],
        required: SageMakerState,
        final_state: ResourceState,
    ) -> bool:
        """Stop a running notebook instance or job."""
        resource = self._get_sagemaker_in_state(caller, resource_id, resource_class, (required,))
        if resource is None:
            return False
        self._enter_sagemaker_state(resource, SageMakerState.STOPPING, ResourceState.STOPPING)
        self._schedule_sagemaker_transition(
            resource_id,
            self.world.random.randint(30, 90),
            SageMakerState.STOPPING,
            SageMakerState.STOPPED,
            final_state,
        )
        return True

    def start_sagemaker_notebook(self, resource_id: str) -> bool:
        """Start a stopped notebook instance.

        Args:
            resource_id: The ID (ARN) of the notebook instance to start.

        Returns:
            True if the start was initiated, False otherwise.
        """
        resource = self._get_sagemaker_in_state(
            "start_sagemaker_notebook",
            resource_id,
            SageMakerNotebookResource,
            (SageMakerState.STOPPED,),
        )
        if resource is None:
            return False
        self._enter_sagemaker_state(resource, SageMakerState.PENDING, ResourceState.PENDING)
        self._schedule_notebook_in_service(resource_id)
        return True

    def update_sagemaker_notebook(self, resource_id: str, instance_type: str | None = None) -> bool:
        """Change a stopped notebook instance's type.

        AWS refuses to update a notebook instance that is running, and leaves it
        stopped when the update finishes.

        Args:
            resource_id: The ID (ARN) of the notebook instance to update.
            instance_type: New ML instance type (optional).

        Returns:
            True if the update was initiated, False otherwise.
        """
        resource = self._get_sagemaker_in_state(
            "update_sagemaker_notebook",
            resource_id,
            SageMakerNotebookResource,
            (SageMakerState.STOPPED,),
        )
        if resource is None:
            return False
        if instance_type is not None:
            resource.instance_type = instance_type
        self._enter_sagemaker_state(resource, SageMakerState.STOPPED, ResourceState.STOPPED)
        return True

    def delete_sagemaker_notebook(self, resource_id: str) -> bool:
        """Delete a stopped notebook instance. AWS refuses while it is running.

        Args:
            resource_id: The ID (ARN) of the notebook instance to delete.

        Returns:
            True if deletion was initiated, False otherwise.
        """
        return self._delete_sagemaker_resource(
            "delete_sagemaker_notebook",
            resource_id,
            SageMakerNotebookResource,
            SageMakerState.STOPPED,
        )

    # ========== SageMaker Job Methods ==========

    def _generate_sagemaker_job_name(self, base_name: str | None, job_type: str) -> str:
        """Generate a job name that no earlier job used.

        AWS keeps a finished job's name for good, so a configured name is a base
        name and always gets a suffix, as the SageMaker SDK does.

        Args:
            base_name: Base name for the job, or None for a generated one.
            job_type: 'training', 'processing' or 'transform'.

        Returns:
            A unique job name.
        """
        if base_name:
            return f"{base_name}-{self.world.random.randbytes(4).hex()}"
        return friendly_name(self.world.random.randint(100000, 999999), f"sagemaker-{job_type}")

    def create_sagemaker_job(
        self,
        job_name: str,
        duration_hours: int,
        account_id: str,
        region: str,
        job_type: SageMakerJobType = "training",
        instance_type: str = "ml.m5.xlarge",
        instance_count: int = 1,
        tags: dict[str, str] | None = None,
    ) -> str:
        """Create a training, processing or batch transform job.

        The job bills only while it runs. Starting up is not billed, and it
        completes on its own after ``duration_hours``.

        Args:
            job_name: Name of the job.
            duration_hours: Hours the job runs.
            account_id: AWS account ID for the job.
            region: AWS region for the job.
            job_type: 'training', 'processing' or 'transform'.
            instance_type: ML instance type (e.g. 'ml.m5.xlarge').
            instance_count: Number of instances the job runs on.
            tags: Optional tags to apply to the job.

        Returns:
            The resource ID (ARN) of the new job.
        """
        resource = SageMakerJobResource(
            id=self._generate_sagemaker_arn(f"{job_type}-job", job_name, account_id, region),
            account_id=account_id,
            region=region,
            state=ResourceState.PENDING,
            created_at=self._get_simulation_time(),
            tags=tags or {},
            job_name=job_name,
            job_type=job_type,
            duration_hours=duration_hours,
            instance_type=instance_type,
            instance_count=instance_count,
            sagemaker_state=SageMakerState.STARTING,
        )
        self._add_sagemaker_resource(resource)
        self.env.process(
            self._run_sagemaker_job(
                resource.id, self.world.random.randint(120, 300), duration_hours
            )
        )
        return resource.id

    def _run_sagemaker_job(
        self, resource_id: str, startup_seconds: int, duration_hours: int
    ) -> Generator[simpy.Event]:
        """SimPy process that starts a job and completes it after its duration."""
        yield from self._transition_sagemaker(
            resource_id,
            startup_seconds,
            SageMakerState.STARTING,
            SageMakerState.IN_PROGRESS,
            ResourceState.ACTIVE,
        )
        yield from self._transition_sagemaker(
            resource_id,
            duration_hours * _SECONDS_PER_HOUR,
            SageMakerState.IN_PROGRESS,
            SageMakerState.COMPLETED,
            ResourceState.TERMINATED,
        )

    def stop_sagemaker_job(self, resource_id: str) -> bool:
        """Stop a running job before its duration is up, which ends its billing.

        A stopped job cannot be started again, so it ends TERMINATED.

        Args:
            resource_id: The ID (ARN) of the job to stop.

        Returns:
            True if the stop was initiated, False otherwise.
        """
        return self._stop_sagemaker_resource(
            "stop_sagemaker_job",
            resource_id,
            SageMakerJobResource,
            SageMakerState.IN_PROGRESS,
            ResourceState.TERMINATED,
        )
