"""FluxDirector mixin: ec2 resource lifecycle methods.

Split out of the former monolithic director.py.
EC2DirectorMixin is mixed into curgen.director.core.FluxDirector alongside the
other per-service mixins; it inherits DirectorCoreMixin for the shared
attributes/helpers (self.world, self.pricing_loader, self._notify_state_change,
etc.) set up in FluxDirector.__init__.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import TYPE_CHECKING

import simpy

from curgen.billing_interval import is_billable
from curgen.models import (
    EC2Resource,
    ResourceState,
)
from curgen.spot import utc_date

if TYPE_CHECKING:
    from collections.abc import Generator

from curgen.director.core import DirectorCoreMixin

logger = logging.getLogger(__name__)


class EC2DirectorMixin(DirectorCoreMixin):
    def _generate_resource_id(self) -> str:
        """Generate a unique EC2-style resource ID.

        Uses the seeded random generator to ensure deterministic IDs.

        Returns:
            A unique resource ID in the format i-{17 hex chars}.
        """
        return f"i-{self.world.random.randbytes(9).hex()[:17]}"

    def launch_instance(
        self,
        instance_type: str,
        account_id: str,
        region: str,
        tags: dict[str, str] | None = None,
        operating_system: str = "Linux",
        tenancy: str = "Shared",
        purchase_option: str = "on_demand",
    ) -> str:
        """Launch a new EC2 instance.

        Creates a new EC2Resource in PENDING state, adds it to the world state,
        notifies observers, and schedules the transition to RUNNING state.

        Args:
            instance_type: EC2 instance type (e.g., 'm5.large').
            account_id: AWS account ID for the instance.
            region: AWS region for the instance.
            tags: Optional tags to apply to the instance.
            operating_system: EC2 operating system (Linux, Windows, RHEL, SUSE).
            tenancy: EC2 tenancy (Shared, Dedicated, Host).
            purchase_option: ``on_demand`` (default) or ``spot``. Spot needs a
                top-level ``spot:`` block and Shared tenancy.

        Returns:
            The resource ID of the newly launched instance.
        """
        if purchase_option not in ("on_demand", "spot"):
            raise ValueError(
                f"Invalid purchase_option {purchase_option!r}; expected 'on_demand' or 'spot'"
            )
        resource_id = self._generate_resource_id()
        current_time = self._get_simulation_time()
        spot_day: str | None = None
        spot_multiplier = None
        if purchase_option == "spot":
            if self.scenario.spot is None:
                raise ValueError(
                    "Spot EC2 usage requires a top-level spot block declaring its discount"
                )
            if tenancy != "Shared":
                raise ValueError(
                    f"Spot instances require Shared tenancy; {tenancy!r} is not supported"
                )
            day = utc_date(current_time)
            spot_day = day.isoformat()
            spot_multiplier = self.scenario.spot.price_multiplier(
                self.scenario.seed, region, instance_type, day
            )

        # Create the instance in PENDING state
        resource = EC2Resource(
            id=resource_id,
            resource_type="ec2",
            account_id=account_id,
            region=region,
            state=ResourceState.PENDING,
            created_at=current_time,
            tags=tags or {},
            instance_type=instance_type,
            operating_system=operating_system,
            tenancy=tenancy,
            purchase_option=purchase_option,
            spot_price_multiplier=spot_multiplier,
            spot_price_day=spot_day,
            launch_time=current_time,
        )

        # Add to world state
        self.world.add_resource(resource)

        # Track resource creation
        self.total_resources_created += 1

        # Notify observers of the initial PENDING state
        self._notify_state_change(
            resource, ResourceState.PENDING, ResourceState.PENDING, current_time
        )

        # Schedule transition to RUNNING (30-90 seconds delay)
        delay_seconds = self.world.random.randint(30, 90)
        self.env.process(self._transition_to_running(resource_id, delay_seconds))

        return resource_id

    def _transition_to_running(
        self, resource_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to transition an instance from PENDING to RUNNING.

        Args:
            resource_id: The ID of the resource to transition.
            delay_seconds: Delay in seconds before transition.

        Yields:
            SimPy timeout events.
        """
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None:
            logger.warning("Resource %s not found during transition", resource_id)
            return

        if not isinstance(resource, EC2Resource):
            logger.warning("Resource %s is not a EC2Resource", resource_id)
            return

        if resource.state != ResourceState.PENDING:
            logger.debug("Resource %s in unexpected state %s", resource_id, resource.state)
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        self.world.update_resource_state(resource_id, ResourceState.RUNNING, current_time)
        self._notify_state_change(resource, old_state, ResourceState.RUNNING, current_time)

    def interrupt_spot_instance(self, resource_id: str) -> bool:
        """Terminate a running Spot instance as a Spot interruption.

        Only running Spot instances can be interrupted; an on-demand instance,
        a non-running Spot instance or an unknown ID is refused (returns
        ``False``). AWS's partial-hour billing rules for interruptions are not
        modelled: billing stops at the next hour boundary like any other
        termination.

        Args:
            resource_id: The ID of the instance to interrupt.

        Returns:
            True if interruption was initiated, False otherwise.
        """
        resource = self.world.get_resource(resource_id)
        if resource is None:
            logger.warning("interrupt_spot_instance: resource %s not found", resource_id)
            return False
        if not isinstance(resource, EC2Resource):
            logger.warning(
                "interrupt_spot_instance: resource %s is %s, expected EC2Resource",
                resource_id,
                type(resource).__name__,
            )
            return False
        if resource.purchase_option != "spot":
            logger.warning(
                "interrupt_spot_instance: resource %s is not a Spot instance", resource_id
            )
            return False
        if resource.state != ResourceState.RUNNING:
            logger.warning(
                "interrupt_spot_instance: resource %s in state %s, expected RUNNING",
                resource_id,
                resource.state,
            )
            return False
        resource.interrupted = True
        return self.terminate_instance(resource_id)

    def _apply_spot_prices(self, timestamp: datetime) -> None:
        """Re-price every Spot instance for the UTC day containing ``timestamp``.

        Runs every hour tick but does its work once per UTC day; an instance
        launched later that day is priced for it at launch. A changed billable rate splits the interval ledger and emits
        a ground-truth re-pricing with cause ``spot_price``; a non-billable
        instance's new multiplier is stored silently for when it next runs.

        Args:
            timestamp: The current simulation time.
        """
        if self.scenario.spot is None:
            return
        day = utc_date(timestamp)
        day_key = day.isoformat()
        if self._spot_price_day == day_key:
            return
        self._spot_price_day = day_key
        for resource_id in sorted(self.world.resources):
            resource = self.world.resources[resource_id]
            if not isinstance(resource, EC2Resource):
                continue
            if resource.purchase_option != "spot":
                continue
            if resource.spot_price_day == day_key:
                continue
            multiplier = self.scenario.spot.price_multiplier(
                self.scenario.seed, resource.region, resource.instance_type, day
            )
            previous = resource.spot_price_multiplier
            resource.spot_price_multiplier = multiplier
            resource.spot_price_day = day_key
            if (
                previous != multiplier
                and is_billable(resource=resource)
                and not self._suppress_notifications
            ):
                self._notify_spot_price_change(resource, timestamp)

    def terminate_instance(self, resource_id: str) -> bool:
        """Terminate an EC2 instance.

        Transitions the instance through STOPPING to TERMINATED states.
        Only RUNNING or STOPPED instances can be terminated.

        Args:
            resource_id: The ID of the instance to terminate.

        Returns:
            True if termination was initiated, False if the instance
            cannot be terminated (not found or already terminated).
        """
        resource = self.world.get_resource(resource_id)
        if resource is None:
            logger.warning("terminate_instance: resource %s not found", resource_id)
            return False

        if not isinstance(resource, EC2Resource):
            logger.warning(
                "terminate_instance: resource %s is %s, expected EC2Resource",
                resource_id,
                type(resource).__name__,
            )
            return False

        if resource.state not in (ResourceState.RUNNING, ResourceState.STOPPED):
            logger.warning(
                "terminate_instance: resource %s in state %s, expected RUNNING or STOPPED",
                resource_id,
                resource.state,
            )
            return False

        current_time = self._get_simulation_time()
        old_state = resource.state

        # Transition to STOPPING
        self.world.update_resource_state(resource_id, ResourceState.STOPPING, current_time)
        self._notify_state_change(resource, old_state, ResourceState.STOPPING, current_time)

        # Schedule transition to TERMINATED (10-30 seconds delay)
        delay_seconds = self.world.random.randint(10, 30)
        self.env.process(
            self._transition_to_state(resource_id, ResourceState.TERMINATED, delay_seconds)
        )

        return True

    def stop_instance(self, resource_id: str) -> bool:
        """Stop a running EC2 instance.

        Transitions the instance from RUNNING through STOPPING to STOPPED.
        Only RUNNING instances can be stopped.

        Args:
            resource_id: The ID of the instance to stop.

        Returns:
            True if stop was initiated, False if the instance
            cannot be stopped (not found or not running).
        """
        resource = self.world.get_resource(resource_id)
        if resource is None:
            logger.warning("stop_instance: resource %s not found", resource_id)
            return False

        if not isinstance(resource, EC2Resource):
            logger.warning(
                "stop_instance: resource %s is %s, expected EC2Resource",
                resource_id,
                type(resource).__name__,
            )
            return False

        if resource.state != ResourceState.RUNNING:
            logger.warning(
                "stop_instance: resource %s in state %s, expected RUNNING",
                resource_id,
                resource.state,
            )
            return False

        current_time = self._get_simulation_time()
        old_state = resource.state

        # Transition to STOPPING
        self.world.update_resource_state(resource_id, ResourceState.STOPPING, current_time)
        self._notify_state_change(resource, old_state, ResourceState.STOPPING, current_time)

        # Schedule transition to STOPPED (10-30 seconds delay)
        delay_seconds = self.world.random.randint(10, 30)
        self.env.process(
            self._transition_to_state(resource_id, ResourceState.STOPPED, delay_seconds)
        )

        return True

    def start_instance(self, resource_id: str) -> bool:
        """Start a stopped EC2 instance.

        Transitions the instance from STOPPED through PENDING to RUNNING.
        Only STOPPED instances can be started.

        Args:
            resource_id: The ID of the instance to start.

        Returns:
            True if start was initiated, False if the instance
            cannot be started (not found or not stopped).
        """
        resource = self.world.get_resource(resource_id)
        if resource is None:
            logger.warning("start_instance: resource %s not found", resource_id)
            return False

        if not isinstance(resource, EC2Resource):
            logger.warning(
                "start_instance: resource %s is %s, expected EC2Resource",
                resource_id,
                type(resource).__name__,
            )
            return False

        if resource.state != ResourceState.STOPPED:
            logger.warning(
                "start_instance: resource %s in state %s, expected STOPPED",
                resource_id,
                resource.state,
            )
            return False

        current_time = self._get_simulation_time()
        old_state = resource.state

        # Transition to PENDING
        self.world.update_resource_state(resource_id, ResourceState.PENDING, current_time)
        self._notify_state_change(resource, old_state, ResourceState.PENDING, current_time)

        # Schedule transition to RUNNING (30-90 seconds delay)
        delay_seconds = self.world.random.randint(30, 90)
        self.env.process(self._transition_to_running(resource_id, delay_seconds))

        return True

    def modify_instance_type(self, resource_id: str, new_instance_type: str) -> bool:
        """Modify an EC2 instance's instance type while stopped.

        In AWS, changing instance type requires the instance to be stopped.
        Updates the instance_type attribute and notifies observers.

        Args:
            resource_id: The ID of the instance to modify.
            new_instance_type: The new EC2 instance type (e.g., 'm5.xlarge').

        Returns:
            True if the instance type was modified, False if the instance
            cannot be modified (not found, wrong type, or not stopped).
        """
        resource = self.world.get_resource(resource_id)
        if resource is None:
            logger.warning("modify_instance_type: resource %s not found", resource_id)
            return False

        if not isinstance(resource, EC2Resource):
            logger.warning(
                "modify_instance_type: resource %s is %s, expected EC2Resource",
                resource_id,
                type(resource).__name__,
            )
            return False

        if resource.state != ResourceState.STOPPED:
            logger.warning(
                "modify_instance_type: resource %s in state %s, expected STOPPED",
                resource_id,
                resource.state,
            )
            return False

        current_time = self._get_simulation_time()

        # Update instance type
        resource.instance_type = new_instance_type
        if resource.purchase_option == "spot" and self.scenario.spot is not None:
            # The discount and the day's price both depend on the type.
            day = utc_date(current_time)
            resource.spot_price_multiplier = self.scenario.spot.price_multiplier(
                self.scenario.seed, resource.region, new_instance_type, day
            )
            resource.spot_price_day = day.isoformat()
        self._record_billing_change(resource, current_time)

        # Notify observers of the modification (STOPPED -> STOPPED transition)
        self._notify_state_change(
            resource, ResourceState.STOPPED, ResourceState.STOPPED, current_time
        )

        return True

    def _transition_to_state(
        self, resource_id: str, target_state: ResourceState, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to transition an instance to a target state.

        Args:
            resource_id: The ID of the resource to transition.
            target_state: The state to transition to.
            delay_seconds: Delay in seconds before transition.

        Yields:
            SimPy timeout events.
        """
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None:
            logger.warning("Resource %s not found during transition", resource_id)
            return

        if not isinstance(resource, EC2Resource):
            logger.warning("Resource %s is not a EC2Resource", resource_id)
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        self.world.update_resource_state(resource_id, target_state, current_time)
        self._notify_state_change(resource, old_state, target_state, current_time)
        if target_state == ResourceState.TERMINATED:
            self._detach_volumes_from(resource_id)
