"""Abstract base class for CURGen observers.

Observers subscribe to World State changes and export data in various formats.
Each observer implements the Observer pattern, receiving notifications about
state changes and time boundaries from the FluxDirector.
"""

from abc import ABC, abstractmethod
from datetime import datetime
from pathlib import Path

from curgen.models import Resource, ResourceState
from curgen.world import WorldState


class Observer(ABC):
    """Abstract base class for all CURGen observers.

    Observers are read-only plugins that subscribe to World State changes
    and export data in specific formats (CUR, ground truth, etc.).

    Attributes:
        output_dir: Directory where output files will be written.
        world_state: Reference to the shared WorldState container.
    """

    def __init__(self, output_dir: Path, world_state: WorldState) -> None:
        """Initialize the observer.

        Args:
            output_dir: Directory where output files will be written.
            world_state: Reference to the shared WorldState container.
        """
        self.output_dir = output_dir
        self.world_state = world_state

    @abstractmethod
    def on_state_change(
        self,
        resource: Resource,
        old_state: ResourceState,
        new_state: ResourceState,
        timestamp: datetime,
    ) -> None:
        """Handle a resource state change event.

        Called by the FluxDirector whenever a resource transitions between states.
        Implementations should record/export the state change as appropriate for
        their output format.

        Args:
            resource: The resource that changed state.
            old_state: The previous state of the resource.
            new_state: The new state of the resource.
            timestamp: The simulation time when the change occurred.
        """
        ...

    @abstractmethod
    def on_hour_boundary(
        self,
        hour: int,
        timestamp: datetime,
    ) -> None:
        """Handle an hour boundary event.

        Called by the FluxDirector at each hour boundary during simulation.
        Implementations may use this to generate periodic snapshots or
        accumulate hourly metrics.

        Args:
            hour: The hour of day (0-23) that just completed.
            timestamp: The simulation time at the hour boundary.
        """
        ...

    @abstractmethod
    def on_tag_change(
        self,
        resource: Resource,
        old_tags: dict[str, str],
        new_tags: dict[str, str],
        timestamp: datetime,
    ) -> None:
        """Handle a resource tag change event.

        Called by the FluxDirector whenever a resource's tags are modified.
        Implementations should record/export the tag change as appropriate for
        their output format.

        Args:
            resource: The resource whose tags changed.
            old_tags: The previous tags of the resource.
            new_tags: The new tags of the resource.
            timestamp: The simulation time when the change occurred.
        """
        ...

    @abstractmethod
    def finalize(self) -> None:
        """Finalize and flush all output data.

        Called at the end of the simulation to ensure all buffered data
        is written to disk. Implementations should close any open files
        and perform final cleanup.
        """
        ...
