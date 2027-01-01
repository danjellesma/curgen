"""FluxDirector mixin: AWS Glue resource lifecycle methods.

Spark jobs and crawlers bill only while they run. Each has a daily schedule
(``start_hour_utc``, ``run_every_hours``, ``run_minutes``) and a data processing unit
(DPU) count, and :meth:`GlueDirectorMixin._run_glue_schedules` starts and ends the runs at
each hour tick. Nothing about a run is random. The Data Catalog bills the objects it
stores and the requests it serves for every hour it exists.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import simpy

from curgen.models import (
    GLUE_MIN_CRAWLER_MINUTES,
    GlueCatalogResource,
    GlueCatalogState,
    GlueCatalogStateTransition,
    GlueCrawlerResource,
    GlueCrawlerState,
    GlueCrawlerStateTransition,
    GlueExecutionClass,
    GlueJobResource,
    GlueJobState,
    GlueJobStateTransition,
    ResourceState,
)

if TYPE_CHECKING:
    from collections.abc import Generator
    from datetime import datetime

from curgen.director.core import DirectorCoreMixin

logger = logging.getLogger(__name__)


class GlueDirectorMixin(DirectorCoreMixin):
    # ========== AWS Glue Methods ==========

    def _generate_glue_arn(self, resource: str, account_id: str, region: str) -> str:
        """Generate an ARN for a Glue resource.

        Args:
            resource: The ARN's resource part: ``job/<name>``, ``crawler/<name>`` or
                ``catalog``.
            account_id: The AWS account ID.
            region: The AWS region.

        Returns:
            The full ARN.
        """
        return f"arn:aws:glue:{region}:{account_id}:{resource}"

    def _run_glue_schedules(self, timestamp: datetime) -> None:
        """Start, continue or end every scheduled Glue run for the hour at ``timestamp``.

        Runs after the hour's scripted events, so a run that starts now uses the settings
        they left. A run in progress keeps the DPUs and execution class it started with.
        A resource still being created starts at its next scheduled hour.

        Args:
            timestamp: The start of the hour.
        """
        for resource_id in self._glue_scheduled_ids:
            resource = self.world.resources[resource_id]
            if resource.state != ResourceState.ACTIVE:
                continue
            if isinstance(resource, GlueJobResource):
                before = (resource.active_run_class, resource.billed_dpu_minutes)
            elif isinstance(resource, GlueCrawlerResource):
                before = (GlueExecutionClass.STANDARD, resource.billed_dpu_minutes)
            else:
                continue
            run_class = before[0]
            if resource.starts_at(timestamp.hour):
                resource.active_run_dpus = resource.dpus
                resource.active_run_minutes_left = resource.run_minutes
                if isinstance(resource, GlueJobResource):
                    run_class = resource.active_run_class = resource.execution_class
            else:
                resource.active_run_minutes_left = max(resource.active_run_minutes_left - 60, 0)
            if (run_class, resource.billed_dpu_minutes) == before:
                continue
            with self._change_cause("schedule"):
                self._record_billing_change(resource, timestamp)
                self._notify_state_change(
                    resource, ResourceState.ACTIVE, ResourceState.ACTIVE, timestamp
                )

    def _update_glue_schedule(
        self,
        resource: GlueJobResource | GlueCrawlerResource,
        dpus: int | None,
        start_hour_utc: int | None,
        run_every_hours: int | None,
        run_minutes: int | None,
    ) -> bool:
        """Apply new run settings, unless they would make runs overlap."""
        every = resource.run_every_hours if run_every_hours is None else run_every_hours
        minutes = resource.run_minutes if run_minutes is None else run_minutes
        if minutes > every * 60:
            logger.warning(
                "%s: a %d-minute run every %d hours would overlap the next one",
                resource.id,
                minutes,
                every,
            )
            return False
        resource.run_every_hours = every
        resource.run_minutes = minutes
        if dpus is not None:
            resource.dpus = dpus
        if start_hour_utc is not None:
            resource.start_hour_utc = start_hour_utc
        return True

    def create_glue_job(
        self,
        job_name: str,
        account_id: str,
        region: str,
        execution_class: str = "STANDARD",
        dpus: int = 10,
        start_hour_utc: int = 0,
        run_every_hours: int = 24,
        run_minutes: int = 60,
        tags: dict[str, str] | None = None,
    ) -> str:
        """Create a Glue Spark job, billed per DPU-hour while it runs.

        Args:
            job_name: Name of the job.
            account_id: AWS account ID.
            region: AWS region.
            execution_class: ``STANDARD`` or ``FLEX``.
            dpus: Data processing units each run uses.
            start_hour_utc: UTC hour of the day at which the first run starts.
            run_every_hours: Hours from one start to the next, a divisor of 24.
            run_minutes: Length of each run in minutes.
            tags: Optional resource tags.

        Returns:
            The resource ID (ARN) of the new job.
        """
        arn = self._generate_glue_arn(f"job/{job_name}", account_id, region)
        current_time = self._get_simulation_time()
        resource = GlueJobResource(
            id=arn,
            account_id=account_id,
            region=region,
            state=ResourceState.CREATING,
            created_at=current_time,
            tags=tags or {},
            job_arn=arn,
            job_name=job_name,
            execution_class=GlueExecutionClass(execution_class),
            dpus=dpus,
            start_hour_utc=start_hour_utc,
            run_every_hours=run_every_hours,
            run_minutes=run_minutes,
        )
        resource.state_transitions.append(
            GlueJobStateTransition(state=GlueJobState.CREATING, timestamp=current_time)
        )
        self.world.add_resource(resource)
        self._glue_scheduled_ids.append(resource.id)
        self.total_resources_created += 1
        self._notify_state_change(
            resource, ResourceState.CREATING, ResourceState.CREATING, current_time
        )
        delay_seconds = self.world.random.randint(1, 5)
        self.env.process(
            self._finish_glue_job_transition(
                resource.id,
                delay_seconds,
                GlueJobState.CREATING,
                GlueJobState.ACTIVE,
                ResourceState.ACTIVE,
            )
        )
        return resource.id

    def _finish_glue_job_transition(
        self,
        resource_id: str,
        delay_seconds: int,
        expected: GlueJobState,
        target: GlueJobState,
        target_state: ResourceState,
    ) -> Generator[simpy.Event]:
        """SimPy process to move a job from ``expected`` to ``target`` after a delay."""
        yield self.env.timeout(delay_seconds)
        resource = self.world.get_resource(resource_id)
        if not isinstance(resource, GlueJobResource) or resource.job_state != expected:
            logger.warning("Glue job %s is no longer %s", resource_id, expected.value)
            return
        current_time = self._get_simulation_time()
        old_state = resource.state
        resource.job_state = target
        self.world.update_resource_state(resource.id, target_state, current_time)
        resource.state_transitions.append(
            GlueJobStateTransition(state=target, timestamp=current_time)
        )
        self._notify_state_change(resource, old_state, target_state, current_time)

    def _active_glue_job(self, resource_id: str, caller: str) -> GlueJobResource | None:
        """Return the job if it exists and is ACTIVE; otherwise log why not."""
        resource = self.world.get_resource(resource_id)
        if not isinstance(resource, GlueJobResource):
            logger.warning("%s: %s is not a Glue job", caller, resource_id)
            return None
        if resource.job_state != GlueJobState.ACTIVE:
            logger.warning(
                "%s: resource %s in state %s, expected ACTIVE",
                caller,
                resource_id,
                resource.job_state,
            )
            return None
        return resource

    def update_glue_job(
        self,
        resource_id: str,
        execution_class: str | None = None,
        dpus: int | None = None,
        start_hour_utc: int | None = None,
        run_every_hours: int | None = None,
        run_minutes: int | None = None,
    ) -> bool:
        """Change a Glue job's settings, from the next run that starts.

        Args:
            resource_id: The ID (ARN) of the job to update.
            execution_class: New execution class.
            dpus: New data processing unit count.
            start_hour_utc: New UTC hour of the first run.
            run_every_hours: New hours between starts.
            run_minutes: New length of each run in minutes.

        Returns:
            True if the update was applied, False otherwise (not found, wrong type, not
            ACTIVE, or runs that would overlap).
        """
        resource = self._active_glue_job(resource_id, "update_glue_job")
        if resource is None:
            return False
        current_time = self._get_simulation_time()
        if not self._update_glue_schedule(
            resource, dpus, start_hour_utc, run_every_hours, run_minutes
        ):
            return False
        if execution_class is not None:
            resource.execution_class = GlueExecutionClass(execution_class)
        self._record_billing_change(resource, current_time)
        self._notify_state_change(
            resource, ResourceState.ACTIVE, ResourceState.ACTIVE, current_time
        )
        return True

    def delete_glue_job(self, resource_id: str) -> bool:
        """Delete a Glue job, which ends the charge for a run in progress.

        Args:
            resource_id: The ID (ARN) of the job to delete.

        Returns:
            True if deletion was initiated, False otherwise (not found, wrong
            type, or not ACTIVE).
        """
        resource = self._active_glue_job(resource_id, "delete_glue_job")
        if resource is None:
            return False
        current_time = self._get_simulation_time()
        old_state = resource.state
        resource.job_state = GlueJobState.DELETING
        self.world.update_resource_state(resource.id, ResourceState.DELETING, current_time)
        resource.state_transitions.append(
            GlueJobStateTransition(state=GlueJobState.DELETING, timestamp=current_time)
        )
        self._notify_state_change(resource, old_state, ResourceState.DELETING, current_time)
        delay_seconds = self.world.random.randint(1, 3)
        self.env.process(
            self._finish_glue_job_transition(
                resource_id,
                delay_seconds,
                GlueJobState.DELETING,
                GlueJobState.DELETED,
                ResourceState.TERMINATED,
            )
        )
        return True

    def create_glue_crawler(
        self,
        crawler_name: str,
        account_id: str,
        region: str,
        dpus: int = 2,
        start_hour_utc: int = 0,
        run_every_hours: int = 24,
        run_minutes: int = GLUE_MIN_CRAWLER_MINUTES,
        tags: dict[str, str] | None = None,
    ) -> str:
        """Create a Glue crawler, billed per DPU-hour while it runs.

        Args:
            crawler_name: Name of the crawler.
            account_id: AWS account ID.
            region: AWS region.
            dpus: Data processing units each run uses.
            start_hour_utc: UTC hour of the day at which the first run starts.
            run_every_hours: Hours from one start to the next, a divisor of 24.
            run_minutes: Length of each run in minutes.
            tags: Optional resource tags.

        Returns:
            The resource ID (ARN) of the new crawler.
        """
        arn = self._generate_glue_arn(f"crawler/{crawler_name}", account_id, region)
        current_time = self._get_simulation_time()
        resource = GlueCrawlerResource(
            id=arn,
            account_id=account_id,
            region=region,
            state=ResourceState.CREATING,
            created_at=current_time,
            tags=tags or {},
            crawler_arn=arn,
            crawler_name=crawler_name,
            dpus=dpus,
            start_hour_utc=start_hour_utc,
            run_every_hours=run_every_hours,
            run_minutes=run_minutes,
        )
        resource.state_transitions.append(
            GlueCrawlerStateTransition(state=GlueCrawlerState.CREATING, timestamp=current_time)
        )
        self.world.add_resource(resource)
        self._glue_scheduled_ids.append(resource.id)
        self.total_resources_created += 1
        self._notify_state_change(
            resource, ResourceState.CREATING, ResourceState.CREATING, current_time
        )
        delay_seconds = self.world.random.randint(1, 5)
        self.env.process(
            self._finish_glue_crawler_transition(
                resource.id,
                delay_seconds,
                GlueCrawlerState.CREATING,
                GlueCrawlerState.ACTIVE,
                ResourceState.ACTIVE,
            )
        )
        return resource.id

    def _finish_glue_crawler_transition(
        self,
        resource_id: str,
        delay_seconds: int,
        expected: GlueCrawlerState,
        target: GlueCrawlerState,
        target_state: ResourceState,
    ) -> Generator[simpy.Event]:
        """SimPy process to move a crawler from ``expected`` to ``target`` after a delay."""
        yield self.env.timeout(delay_seconds)
        resource = self.world.get_resource(resource_id)
        if not isinstance(resource, GlueCrawlerResource) or resource.crawler_state != expected:
            logger.warning("Glue crawler %s is no longer %s", resource_id, expected.value)
            return
        current_time = self._get_simulation_time()
        old_state = resource.state
        resource.crawler_state = target
        self.world.update_resource_state(resource.id, target_state, current_time)
        resource.state_transitions.append(
            GlueCrawlerStateTransition(state=target, timestamp=current_time)
        )
        self._notify_state_change(resource, old_state, target_state, current_time)

    def _active_glue_crawler(self, resource_id: str, caller: str) -> GlueCrawlerResource | None:
        """Return the crawler if it exists and is ACTIVE; otherwise log why not."""
        resource = self.world.get_resource(resource_id)
        if not isinstance(resource, GlueCrawlerResource):
            logger.warning("%s: %s is not a Glue crawler", caller, resource_id)
            return None
        if resource.crawler_state != GlueCrawlerState.ACTIVE:
            logger.warning(
                "%s: resource %s in state %s, expected ACTIVE",
                caller,
                resource_id,
                resource.crawler_state,
            )
            return None
        return resource

    def update_glue_crawler(
        self,
        resource_id: str,
        dpus: int | None = None,
        start_hour_utc: int | None = None,
        run_every_hours: int | None = None,
        run_minutes: int | None = None,
    ) -> bool:
        """Change a Glue crawler's settings, from the next run that starts.

        Args:
            resource_id: The ID (ARN) of the crawler to update.
            dpus: New data processing unit count.
            start_hour_utc: New UTC hour of the first run.
            run_every_hours: New hours between starts.
            run_minutes: New length of each run in minutes.

        Returns:
            True if the update was applied, False otherwise (not found, wrong type, not
            ACTIVE, or runs that would overlap).
        """
        resource = self._active_glue_crawler(resource_id, "update_glue_crawler")
        if resource is None:
            return False
        current_time = self._get_simulation_time()
        if not self._update_glue_schedule(
            resource, dpus, start_hour_utc, run_every_hours, run_minutes
        ):
            return False
        self._record_billing_change(resource, current_time)
        self._notify_state_change(
            resource, ResourceState.ACTIVE, ResourceState.ACTIVE, current_time
        )
        return True

    def delete_glue_crawler(self, resource_id: str) -> bool:
        """Delete a Glue crawler, which ends the charge for a run in progress.

        Args:
            resource_id: The ID (ARN) of the crawler to delete.

        Returns:
            True if deletion was initiated, False otherwise (not found, wrong
            type, or not ACTIVE).
        """
        resource = self._active_glue_crawler(resource_id, "delete_glue_crawler")
        if resource is None:
            return False
        current_time = self._get_simulation_time()
        old_state = resource.state
        resource.crawler_state = GlueCrawlerState.DELETING
        self.world.update_resource_state(resource.id, ResourceState.DELETING, current_time)
        resource.state_transitions.append(
            GlueCrawlerStateTransition(state=GlueCrawlerState.DELETING, timestamp=current_time)
        )
        self._notify_state_change(resource, old_state, ResourceState.DELETING, current_time)
        delay_seconds = self.world.random.randint(1, 3)
        self.env.process(
            self._finish_glue_crawler_transition(
                resource_id,
                delay_seconds,
                GlueCrawlerState.DELETING,
                GlueCrawlerState.DELETED,
                ResourceState.TERMINATED,
            )
        )
        return True

    def create_glue_catalog(
        self,
        account_id: str,
        region: str,
        stored_objects: int = 100_000,
        monthly_requests: int = 1_000_000,
        tags: dict[str, str] | None = None,
    ) -> str:
        """Create the Glue Data Catalog of an account in a region.

        Args:
            account_id: AWS account ID.
            region: AWS region.
            stored_objects: Objects stored in the catalog.
            monthly_requests: Requests made in a 730-hour month.
            tags: Optional resource tags.

        Returns:
            The resource ID (ARN) of the new catalog.
        """
        arn = self._generate_glue_arn("catalog", account_id, region)
        current_time = self._get_simulation_time()
        resource = GlueCatalogResource(
            id=arn,
            account_id=account_id,
            region=region,
            state=ResourceState.CREATING,
            created_at=current_time,
            tags=tags or {},
            catalog_arn=arn,
            stored_objects=stored_objects,
            monthly_requests=monthly_requests,
        )
        resource.state_transitions.append(
            GlueCatalogStateTransition(state=GlueCatalogState.CREATING, timestamp=current_time)
        )
        self.world.add_resource(resource)
        self.total_resources_created += 1
        self._notify_state_change(
            resource, ResourceState.CREATING, ResourceState.CREATING, current_time
        )
        delay_seconds = self.world.random.randint(1, 5)
        self.env.process(
            self._finish_glue_catalog_transition(
                resource.id,
                delay_seconds,
                GlueCatalogState.CREATING,
                GlueCatalogState.ACTIVE,
                ResourceState.ACTIVE,
            )
        )
        return resource.id

    def _finish_glue_catalog_transition(
        self,
        resource_id: str,
        delay_seconds: int,
        expected: GlueCatalogState,
        target: GlueCatalogState,
        target_state: ResourceState,
    ) -> Generator[simpy.Event]:
        """SimPy process to move a catalog from ``expected`` to ``target`` after a delay."""
        yield self.env.timeout(delay_seconds)
        resource = self.world.get_resource(resource_id)
        if not isinstance(resource, GlueCatalogResource) or resource.catalog_state != expected:
            logger.warning("Glue catalog %s is no longer %s", resource_id, expected.value)
            return
        current_time = self._get_simulation_time()
        old_state = resource.state
        resource.catalog_state = target
        self.world.update_resource_state(resource.id, target_state, current_time)
        resource.state_transitions.append(
            GlueCatalogStateTransition(state=target, timestamp=current_time)
        )
        self._notify_state_change(resource, old_state, target_state, current_time)

    def _active_glue_catalog(self, resource_id: str, caller: str) -> GlueCatalogResource | None:
        """Return the catalog if it exists and is ACTIVE; otherwise log why not."""
        resource = self.world.get_resource(resource_id)
        if not isinstance(resource, GlueCatalogResource):
            logger.warning("%s: %s is not a Glue catalog", caller, resource_id)
            return None
        if resource.catalog_state != GlueCatalogState.ACTIVE:
            logger.warning(
                "%s: resource %s in state %s, expected ACTIVE",
                caller,
                resource_id,
                resource.catalog_state,
            )
            return None
        return resource

    def update_glue_catalog(
        self,
        resource_id: str,
        stored_objects: int | None = None,
        monthly_requests: int | None = None,
    ) -> bool:
        """Change how much a Glue Data Catalog stores and serves.

        Args:
            resource_id: The ID (ARN) of the catalog to update.
            stored_objects: New number of objects stored.
            monthly_requests: New requests made in a 730-hour month.

        Returns:
            True if the update was applied, False otherwise (not found, wrong
            type, or not ACTIVE).
        """
        resource = self._active_glue_catalog(resource_id, "update_glue_catalog")
        if resource is None:
            return False
        current_time = self._get_simulation_time()
        rebased: list[str] = []
        if stored_objects is not None:
            resource.stored_objects = stored_objects
            rebased.append("stored_objects")
        if monthly_requests is not None:
            resource.monthly_requests = monthly_requests
            rebased.append("monthly_requests")
        self._demand_rebase(resource, *rebased)
        self._record_billing_change(resource, current_time)
        self._notify_state_change(
            resource, ResourceState.ACTIVE, ResourceState.ACTIVE, current_time
        )
        return True

    def delete_glue_catalog(self, resource_id: str) -> bool:
        """Delete a Glue catalog.

        Args:
            resource_id: The ID (ARN) of the catalog to delete.

        Returns:
            True if deletion was initiated, False otherwise (not found, wrong
            type, or not ACTIVE).
        """
        resource = self._active_glue_catalog(resource_id, "delete_glue_catalog")
        if resource is None:
            return False
        current_time = self._get_simulation_time()
        old_state = resource.state
        resource.catalog_state = GlueCatalogState.DELETING
        self.world.update_resource_state(resource.id, ResourceState.DELETING, current_time)
        resource.state_transitions.append(
            GlueCatalogStateTransition(state=GlueCatalogState.DELETING, timestamp=current_time)
        )
        self._notify_state_change(resource, old_state, ResourceState.DELETING, current_time)
        delay_seconds = self.world.random.randint(1, 3)
        self.env.process(
            self._finish_glue_catalog_transition(
                resource_id,
                delay_seconds,
                GlueCatalogState.DELETING,
                GlueCatalogState.DELETED,
                ResourceState.TERMINATED,
            )
        )
        return True
