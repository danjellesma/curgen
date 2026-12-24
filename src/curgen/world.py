"""World State container for CURGen simulation.

This module provides the WorldState class which maintains the in-memory
representation of all simulated AWS resources. It serves as the single
source of truth during simulation and provides deterministic random
number generation via seeding.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from random import Random

from curgen.lifetimes import lifetime_id
from curgen.models import EC2Resource, Resource, ResourceState, StateTransition


class ResourceExistsError(ValueError):
    """A resource was created under an ID that an existing resource still holds."""


class WorldState:
    """Container for the current state of all resources in the simulation.

    The WorldState maintains an in-memory graph of all resources and provides
    methods for querying and modifying the state. It is the single source of
    truth for resource state during simulation.

    Attributes:
        resources: Dictionary of resources keyed by ``Resource.id``. Deleted resources stay
            in it, terminated.
        current_time: Current simulation time.
        random: Seeded random number generator for deterministic simulation.
        commitment_random: Independent seeded RNG used only for commitment
            identifiers. Seeded separately from ``random`` so that purchasing
            or removing a commitment never shifts the resource stream: later
            resource IDs and their seed-derived Availability Zones stay
            byte-identical.

    Each resource also remembers the cause last attributed to its state or tag
    changes (``"scripted_event"``, ``"stochastic_event"``,
    ``"automatic_restart"``, ...). :meth:`change_cause` reads it for changes
    that complete later in a SimPy process with no active cause, falling back
    to ``"scripted_event"`` when no cause was ever stored.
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
        # Dedicated RNG for commitment identifiers, seeded separately from
        # `random` so that purchasing or removing a commitment never perturbs
        # the resource stream (see the class docstring). A string seed is
        # deterministic across runs in CPython.
        self.commitment_random: Random = Random(f"{seed}:commitments")
        # Zone pinned by an enclosing `pinned_availability_zone` block, applied to
        # resources added inside it that carry no zone of their own.
        self._pinned_availability_zone: str | None = None
        # resource_id -> cause last attributed to that resource's state or tag
        # changes. Used by delayed transitions that run in their own SimPy
        # process after the cause's context has exited.
        self._change_causes: dict[str, str] = {}
        # AWS ID -> number of resources created under it, for reused IDs only.
        self._lifetimes: dict[str, int] = {}

    @contextmanager
    def pinned_availability_zone(self, zone: str | None) -> Iterator[None]:
        """Place resources added inside the block in one Availability Zone.

        Every resource added while the block is active that has no zone of its own
        gets ``zone`` pinned on it before it is stored, so the renderers bill it in
        that zone instead of the seed-derived one. A resource that already carries a
        zone keeps it, and ``None`` leaves placement unchanged. Blocks nest: the
        innermost pin wins and the previous value is restored on exit.

        Args:
            zone: The Availability Zone to pin, e.g. ``"us-east-1c"``, or ``None``
                to leave placement to the resource.

        Yields:
            None. The pin applies for the duration of the ``with`` block.
        """
        previous = self._pinned_availability_zone
        self._pinned_availability_zone = zone
        try:
            yield
        finally:
            self._pinned_availability_zone = previous

    def set_change_cause(self, resource_id: str, cause: str) -> None:
        """Record the cause last attributed to a resource's change.

        Called by the director whenever a state or tag change runs with an
        active cause. Delayed transitions for the same resource later read it
        back through :meth:`change_cause`.

        Args:
            resource_id: The ID of the resource that changed.
            cause: The cause to remember, e.g. ``"scripted_event"``,
                ``"stochastic_event"`` or ``"automatic_restart"``.
        """
        self._change_causes[resource_id] = cause

    def change_cause(self, resource_id: str) -> str:
        """Return the cause attributed to a resource's latest change.

        Delayed state transitions run in their own SimPy process, after the
        context that started them has exited, so they inherit the cause stored
        by the transition that began them. A resource with no stored cause
        (for example baseline or directly driven resources) reports
        ``"scripted_event"``.

        Args:
            resource_id: The ID of the resource to look up.

        Returns:
            The stored cause, or ``"scripted_event"`` when none was stored.
        """
        return self._change_causes.get(resource_id, "scripted_event")

    def add_resource(self, resource: Resource) -> None:
        """Add a resource to the world state.

        A resource with no zone of its own inherits the zone pinned by an enclosing
        :meth:`pinned_availability_zone` block, which must be set before the resource
        is stored so the interval ledger and every renderer see the same zone.

        An ID whose previous resource is terminated can be used again, as on AWS. The new
        resource then gets an ``id`` of its own (see :mod:`curgen.lifetimes`), so callers
        must read ``resource.id`` back afterwards rather than keep the ID they built.

        Args:
            resource: The resource to add. Its ``id`` is updated when it reuses one.

        Raises:
            ResourceExistsError: If a resource with the same ID exists and is not
                terminated, including one that is still being deleted.
        """
        if resource.id in self.resources:
            aws_id = resource.id
            lifetime = self._lifetimes.get(aws_id, 1)
            latest = self.resources.get(lifetime_id(aws_id, lifetime))
            if latest is not None and latest.state != ResourceState.TERMINATED:
                raise ResourceExistsError(
                    f"Resource {aws_id} already exists (state: {latest.state.value}). "
                    "Its name can be used again only once its deletion has finished."
                )
            self._lifetimes[aws_id] = lifetime + 1
            resource.id = lifetime_id(aws_id, lifetime + 1)
        if self._pinned_availability_zone is not None and resource.availability_zone is None:
            resource.availability_zone = self._pinned_availability_zone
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
