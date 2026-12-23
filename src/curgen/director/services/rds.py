"""FluxDirector mixin: rds resource lifecycle methods.

Split out of the former monolithic director.py.
RDSDirectorMixin is mixed into curgen.director.core.FluxDirector alongside the
other per-service mixins; it inherits DirectorCoreMixin for the shared
attributes/helpers (self.world, self.pricing_loader, self._notify_state_change,
etc.) set up in FluxDirector.__init__.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Literal, cast

import simpy

from curgen.models import (
    RDSResource,
    RDSState,
    RDSStateTransition,
    ResourceState,
)

if TYPE_CHECKING:
    from collections.abc import Generator

from curgen.director.core import SECONDS_PER_HOUR, DirectorCoreMixin

logger = logging.getLogger(__name__)

#: AWS restarts a DB instance left stopped for seven continuous days. The
#: restart is unconditional, so every STOPPED transition schedules this timer.
RDS_AUTOMATIC_RESTART_SECONDS = 7 * 24 * SECONDS_PER_HOUR


class RDSDirectorMixin(DirectorCoreMixin):
    #: Unique token of the current automatic-restart timer per instance ARN.
    #: A timer only restarts the instance while its token is still current, so
    #: a manual start, a delete or a later stop leaves older timers as no-ops
    #: instead of cancelling anything in SimPy. Initialised lazily because this
    #: mixin has no constructor of its own.
    _rds_restart_tokens: dict[str, object]

    def _rds_restart_token_map(self) -> dict[str, object]:
        tokens: dict[str, object] | None = getattr(self, "_rds_restart_tokens", None)
        if tokens is None:
            tokens = {}
            self._rds_restart_tokens = tokens
        return tokens

    # ========== RDS Instance Methods ==========

    def _generate_rds_instance_identifier(self, base_name: str | None = None) -> str:
        """Generate a unique RDS instance identifier.

        Args:
            base_name: Optional base name for the instance.

        Returns:
            A unique instance identifier.
        """
        suffix = self.world.random.randbytes(4).hex()
        if base_name:
            return f"{base_name}-{suffix}"
        return f"db-{suffix}"

    def _generate_rds_instance_arn(
        self,
        db_instance_identifier: str,
        account_id: str,
        region: str,
    ) -> str:
        """Generate an ARN for an RDS instance.

        Args:
            db_instance_identifier: The DB instance identifier.
            account_id: The AWS account ID.
            region: The AWS region.

        Returns:
            The full instance ARN.
        """
        return f"arn:aws:rds:{region}:{account_id}:db:{db_instance_identifier}"

    def _schedule_rds_automatic_restart(self, resource_id: str) -> None:
        """Schedule AWS's seven-day automatic restart for a stopped instance.

        Records a fresh token for the instance and starts a SimPy timer that
        carries it, replacing any previous token so older timers become stale
        no-ops. Draws no random numbers: only an actual restart later calls
        :meth:`start_rds_instance`, which draws the start delay.

        Args:
            resource_id: The ID (ARN) of the instance that just reached STOPPED.
        """
        token = object()
        self._rds_restart_token_map()[resource_id] = token
        self.env.process(
            self._transition_rds_automatic_restart(
                resource_id, RDS_AUTOMATIC_RESTART_SECONDS, token
            )
        )

    def create_rds_instance(
        self,
        db_instance_identifier: str,
        db_instance_class: str,
        engine: str,
        account_id: str,
        region: str,
        tags: dict[str, str] | None = None,
        engine_version: str = "8.0",
        allocated_storage: int = 20,
        storage_type: str = "gp2",
        iops: int | None = None,
        multi_az: bool = False,
        publicly_accessible: bool = False,
        storage_encrypted: bool = True,
        extended_support: bool = False,
        extended_support_tier: Literal["yr1_yr2", "yr3"] = "yr1_yr2",
    ) -> str:
        """Create a new RDS database instance.

        Creates a new RDSResource in CREATING state, adds it to the world state,
        notifies observers, and schedules the transition to AVAILABLE state.

        Args:
            db_instance_identifier: Unique identifier for the RDS instance.
            db_instance_class: Instance class (e.g., 'db.m5.large').
            engine: Database engine type (mysql, postgres, mariadb, oracle-ee, sqlserver-ee).
            account_id: AWS account ID for the instance.
            region: AWS region for the instance.
            tags: Optional tags to apply to the instance.
            engine_version: Database engine version.
            allocated_storage: Storage size in GB.
            storage_type: Storage type (gp2, gp3, io1, io2).
            iops: Provisioned IOPS (for io1/io2).
            multi_az: Whether Multi-AZ deployment is enabled.
            publicly_accessible: Whether the instance is publicly accessible.
            storage_encrypted: Whether storage encryption is enabled.
            extended_support: Whether RDS Extended Support bills for the instance
                (mysql and postgres only).
            extended_support_tier: Extended-support pricing year (yr1_yr2 or yr3).

        Returns:
            The resource ID (ARN) of the newly created instance.
        """
        db_instance_arn = self._generate_rds_instance_arn(
            db_instance_identifier, account_id, region
        )
        current_time = self._get_simulation_time()

        resource = RDSResource(
            id=db_instance_arn,
            resource_type="rds",
            account_id=account_id,
            region=region,
            state=ResourceState.CREATING,
            created_at=current_time,
            tags=tags or {},
            db_instance_identifier=db_instance_identifier,
            db_instance_arn=db_instance_arn,
            db_instance_class=db_instance_class,
            engine=engine,
            engine_version=engine_version,
            allocated_storage=allocated_storage,
            storage_type=storage_type,
            iops=iops,
            multi_az=multi_az,
            publicly_accessible=publicly_accessible,
            storage_encrypted=storage_encrypted,
            extended_support=extended_support,
            extended_support_tier=extended_support_tier,
            rds_state=RDSState.CREATING,
        )

        resource.state_transitions.append(
            RDSStateTransition(state=RDSState.CREATING, timestamp=current_time)
        )

        self.world.add_resource(resource)
        self.total_resources_created += 1

        self._notify_state_change(
            resource, ResourceState.CREATING, ResourceState.CREATING, current_time
        )

        # RDS instance creation takes 10-20 minutes, simulate with 60-180 seconds
        delay_seconds = self.world.random.randint(60, 180)
        self.env.process(self._transition_rds_to_available(db_instance_arn, delay_seconds))

        return db_instance_arn

    def _transition_rds_to_available(
        self, resource_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to transition an RDS instance from CREATING to AVAILABLE."""
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, RDSResource):
            logger.warning("Resource %s not found or wrong type for RDS transition", resource_id)
            return

        if resource.rds_state != RDSState.CREATING:
            logger.debug("Resource %s in unexpected state %s", resource_id, resource.rds_state)
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.rds_state = RDSState.AVAILABLE
        self.world.update_resource_state(resource.id, ResourceState.ACTIVE, current_time)
        resource.state_transitions.append(
            RDSStateTransition(state=RDSState.AVAILABLE, timestamp=current_time)
        )

        self._notify_state_change(resource, old_state, ResourceState.ACTIVE, current_time)

    def delete_rds_instance(self, resource_id: str) -> bool:
        """Delete an RDS database instance.

        Transitions the instance from AVAILABLE to DELETING to DELETED states.
        Only AVAILABLE or STOPPED instances can be deleted. Invalidates any
        scheduled seven-day automatic-restart timer, so deleting a stopped
        instance prevents the timer from restarting it later.

        Args:
            resource_id: The ID (ARN) of the instance to delete.

        Returns:
            True if deletion was initiated, False otherwise.
        """
        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, RDSResource):
            logger.warning(
                "delete_rds_instance: resource %s not found or not an RDSResource", resource_id
            )
            return False

        if resource.rds_state not in (RDSState.AVAILABLE, RDSState.STOPPED):
            logger.warning(
                "delete_rds_instance: resource %s in state %s, expected AVAILABLE or STOPPED",
                resource_id,
                resource.rds_state,
            )
            return False

        # Invalidate any pending automatic-restart timer: the instance is gone
        # (or going), so an older timer must become a debug-only no-op.
        self._rds_restart_token_map().pop(resource_id, None)

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.rds_state = RDSState.DELETING
        self.world.update_resource_state(resource.id, ResourceState.DELETING, current_time)
        resource.state_transitions.append(
            RDSStateTransition(state=RDSState.DELETING, timestamp=current_time)
        )
        self._notify_state_change(resource, old_state, ResourceState.DELETING, current_time)

        delay_seconds = self.world.random.randint(30, 90)
        self.env.process(self._transition_rds_to_deleted(resource_id, delay_seconds))

        return True

    def _transition_rds_to_deleted(
        self, resource_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to transition an RDS instance from DELETING to DELETED."""
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, RDSResource):
            logger.warning("Resource %s not found or wrong type for RDS transition", resource_id)
            return

        if resource.rds_state != RDSState.DELETING:
            logger.warning("Resource %s in unexpected state %s", resource_id, resource.rds_state)
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.rds_state = RDSState.DELETED
        self.world.update_resource_state(resource.id, ResourceState.TERMINATED, current_time)
        resource.state_transitions.append(
            RDSStateTransition(state=RDSState.DELETED, timestamp=current_time)
        )

        self._notify_state_change(resource, old_state, ResourceState.TERMINATED, current_time)

    def stop_rds_instance(self, resource_id: str) -> bool:
        """Stop an RDS database instance.

        Transitions the instance from AVAILABLE to STOPPING to STOPPED states.
        Only AVAILABLE instances can be stopped.

        Args:
            resource_id: The ID (ARN) of the instance to stop.

        Returns:
            True if stop was initiated, False otherwise.
        """
        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, RDSResource):
            logger.warning(
                "stop_rds_instance: resource %s not found or not an RDSResource", resource_id
            )
            return False

        if resource.rds_state != RDSState.AVAILABLE:
            logger.warning(
                "stop_rds_instance: resource %s in state %s, expected AVAILABLE",
                resource_id,
                resource.rds_state,
            )
            return False

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.rds_state = RDSState.STOPPING
        resource.state_transitions.append(
            RDSStateTransition(state=RDSState.STOPPING, timestamp=current_time)
        )
        self._notify_state_change(resource, old_state, ResourceState.STOPPING, current_time)

        delay_seconds = self.world.random.randint(30, 90)
        self.env.process(self._transition_rds_to_stopped(resource_id, delay_seconds))

        return True

    def _transition_rds_to_stopped(
        self, resource_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to transition an RDS instance from STOPPING to STOPPED.

        On reaching STOPPED this schedules AWS's automatic restart timer, which
        starts the instance again after seven continuous days stopped (see
        :meth:`_schedule_rds_automatic_restart`).
        """
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, RDSResource):
            logger.warning("Resource %s not found or wrong type for RDS transition", resource_id)
            return

        if resource.rds_state != RDSState.STOPPING:
            logger.warning("Resource %s in unexpected state %s", resource_id, resource.rds_state)
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.rds_state = RDSState.STOPPED
        self.world.update_resource_state(resource.id, ResourceState.STOPPED, current_time)
        resource.state_transitions.append(
            RDSStateTransition(state=RDSState.STOPPED, timestamp=current_time)
        )

        self._notify_state_change(resource, old_state, ResourceState.STOPPED, current_time)
        self._schedule_rds_automatic_restart(resource_id)

    def _transition_rds_automatic_restart(
        self, resource_id: str, delay_seconds: int, token: object
    ) -> Generator[simpy.Event]:
        """SimPy process that restarts an RDS instance stopped for seven days.

        The timer is stale -- a no-op logged at debug level -- unless its token
        is still the instance's current restart token and the instance is still
        STOPPED. Deleting a stopped instance or manually starting it invalidates
        the token, so stale timers never warn or touch the resource. An actual
        restart goes through :meth:`start_rds_instance`, so billing, CUR, FOCUS
        and ground truth all follow the normal STOPPED -> STARTING -> AVAILABLE
        transitions. The start runs under the ``"automatic_restart"`` change
        cause, which ground truth records for both STOPPED -> PENDING and the
        delayed PENDING -> ACTIVE transition that inherits it.
        """
        yield self.env.timeout(delay_seconds)

        if self._rds_restart_token_map().get(resource_id) is not token:
            logger.debug(
                "Resource %s automatic-restart timer is stale: stop was cancelled or replaced",
                resource_id,
            )
            return

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, RDSResource):
            logger.debug(
                "Resource %s not found or wrong type for automatic RDS restart", resource_id
            )
            self._rds_restart_token_map().pop(resource_id, None)
            return

        if resource.rds_state != RDSState.STOPPED:
            logger.debug(
                "Resource %s in unexpected state %s for automatic RDS restart",
                resource_id,
                resource.rds_state,
            )
            return

        with self._change_cause("automatic_restart"):
            if not self.start_rds_instance(resource_id):
                logger.debug("Automatic RDS restart could not start %s", resource_id)

    def start_rds_instance(self, resource_id: str) -> bool:
        """Start a stopped RDS database instance.

        Transitions the instance from STOPPED to STARTING to AVAILABLE states.
        Only STOPPED instances can be started. Invalidates any scheduled
        seven-day automatic-restart timer so a manual start does not restart
        again (and a later stop gets a fresh seven-day window).

        Args:
            resource_id: The ID (ARN) of the instance to start.

        Returns:
            True if start was initiated, False otherwise.
        """
        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, RDSResource):
            logger.warning(
                "start_rds_instance: resource %s not found or not an RDSResource", resource_id
            )
            return False

        if resource.rds_state != RDSState.STOPPED:
            logger.warning(
                "start_rds_instance: resource %s in state %s, expected STOPPED",
                resource_id,
                resource.rds_state,
            )
            return False

        # Invalidate the pending automatic-restart timer: this start fulfils it
        # (or overrides it), and a later stop must schedule its own token.
        self._rds_restart_token_map().pop(resource_id, None)

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.rds_state = RDSState.STARTING
        self.world.update_resource_state(resource.id, ResourceState.PENDING, current_time)
        resource.state_transitions.append(
            RDSStateTransition(state=RDSState.STARTING, timestamp=current_time)
        )
        self._notify_state_change(resource, old_state, ResourceState.PENDING, current_time)

        delay_seconds = self.world.random.randint(60, 180)
        self.env.process(self._transition_rds_start_complete(resource_id, delay_seconds))

        return True

    def _transition_rds_start_complete(
        self, resource_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to transition an RDS instance from STARTING to AVAILABLE.

        Shared by manual starts and the seven-day automatic restart.
        """
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, RDSResource):
            logger.warning("Resource %s not found or wrong type for RDS transition", resource_id)
            return

        if resource.rds_state != RDSState.STARTING:
            logger.warning("Resource %s in unexpected state %s", resource_id, resource.rds_state)
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        resource.rds_state = RDSState.AVAILABLE
        self.world.update_resource_state(resource.id, ResourceState.ACTIVE, current_time)
        resource.state_transitions.append(
            RDSStateTransition(state=RDSState.AVAILABLE, timestamp=current_time)
        )

        self._notify_state_change(resource, old_state, ResourceState.ACTIVE, current_time)

    def update_rds_extended_support(
        self,
        resource_id: str,
        extended_support: bool | None = None,
        extended_support_tier: str | None = None,
    ) -> bool:
        """Set an RDS instance's extended-support billing state.

        Represents a major engine version reaching (or leaving) its
        end-of-standard-support date: the instance keeps running and keeps
        billing its instance hour, but a per-vCPU-hour RDS Extended Support
        surcharge starts or stops. RDS has no UPDATING state for a billing
        attribute, so this mutates synchronously (mirrors NAT Gateway's
        ``update_nat_gateway``).

        Args:
            resource_id: The ID (ARN) of the instance to update.
            extended_support: Whether extended support should bill.
            extended_support_tier: Extended-support pricing year (yr1_yr2 or yr3).

        Returns:
            True if the update was applied, False otherwise.
        """
        resource = self.world.get_resource(resource_id)
        if resource is None or not isinstance(resource, RDSResource):
            logger.warning(
                "update_rds_extended_support: resource %s not found or not an RDSResource",
                resource_id,
            )
            return False

        if resource.rds_state != RDSState.AVAILABLE:
            logger.warning(
                "update_rds_extended_support: resource %s in state %s, expected AVAILABLE",
                resource_id,
                resource.rds_state,
            )
            return False

        if extended_support is None and extended_support_tier is None:
            logger.warning(
                "update_rds_extended_support: resource %s has nothing to update "
                "(no extended_support or extended_support_tier given)",
                resource_id,
            )
            return False

        if extended_support_tier is not None and extended_support_tier not in (
            "yr1_yr2",
            "yr3",
        ):
            logger.warning(
                "update_rds_extended_support: resource %s got invalid tier %r, "
                "expected 'yr1_yr2' or 'yr3'",
                resource_id,
                extended_support_tier,
            )
            return False

        if extended_support and resource.engine not in ("mysql", "postgres"):
            logger.warning(
                "update_rds_extended_support: resource %s uses engine %s, which does not "
                "offer RDS Extended Support (mysql and postgres only)",
                resource_id,
                resource.engine,
            )
            return False

        current_time = self._get_simulation_time()

        if extended_support is not None:
            resource.extended_support = extended_support
        if extended_support_tier is not None:
            resource.extended_support_tier = cast(Literal["yr1_yr2", "yr3"], extended_support_tier)
        self._record_billing_change(resource, current_time)

        # Same-state "transition" purely to notify the ground-truth observer
        # of the attribute change (no state enum change to drive here).
        self._notify_state_change(
            resource, ResourceState.ACTIVE, ResourceState.ACTIVE, current_time
        )

        return True
