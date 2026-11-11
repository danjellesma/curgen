"""World State container for CURGen simulation.

This module provides the WorldState class which maintains the in-memory
representation of all simulated AWS resources. It serves as the single
source of truth during simulation and provides deterministic random
number generation via seeding.
"""

from datetime import datetime
from random import Random

from curgen.models import EC2Resource, Resource, ResourceState, StateTransition


class WorldState:
    """Container for the current state of all resources in the simulation.

    The WorldState maintains an in-memory graph of all resources and provides
    methods for querying and modifying the state. It is the single source of
    truth for resource state during simulation.

    Attributes:
        resources: Dictionary of resources keyed by resource ID.
        current_time: Current simulation time.
        random: Seeded random number generator for deterministic simulation.
    """

    def __init__(self, seed: int) -> None:
        """Initialize world state with a seed for deterministic random generation.

        Args:
            seed: Integer seed for the random number generator. Using the same
                  seed with the same scenario produces identical output.
        """
        self.resources: dict[str, Resource] = {}
        self.current_time: datetime = datetime.min
        self.random: Random = Random(seed)

    def add_resource(self, resource: Resource) -> None:
        """Add a resource to the world state.

        Args:
            resource: The resource to add.

        Raises:
            ValueError: If a resource with the same ID already exists.
        """
        if resource.id in self.resources:
            raise ValueError(f"Resource {resource.id} already exists")
        self.resources[resource.id] = resource

    def get_resource(self, resource_id: str) -> Resource | None:
        """Get a resource by ID.

        Args:
            resource_id: The ID of the resource to retrieve.

        Returns:
            The resource if found, None otherwise.
        """
        return self.resources.get(resource_id)

    def get_active_resources(self) -> list[Resource]:
        """Get all non-terminated resources.

        Returns:
            List of resources that are not in the TERMINATED state.
        """
        return [
            resource
            for resource in self.resources.values()
            if resource.state != ResourceState.TERMINATED
        ]

    def update_resource_state(
        self,
        resource_id: str,
        new_state: ResourceState,
        timestamp: datetime,
    ) -> None:
        """Update the state of a resource.

        For EC2Resource instances, this also records the state transition
        in the state_transitions list for audit trail and cost calculation.

        Args:
            resource_id: The ID of the resource to update.
            new_state: The new state to set.
            timestamp: When the state change occurred.

        Raises:
            KeyError: If the resource does not exist.
        """
        resource = self.resources.get(resource_id)
        if resource is None:
            raise KeyError(f"Resource {resource_id} not found")

        # Record state transition for EC2 resources
        if isinstance(resource, EC2Resource):
            transition = StateTransition(state=new_state, timestamp=timestamp)
            resource.state_transitions.append(transition)

        # Update the resource state
        resource.state = new_state

    def get_all_resources(self) -> list[Resource]:
        """Get all resources in the world state.

        Returns:
            List of all resources.
        """
        return list(self.resources.values())

    def get_resources_by_state(self, state: ResourceState) -> list[Resource]:
        """Get all resources in a specific state.

        Args:
            state: The state to filter by.

        Returns:
            List of resources in the specified state.
        """
        return [r for r in self.resources.values() if r.state == state]

    def get_resources_by_type(self, resource_type: str) -> list[Resource]:
        """Get all resources of a specific type.

        Args:
            resource_type: The type to filter by.

        Returns:
            List of resources of the specified type.
        """
        return [r for r in self.resources.values() if r.resource_type == resource_type]

    def remove_resource(self, resource_id: str) -> Resource | None:
        """Remove a resource from the world state.

        Args:
            resource_id: The ID of the resource to remove.

        Returns:
            The removed resource if found, None otherwise.
        """
        return self.resources.pop(resource_id, None)

    def __len__(self) -> int:
        """Return the number of resources in the world state."""
        return len(self.resources)
