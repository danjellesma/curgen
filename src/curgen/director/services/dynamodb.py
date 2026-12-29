"""FluxDirector mixin: dynamodb resource lifecycle methods.

Split out of the former monolithic director.py.
DynamoDBDirectorMixin is mixed into curgen.director.core.FluxDirector alongside the
other per-service mixins; it inherits DirectorCoreMixin for the shared
attributes/helpers (self.world, self.pricing_loader, self._notify_state_change,
etc.) set up in FluxDirector.__init__.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import simpy

from curgen.models import (
    DynamoDBBillingMode,
    DynamoDBResource,
    DynamoDBStateTransition,
    DynamoDBTableClass,
    ResourceState,
)

if TYPE_CHECKING:
    from collections.abc import Generator

from curgen.director.core import DirectorCoreMixin

logger = logging.getLogger(__name__)


class DynamoDBDirectorMixin(DirectorCoreMixin):
    # ========== DynamoDB Table Methods ==========

    def _generate_table_arn(self, table_name: str, account_id: str, region: str) -> str:
        """Generate an ARN for a DynamoDB table.

        Args:
            table_name: The table name.
            account_id: The AWS account ID.
            region: The AWS region.

        Returns:
            The full table ARN.
        """
        return f"arn:aws:dynamodb:{region}:{account_id}:table/{table_name}"

    def _generate_table_name(self, base_name: str | None = None) -> str:
        """Generate a unique DynamoDB table name.

        Args:
            base_name: Optional base name for the table.

        Returns:
            A unique table name.
        """
        suffix = self.world.random.randbytes(4).hex()
        if base_name:
            return f"{base_name}-{suffix}"
        return f"table-{suffix}"

    def _available_table_name(self, table_name: str, account_id: str, region: str) -> str:
        """Return ``table_name``, or a numbered variant when the run already used it.

        A table's ARN is its resource ID, and table names are random draws that
        can repeat in a large run. Numbering a repeat needs no further draw, so
        it never changes the resources created after it.

        Args:
            table_name: The name wanted.
            account_id: The AWS account ID.
            region: The AWS region.

        Returns:
            A name no table of this account and region has had in this run.
        """
        candidate = table_name
        attempt = 1
        while self._generate_table_arn(candidate, account_id, region) in self.world.resources:
            attempt += 1
            candidate = f"{table_name}-{attempt}"
        return candidate

    def create_table(
        self,
        table_name: str,
        billing_mode: str,
        account_id: str,
        region: str,
        tags: dict[str, str] | None = None,
        rcu: int = 5,
        wcu: int = 5,
        table_class: str = "STANDARD",
        storage_gb: float = 1.0,
    ) -> str:
        """Create a new DynamoDB table.

        Creates a new DynamoDBResource in CREATING state, adds it to the world state,
        notifies observers, and schedules the transition to ACTIVE state.

        Args:
            table_name: Name of the DynamoDB table. A name this account and region
                already used in the run gets a numeric suffix.
            billing_mode: "PROVISIONED" or "PAY_PER_REQUEST".
            account_id: AWS account ID for the table.
            region: AWS region for the table.
            tags: Optional tags to apply to the table.
            rcu: Read capacity units (for PROVISIONED mode).
            wcu: Write capacity units (for PROVISIONED mode).
            table_class: Table class (STANDARD or STANDARD_IA).
            storage_gb: Initial storage in GB.

        Returns:
            The resource ID of the newly created table, which is its ARN.
        """
        # Unused draw: it keeps every later random value of a seeded run in place.
        self.world.random.randbytes(16)
        table_name = self._available_table_name(table_name, account_id, region)
        table_arn = self._generate_table_arn(table_name, account_id, region)
        resource_id = table_arn
        current_time = self._get_simulation_time()

        # Parse billing mode and table class
        billing_mode_enum = DynamoDBBillingMode(billing_mode)
        table_class_enum = DynamoDBTableClass(table_class)

        # Create the table in CREATING state
        resource = DynamoDBResource(
            id=resource_id,
            resource_type="dynamodb",
            account_id=account_id,
            region=region,
            state=ResourceState.CREATING,
            created_at=current_time,
            tags=tags or {},
            table_name=table_name,
            table_arn=table_arn,
            billing_mode=billing_mode_enum,
            read_capacity_units=rcu,
            write_capacity_units=wcu,
            table_class=table_class_enum,
            storage_gb=storage_gb,
        )

        # Add initial state transition
        resource.state_transitions.append(
            DynamoDBStateTransition(state=ResourceState.CREATING, timestamp=current_time)
        )

        # Add to world state
        self.world.add_resource(resource)

        # Track resource creation
        self.total_resources_created += 1

        # Notify observers of the initial CREATING state
        self._notify_state_change(
            resource, ResourceState.CREATING, ResourceState.CREATING, current_time
        )

        # Schedule transition to ACTIVE (10-30 seconds delay for table creation)
        delay_seconds = self.world.random.randint(10, 30)
        self.env.process(self._transition_dynamodb_to_active(resource_id, delay_seconds))

        return resource_id

    def _transition_dynamodb_to_active(
        self, resource_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to transition a DynamoDB table from CREATING to ACTIVE.

        Args:
            resource_id: The ID of the table to transition.
            delay_seconds: Delay in seconds before transition.

        Yields:
            SimPy timeout events.
        """
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None:
            logger.warning("Resource %s not found during transition", resource_id)
            return

        if not isinstance(resource, DynamoDBResource):
            logger.warning("Resource %s is not a DynamoDBResource", resource_id)
            return

        if resource.state != ResourceState.CREATING:
            logger.debug("Resource %s in unexpected state %s", resource_id, resource.state)
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        # Update state and add transition
        self.world.update_resource_state(resource.id, ResourceState.ACTIVE, current_time)
        resource.state_transitions.append(
            DynamoDBStateTransition(state=ResourceState.ACTIVE, timestamp=current_time)
        )

        self._notify_state_change(resource, old_state, ResourceState.ACTIVE, current_time)

    def delete_table(self, table_id: str) -> bool:
        """Delete a DynamoDB table.

        Transitions the table from ACTIVE to DELETING to TERMINATED states.
        Only ACTIVE tables can be deleted.

        Args:
            table_id: The ID of the table to delete.

        Returns:
            True if deletion was initiated, False if the table
            cannot be deleted (not found or not active).
        """
        resource = self.world.get_resource(table_id)
        if resource is None:
            logger.warning("delete_table: resource %s not found", table_id)
            return False

        if not isinstance(resource, DynamoDBResource):
            logger.warning(
                "delete_table: resource %s is %s, expected DynamoDBResource",
                table_id,
                type(resource).__name__,
            )
            return False

        if resource.state != ResourceState.ACTIVE:
            logger.warning(
                "delete_table: resource %s in state %s, expected ACTIVE", table_id, resource.state
            )
            return False

        current_time = self._get_simulation_time()
        old_state = resource.state

        # Transition to DELETING
        self.world.update_resource_state(resource.id, ResourceState.DELETING, current_time)
        resource.state_transitions.append(
            DynamoDBStateTransition(state=ResourceState.DELETING, timestamp=current_time)
        )
        self._notify_state_change(resource, old_state, ResourceState.DELETING, current_time)

        # Schedule transition to TERMINATED (5-15 seconds delay)
        delay_seconds = self.world.random.randint(5, 15)
        self.env.process(self._transition_dynamodb_to_terminated(table_id, delay_seconds))

        return True

    def _transition_dynamodb_to_terminated(
        self, resource_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to transition a DynamoDB table from DELETING to TERMINATED.

        Args:
            resource_id: The ID of the table to transition.
            delay_seconds: Delay in seconds before transition.

        Yields:
            SimPy timeout events.
        """
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None:
            logger.warning("Resource %s not found during transition", resource_id)
            return

        if not isinstance(resource, DynamoDBResource):
            logger.warning("Resource %s is not a DynamoDBResource", resource_id)
            return

        if resource.state != ResourceState.DELETING:
            logger.warning("Resource %s in unexpected state %s", resource_id, resource.state)
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        # Update state and add transition
        self.world.update_resource_state(resource.id, ResourceState.TERMINATED, current_time)
        resource.state_transitions.append(
            DynamoDBStateTransition(state=ResourceState.TERMINATED, timestamp=current_time)
        )

        self._notify_state_change(resource, old_state, ResourceState.TERMINATED, current_time)

    def update_table_capacity(
        self, table_id: str, rcu: int | None = None, wcu: int | None = None
    ) -> bool:
        """Update the provisioned capacity of a DynamoDB table.

        Changes the read and/or write capacity units for a provisioned table.
        The table must be in ACTIVE state.

        Args:
            table_id: The ID of the table to update.
            rcu: New read capacity units (optional).
            wcu: New write capacity units (optional).

        Returns:
            True if update was initiated, False if the table
            cannot be updated (not found, not active, or not provisioned).
        """
        resource = self.world.get_resource(table_id)
        if resource is None:
            logger.warning("update_table_capacity: resource %s not found", table_id)
            return False

        if not isinstance(resource, DynamoDBResource):
            logger.warning(
                "update_table_capacity: resource %s is %s, expected DynamoDBResource",
                table_id,
                type(resource).__name__,
            )
            return False

        if resource.state != ResourceState.ACTIVE:
            logger.warning(
                "update_table_capacity: resource %s in state %s, expected ACTIVE",
                table_id,
                resource.state,
            )
            return False

        if resource.billing_mode != DynamoDBBillingMode.PROVISIONED:
            logger.warning(
                "update_table_capacity: resource %s has billing_mode %s, expected PROVISIONED",
                table_id,
                resource.billing_mode,
            )
            return False

        current_time = self._get_simulation_time()
        old_state = resource.state

        # Write the new priced attributes *before* notifying, so the update's
        # cost delta lands at the request rather than at completion. The update
        # window bills, and a checkpoint taken inside it must
        # agree with the deltas already emitted.
        rebased: list[str] = []
        if rcu is not None:
            resource.read_capacity_units = rcu
            rebased.append("read_capacity_units")
        if wcu is not None:
            resource.write_capacity_units = wcu
            rebased.append("write_capacity_units")
        if rebased:
            self._demand_rebase(resource, *rebased)

        # Transition to UPDATING
        self.world.update_resource_state(resource.id, ResourceState.UPDATING, current_time)
        resource.state_transitions.append(
            DynamoDBStateTransition(state=ResourceState.UPDATING, timestamp=current_time)
        )
        self._notify_state_change(resource, old_state, ResourceState.UPDATING, current_time)

        # Schedule transition back to ACTIVE (5-10 seconds delay)
        delay_seconds = self.world.random.randint(5, 10)
        self.env.process(self._transition_dynamodb_update_complete(table_id, delay_seconds))

        return True

    def _transition_dynamodb_update_complete(
        self, resource_id: str, delay_seconds: int
    ) -> Generator[simpy.Event]:
        """SimPy process to transition a DynamoDB table from UPDATING to ACTIVE.

        Args:
            resource_id: The ID of the table to transition.
            delay_seconds: Delay in seconds before transition.

        Yields:
            SimPy timeout events.
        """
        yield self.env.timeout(delay_seconds)

        resource = self.world.get_resource(resource_id)
        if resource is None:
            logger.warning("Resource %s not found during transition", resource_id)
            return

        if not isinstance(resource, DynamoDBResource):
            logger.warning("Resource %s is not a DynamoDBResource", resource_id)
            return

        if resource.state != ResourceState.UPDATING:
            logger.warning("Resource %s in unexpected state %s", resource_id, resource.state)
            return

        current_time = self._get_simulation_time()
        old_state = resource.state

        # Update state and add transition
        self.world.update_resource_state(resource.id, ResourceState.ACTIVE, current_time)
        resource.state_transitions.append(
            DynamoDBStateTransition(state=ResourceState.ACTIVE, timestamp=current_time)
        )

        self._notify_state_change(resource, old_state, ResourceState.ACTIVE, current_time)
