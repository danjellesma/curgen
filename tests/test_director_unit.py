"""Unit tests for FluxDirector core methods.

This module contains unit tests for the FluxDirector class, focusing on:
- Observer notification methods (state changes, tag changes)
- Scripted event execution for various action types
- Event filtering by hour
- Error handling for invalid/unsupported actions
- Selector failures (no resources found)
- Hour boundary handling
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from curgen.director import FluxDirector
from curgen.models import (
    EBSResource,
    EBSState,
    EC2Resource,
    ELBResource,
    LambdaResource,
    LambdaState,
    Resource,
    ResourceState,
)
from curgen.observers.base import Observer
from curgen.scenario import (
    AccountConfig,
    ScenarioConfig,
    ScriptedEvent,
    SimulationConfig,
)
from curgen.world import WorldState

if TYPE_CHECKING:
    pass


# ===========================================================================
# Helper Functions
# ===========================================================================


def get_resources_by_type_str(world: WorldState, resource_type_str: str) -> list[Resource]:
    """Filter resources by resource_type string attribute.

    Args:
        world: The world state.
        resource_type_str: The resource_type string to filter by (e.g., "elb").

    Returns:
        List of matching resources.
    """
    return [r for r in world.resources.values() if r.resource_type == resource_type_str]


# ===========================================================================
# Test Fixtures
# ===========================================================================


class MockObserver(Observer):
    """Mock observer that records all notifications."""

    def __init__(self, output_dir: Path, world_state: WorldState) -> None:
        super().__init__(output_dir, world_state)
        self.state_changes: list[tuple[Resource, ResourceState, ResourceState, datetime]] = []
        self.tag_changes: list[tuple[Resource, dict[str, str], dict[str, str], datetime]] = []
        self.hour_boundaries: list[tuple[int, datetime]] = []
        self.finalized: bool = False

    def on_state_change(
        self,
        resource: Resource,
        old_state: ResourceState,
        new_state: ResourceState,
        timestamp: datetime,
    ) -> None:
        self.state_changes.append((resource, old_state, new_state, timestamp))

    def on_tag_change(
        self,
        resource: Resource,
        old_tags: dict[str, str],
        new_tags: dict[str, str],
        timestamp: datetime,
    ) -> None:
        self.tag_changes.append((resource, old_tags, new_tags, timestamp))

    def on_hour_boundary(
        self,
        hour: int,
        timestamp: datetime,
    ) -> None:
        self.hour_boundaries.append((hour, timestamp))

    def finalize(self) -> None:
        self.finalized = True


@pytest.fixture
def output_dir(tmp_path: Path) -> Path:
    """Create temporary output directory."""
    return tmp_path


@pytest.fixture
def minimal_scenario() -> ScenarioConfig:
    """Create a minimal scenario configuration for testing."""
    return ScenarioConfig(
        scenario_name="Test Scenario",
        version="1.0",
        company="TestCo",
        simulation=SimulationConfig(
            start_date=datetime(2024, 1, 1, 0, 0, 0),
            duration_hours=24,
            accounts=[
                AccountConfig(
                    id="123456789012",
                    name="test-account",
                    regions=["us-east-1"],
                )
            ],
        ),
        seed=42,
        scripted_events=[],
    )


@pytest.fixture
def scenario_with_events() -> ScenarioConfig:
    """Create a scenario with scripted events for testing."""
    return ScenarioConfig(
        scenario_name="Event Test Scenario",
        version="1.0",
        company="TestCo",
        simulation=SimulationConfig(
            start_date=datetime(2024, 1, 1, 0, 0, 0),
            duration_hours=72,
            accounts=[
                AccountConfig(
                    id="123456789012",
                    name="test-account",
                    regions=["us-east-1"],
                )
            ],
        ),
        seed=42,
        scripted_events=[
            ScriptedEvent(hour=0, action="launch_instances", count=3, instance_type="t3.micro"),
            ScriptedEvent(hour=12, action="launch_instances", count=2, instance_type="m5.large"),
            ScriptedEvent(
                hour=24,
                action="terminate_instances",
                count=2,
                selector="instance_type=t3.micro",
            ),
            ScriptedEvent(
                hour=36,
                action="stop_instances",
                count=1,
                selector="instance_type=m5.large",
            ),
            ScriptedEvent(
                hour=48,
                action="modify_tags",
                count=1,
                selector="state=running",
                tags={"Environment": "production"},
            ),
        ],
    )


@pytest.fixture
def director(minimal_scenario: ScenarioConfig, output_dir: Path) -> FluxDirector:
    """Create a FluxDirector instance with minimal scenario."""
    return FluxDirector(scenario=minimal_scenario, output_dir=output_dir)


@pytest.fixture
def director_with_events(scenario_with_events: ScenarioConfig, output_dir: Path) -> FluxDirector:
    """Create a FluxDirector instance with scripted events."""
    return FluxDirector(scenario=scenario_with_events, output_dir=output_dir)


# ===========================================================================
# Test _notify_state_change
# ===========================================================================


class TestNotifyStateChange:
    """Tests for the _notify_state_change method."""

    def test_notifies_single_observer(self, director: FluxDirector, output_dir: Path) -> None:
        """Test that state change is notified to a single observer."""
        observer = MockObserver(output_dir, director.world)
        director.add_observer(observer)

        resource = EC2Resource(
            id="i-test123",
            resource_type="ec2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.PENDING,
            created_at=datetime(2024, 1, 1),
            instance_type="t3.micro",
            launch_time=datetime(2024, 1, 1),
        )
        timestamp = datetime(2024, 1, 1, 12, 0, 0)

        director._notify_state_change(
            resource, ResourceState.PENDING, ResourceState.RUNNING, timestamp
        )

        assert len(observer.state_changes) == 1
        recorded = observer.state_changes[0]
        assert recorded[0] == resource
        assert recorded[1] == ResourceState.PENDING
        assert recorded[2] == ResourceState.RUNNING
        assert recorded[3] == timestamp

    def test_notifies_multiple_observers(self, director: FluxDirector, output_dir: Path) -> None:
        """Test that state change is notified to all observers."""
        observer1 = MockObserver(output_dir, director.world)
        observer2 = MockObserver(output_dir, director.world)
        observer3 = MockObserver(output_dir, director.world)

        director.add_observer(observer1)
        director.add_observer(observer2)
        director.add_observer(observer3)

        resource = EC2Resource(
            id="i-test123",
            resource_type="ec2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=datetime(2024, 1, 1),
            instance_type="t3.micro",
            launch_time=datetime(2024, 1, 1),
        )
        timestamp = datetime(2024, 1, 1, 12, 0, 0)

        director._notify_state_change(
            resource, ResourceState.RUNNING, ResourceState.STOPPING, timestamp
        )

        for observer in [observer1, observer2, observer3]:
            assert len(observer.state_changes) == 1
            assert observer.state_changes[0][2] == ResourceState.STOPPING

    def test_notifies_no_observers_when_empty(self, director: FluxDirector) -> None:
        """Test that notification with no observers does not raise."""
        resource = EC2Resource(
            id="i-test123",
            resource_type="ec2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=datetime(2024, 1, 1),
            instance_type="t3.micro",
            launch_time=datetime(2024, 1, 1),
        )
        # Should not raise
        director._notify_state_change(
            resource,
            ResourceState.RUNNING,
            ResourceState.TERMINATED,
            datetime(2024, 1, 1),
        )

    def test_observer_receives_correct_resource_type(
        self, director: FluxDirector, output_dir: Path
    ) -> None:
        """Test that observer receives the correct resource type."""
        observer = MockObserver(output_dir, director.world)
        director.add_observer(observer)

        resource = EBSResource(
            id="vol-test123",
            resource_type="ebs",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.PENDING,
            created_at=datetime(2024, 1, 1),
            volume_type="gp3",
            size_gb=100,
            ebs_state=EBSState.CREATING,
        )

        director._notify_state_change(
            resource, ResourceState.PENDING, ResourceState.RUNNING, datetime(2024, 1, 1)
        )

        assert len(observer.state_changes) == 1
        assert isinstance(observer.state_changes[0][0], EBSResource)
        assert observer.state_changes[0][0].resource_type == "ebs"


# ===========================================================================
# Test _notify_tag_change
# ===========================================================================


class TestNotifyTagChange:
    """Tests for the _notify_tag_change method."""

    def test_notifies_single_observer_of_tag_change(
        self, director: FluxDirector, output_dir: Path
    ) -> None:
        """Test that tag change is notified to a single observer."""
        observer = MockObserver(output_dir, director.world)
        director.add_observer(observer)

        resource = EC2Resource(
            id="i-test123",
            resource_type="ec2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=datetime(2024, 1, 1),
            instance_type="t3.micro",
            launch_time=datetime(2024, 1, 1),
            tags={"Name": "test"},
        )
        old_tags = {"Name": "test"}
        new_tags = {"Name": "test", "Environment": "prod"}
        timestamp = datetime(2024, 1, 1, 12, 0, 0)

        director._notify_tag_change(resource, old_tags, new_tags, timestamp)

        assert len(observer.tag_changes) == 1
        recorded = observer.tag_changes[0]
        assert recorded[0] == resource
        assert recorded[1] == old_tags
        assert recorded[2] == new_tags
        assert recorded[3] == timestamp

    def test_notifies_multiple_observers_of_tag_change(
        self, director: FluxDirector, output_dir: Path
    ) -> None:
        """Test that tag change is notified to all observers."""
        observer1 = MockObserver(output_dir, director.world)
        observer2 = MockObserver(output_dir, director.world)

        director.add_observer(observer1)
        director.add_observer(observer2)

        resource = EC2Resource(
            id="i-test123",
            resource_type="ec2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=datetime(2024, 1, 1),
            instance_type="t3.micro",
            launch_time=datetime(2024, 1, 1),
        )
        old_tags: dict[str, str] = {}
        new_tags = {"Team": "engineering"}

        director._notify_tag_change(resource, old_tags, new_tags, datetime(2024, 1, 1))

        for observer in [observer1, observer2]:
            assert len(observer.tag_changes) == 1
            assert observer.tag_changes[0][2] == new_tags

    def test_tag_removal_is_notified(self, director: FluxDirector, output_dir: Path) -> None:
        """Test that tag removal is properly notified."""
        observer = MockObserver(output_dir, director.world)
        director.add_observer(observer)

        resource = EC2Resource(
            id="i-test123",
            resource_type="ec2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=datetime(2024, 1, 1),
            instance_type="t3.micro",
            launch_time=datetime(2024, 1, 1),
        )
        old_tags = {"Team": "engineering", "Environment": "prod"}
        new_tags = {"Team": "engineering"}

        director._notify_tag_change(resource, old_tags, new_tags, datetime(2024, 1, 1))

        assert len(observer.tag_changes) == 1
        assert "Environment" in observer.tag_changes[0][1]
        assert "Environment" not in observer.tag_changes[0][2]


# ===========================================================================
# Test _get_events_for_hour
# ===========================================================================


class TestGetEventsForHour:
    """Tests for the _get_events_for_hour method."""

    def test_returns_events_for_matching_hour(self, director_with_events: FluxDirector) -> None:
        """Test that events for the specified hour are returned."""
        events = director_with_events._get_events_for_hour(0)
        assert len(events) == 1
        assert events[0].action == "launch_instances"
        assert events[0].count == 3

    def test_returns_empty_for_hour_without_events(
        self, director_with_events: FluxDirector
    ) -> None:
        """Test that empty list is returned for hours without events."""
        events = director_with_events._get_events_for_hour(5)
        assert events == []

    def test_returns_multiple_events_for_same_hour(self, output_dir: Path) -> None:
        """Test that multiple events at the same hour are all returned."""
        scenario = ScenarioConfig(
            scenario_name="Multi-Event Test",
            version="1.0",
            company="TestCo",
            simulation=SimulationConfig(
                start_date=datetime(2024, 1, 1),
                duration_hours=24,
                accounts=[AccountConfig(id="123456789012", name="test", regions=["us-east-1"])],
            ),
            seed=42,
            scripted_events=[
                ScriptedEvent(hour=10, action="launch_instances", count=1),
                ScriptedEvent(
                    hour=10, action="launch_instances", count=2, instance_type="m5.large"
                ),
            ],
        )
        director = FluxDirector(scenario=scenario, output_dir=output_dir)

        events = director._get_events_for_hour(10)
        assert len(events) == 2
        assert events[0].count == 1
        assert events[1].count == 2

    def test_filters_events_by_exact_hour(self, director_with_events: FluxDirector) -> None:
        """Test that only exact hour matches are returned."""
        # Hour 12 should have launch_instances event
        events_12 = director_with_events._get_events_for_hour(12)
        assert len(events_12) == 1
        assert events_12[0].instance_type == "m5.large"

        # Hour 11 should have no events
        events_11 = director_with_events._get_events_for_hour(11)
        assert len(events_11) == 0

        # Hour 13 should have no events
        events_13 = director_with_events._get_events_for_hour(13)
        assert len(events_13) == 0


# ===========================================================================
# Test _execute_scripted_event - Launch Instances
# ===========================================================================


class TestExecuteScriptedEventLaunch:
    """Tests for launch_instances action execution."""

    def test_launch_instances_creates_resources(self, director: FluxDirector) -> None:
        """Test that launch_instances creates the correct number of resources."""
        event = ScriptedEvent(
            hour=0,
            action="launch_instances",
            count=5,
            instance_type="t3.micro",
        )

        director._execute_scripted_event(event)

        resources = director.world.get_all_resources()
        assert len(resources) == 5
        for resource in resources:
            assert isinstance(resource, EC2Resource)
            assert resource.instance_type == "t3.micro"
            assert resource.state == ResourceState.PENDING

    def test_launch_instances_with_tags(self, director: FluxDirector) -> None:
        """Test that launch_instances applies tags correctly."""
        event = ScriptedEvent(
            hour=0,
            action="launch_instances",
            count=2,
            instance_type="m5.large",
            tags={"Environment": "dev", "Team": "platform"},
        )

        director._execute_scripted_event(event)

        resources = director.world.get_all_resources()
        for resource in resources:
            assert resource.tags["Environment"] == "dev"
            assert resource.tags["Team"] == "platform"

    def test_launch_instances_default_count_is_one(self, director: FluxDirector) -> None:
        """Test that count defaults to 1 when not specified."""
        event = ScriptedEvent(
            hour=0,
            action="launch_instances",
            instance_type="t3.micro",
        )

        director._execute_scripted_event(event)

        resources = director.world.get_all_resources()
        assert len(resources) == 1

    def test_launch_instances_default_instance_type(self, director: FluxDirector) -> None:
        """Test that instance_type defaults to t3.micro when not specified."""
        event = ScriptedEvent(hour=0, action="launch_instances", count=1)

        director._execute_scripted_event(event)

        resources = director.world.get_all_resources()
        assert len(resources) == 1
        assert isinstance(resources[0], EC2Resource)
        assert resources[0].instance_type == "t3.micro"

    def test_launch_instances_increments_resources_created(self, director: FluxDirector) -> None:
        """Test that total_resources_created is incremented."""
        assert director.total_resources_created == 0

        event = ScriptedEvent(hour=0, action="launch_instances", count=3)
        director._execute_scripted_event(event)

        assert director.total_resources_created == 3


# ===========================================================================
# Test _execute_scripted_event - Terminate Instances
# ===========================================================================


class TestExecuteScriptedEventTerminate:
    """Tests for terminate_instances action execution."""

    def test_terminate_instances_changes_state(self, director: FluxDirector) -> None:
        """Test that terminate_instances transitions resources to STOPPING."""
        # First launch some instances
        launch_event = ScriptedEvent(
            hour=0, action="launch_instances", count=3, instance_type="t3.micro"
        )
        director._execute_scripted_event(launch_event)

        # Manually set resources to RUNNING for termination
        for resource in director.world.get_all_resources():
            resource.state = ResourceState.RUNNING

        # Terminate 2 instances
        term_event = ScriptedEvent(
            hour=1,
            action="terminate_instances",
            count=2,
            selector="instance_type=t3.micro",
        )
        director._execute_scripted_event(term_event)

        # Check states
        stopping = director.world.get_resources_by_state(ResourceState.STOPPING)
        running = director.world.get_resources_by_state(ResourceState.RUNNING)
        assert len(stopping) == 2
        assert len(running) == 1

    def test_terminate_with_no_matching_selector(self, director: FluxDirector) -> None:
        """Test terminate with selector that matches nothing."""
        launch_event = ScriptedEvent(
            hour=0, action="launch_instances", count=2, instance_type="t3.micro"
        )
        director._execute_scripted_event(launch_event)

        for resource in director.world.get_all_resources():
            resource.state = ResourceState.RUNNING

        # Try to terminate m5.large instances (none exist)
        term_event = ScriptedEvent(
            hour=1,
            action="terminate_instances",
            count=5,
            selector="instance_type=m5.large",
        )
        director._execute_scripted_event(term_event)

        # No resources should be stopping
        stopping = director.world.get_resources_by_state(ResourceState.STOPPING)
        assert len(stopping) == 0

    def test_terminate_with_selector_and_no_count_terminates_all_matching(
        self, director: FluxDirector
    ) -> None:
        """When selector is given and count is None, terminate ALL matching resources."""
        # Launch 5 dev instances and 2 prod instances
        launch_dev = ScriptedEvent(
            hour=0,
            action="launch_instances",
            count=5,
            instance_type="t3.micro",
            tags={"env": "dev"},
        )
        launch_prod = ScriptedEvent(
            hour=0,
            action="launch_instances",
            count=2,
            instance_type="t3.micro",
            tags={"env": "prod"},
        )
        director._execute_scripted_event(launch_dev)
        director._execute_scripted_event(launch_prod)

        for resource in director.world.get_all_resources():
            resource.state = ResourceState.RUNNING

        # Terminate with selector and no explicit count
        term_event = ScriptedEvent(
            hour=1,
            action="terminate_instances",
            count=None,
            selector="tag:env=dev",
        )
        director._execute_scripted_event(term_event)

        dev_resources = [
            r for r in director.world.get_all_resources() if r.tags.get("env") == "dev"
        ]
        prod_resources = [
            r for r in director.world.get_all_resources() if r.tags.get("env") == "prod"
        ]

        # All 5 dev resources must be stopping
        assert len(dev_resources) == 5
        assert all(r.state == ResourceState.STOPPING for r in dev_resources)

        # All 2 prod resources must remain running
        assert len(prod_resources) == 2
        assert all(r.state == ResourceState.RUNNING for r in prod_resources)

    def test_terminate_without_selector_and_no_count_defaults_to_one(
        self, director: FluxDirector
    ) -> None:
        """When neither selector nor count is given, preserve today's behavior (one resource)."""
        launch_event = ScriptedEvent(
            hour=0, action="launch_instances", count=4, instance_type="t3.micro"
        )
        director._execute_scripted_event(launch_event)

        for resource in director.world.get_all_resources():
            resource.state = ResourceState.RUNNING

        term_event = ScriptedEvent(
            hour=1,
            action="terminate_instances",
            count=None,
            selector=None,
        )
        director._execute_scripted_event(term_event)

        stopping = director.world.get_resources_by_state(ResourceState.STOPPING)
        running = director.world.get_resources_by_state(ResourceState.RUNNING)
        assert len(stopping) == 1
        assert len(running) == 3

    def test_delete_volumes_with_selector_no_count_deletes_all_matching(
        self, director: FluxDirector
    ) -> None:
        """The same rule applies across terminate/delete family (e.g. delete_volumes)."""
        create_vol_event = ScriptedEvent(
            hour=0, action="create_volumes", count=3, volume_type="gp3", tags={"tier": "temp"}
        )
        create_keep_event = ScriptedEvent(
            hour=0, action="create_volumes", count=2, volume_type="gp3", tags={"tier": "keep"}
        )
        director._execute_scripted_event(create_vol_event)
        director._execute_scripted_event(create_keep_event)

        for resource in director.world.get_all_resources():
            if isinstance(resource, EBSResource):
                resource.ebs_state = EBSState.AVAILABLE

        delete_event = ScriptedEvent(
            hour=1,
            action="delete_volumes",
            count=None,
            selector="tag:tier=temp",
        )
        director._execute_scripted_event(delete_event)

        volumes = [r for r in director.world.get_all_resources() if isinstance(r, EBSResource)]
        temp_vols = [v for v in volumes if v.tags.get("tier") == "temp"]
        keep_vols = [v for v in volumes if v.tags.get("tier") == "keep"]

        assert len(temp_vols) == 3
        assert all(v.ebs_state == EBSState.DELETING for v in temp_vols)
        assert all(v.state == ResourceState.STOPPING for v in temp_vols)
        assert len(keep_vols) == 2
        assert all(v.ebs_state == EBSState.AVAILABLE for v in keep_vols)


# ===========================================================================
# Test _execute_scripted_event - Stop Instances
# ===========================================================================


class TestExecuteScriptedEventStop:
    """Tests for stop_instances action execution."""

    def test_stop_instances_changes_state(self, director: FluxDirector) -> None:
        """Test that stop_instances transitions running resources to STOPPING."""
        # Launch and set to RUNNING
        launch_event = ScriptedEvent(
            hour=0, action="launch_instances", count=4, instance_type="t3.micro"
        )
        director._execute_scripted_event(launch_event)

        for resource in director.world.get_all_resources():
            resource.state = ResourceState.RUNNING

        # Stop 2 instances
        stop_event = ScriptedEvent(
            hour=1,
            action="stop_instances",
            count=2,
            selector="instance_type=t3.micro",
        )
        director._execute_scripted_event(stop_event)

        stopping = director.world.get_resources_by_state(ResourceState.STOPPING)
        running = director.world.get_resources_by_state(ResourceState.RUNNING)
        assert len(stopping) == 2
        assert len(running) == 2

    def test_stop_non_running_instance_fails_silently(self, director: FluxDirector) -> None:
        """Test that stopping non-running instances does not change state."""
        launch_event = ScriptedEvent(
            hour=0, action="launch_instances", count=2, instance_type="t3.micro"
        )
        director._execute_scripted_event(launch_event)

        # Leave in PENDING state (stop should fail)
        stop_event = ScriptedEvent(
            hour=1,
            action="stop_instances",
            count=2,
            selector="instance_type=t3.micro",
        )
        director._execute_scripted_event(stop_event)

        # All should still be PENDING
        pending = director.world.get_resources_by_state(ResourceState.PENDING)
        assert len(pending) == 2


# ===========================================================================
# Test _execute_scripted_event - Start Instances
# ===========================================================================


class TestExecuteScriptedEventStart:
    """Tests for start_instances action execution."""

    def test_start_stopped_instances(self, director: FluxDirector) -> None:
        """Test that start_instances transitions stopped resources to PENDING."""
        launch_event = ScriptedEvent(
            hour=0, action="launch_instances", count=3, instance_type="t3.micro"
        )
        director._execute_scripted_event(launch_event)

        # Set to STOPPED
        for resource in director.world.get_all_resources():
            resource.state = ResourceState.STOPPED

        # Start 2 instances
        start_event = ScriptedEvent(
            hour=1,
            action="start_instances",
            count=2,
            selector="instance_type=t3.micro",
        )
        director._execute_scripted_event(start_event)

        pending = director.world.get_resources_by_state(ResourceState.PENDING)
        stopped = director.world.get_resources_by_state(ResourceState.STOPPED)
        assert len(pending) == 2
        assert len(stopped) == 1

    def test_start_non_stopped_instance_fails_silently(self, director: FluxDirector) -> None:
        """Test that starting non-stopped instances does not change state."""
        launch_event = ScriptedEvent(
            hour=0, action="launch_instances", count=2, instance_type="t3.micro"
        )
        director._execute_scripted_event(launch_event)

        for resource in director.world.get_all_resources():
            resource.state = ResourceState.RUNNING

        start_event = ScriptedEvent(
            hour=1,
            action="start_instances",
            count=2,
            selector="instance_type=t3.micro",
        )
        director._execute_scripted_event(start_event)

        running = director.world.get_resources_by_state(ResourceState.RUNNING)
        assert len(running) == 2


# ===========================================================================
# Test _execute_scripted_event - Modify Tags
# ===========================================================================


class TestExecuteScriptedEventModifyTags:
    """Tests for modify_tags action execution."""

    def test_modify_tags_updates_resource(self, director: FluxDirector, output_dir: Path) -> None:
        """Test that modify_tags updates resource tags."""
        observer = MockObserver(output_dir, director.world)
        director.add_observer(observer)

        launch_event = ScriptedEvent(
            hour=0,
            action="launch_instances",
            count=1,
            instance_type="t3.micro",
            tags={"Name": "test"},
        )
        director._execute_scripted_event(launch_event)

        resource = director.world.get_all_resources()[0]
        resource.state = ResourceState.RUNNING

        modify_event = ScriptedEvent(
            hour=1,
            action="modify_tags",
            count=1,
            selector="state=running",
            tags={"Environment": "production"},
        )
        director._execute_scripted_event(modify_event)

        assert resource.tags["Environment"] == "production"
        assert resource.tags["Name"] == "test"

    def test_modify_tags_notifies_observers(self, director: FluxDirector, output_dir: Path) -> None:
        """Test that modify_tags triggers observer notification."""
        observer = MockObserver(output_dir, director.world)
        director.add_observer(observer)

        launch_event = ScriptedEvent(
            hour=0, action="launch_instances", count=1, instance_type="t3.micro"
        )
        director._execute_scripted_event(launch_event)

        resource = director.world.get_all_resources()[0]
        resource.state = ResourceState.RUNNING

        modify_event = ScriptedEvent(
            hour=1,
            action="modify_tags",
            count=1,
            selector="state=running",
            tags={"Team": "platform"},
        )
        director._execute_scripted_event(modify_event)

        assert len(observer.tag_changes) == 1
        assert observer.tag_changes[0][2]["Team"] == "platform"


# ===========================================================================
# Test _execute_scripted_event - Load Balancers
# ===========================================================================


class TestExecuteScriptedEventLoadBalancers:
    """Tests for load balancer related actions."""

    def test_create_load_balancers(self, director: FluxDirector) -> None:
        """Test that create_load_balancers creates ELB resources."""
        event = ScriptedEvent(
            hour=0,
            action="create_load_balancers",
            count=2,
            tags={"Environment": "dev"},
        )

        director._execute_scripted_event(event)

        resources = get_resources_by_type_str(director.world, "elb")
        assert len(resources) == 2
        for resource in resources:
            assert isinstance(resource, ELBResource)
            assert resource.state == ResourceState.PROVISIONING

    def test_delete_load_balancers(self, director: FluxDirector) -> None:
        """Test that delete_load_balancers terminates ELB resources."""
        create_event = ScriptedEvent(hour=0, action="create_load_balancers", count=3)
        director._execute_scripted_event(create_event)

        for resource in get_resources_by_type_str(director.world, "elb"):
            resource.state = ResourceState.ACTIVE

        delete_event = ScriptedEvent(
            hour=1,
            action="delete_load_balancers",
            count=2,
            selector="resource_type=elb",
        )
        director._execute_scripted_event(delete_event)

        terminated = [
            r
            for r in get_resources_by_type_str(director.world, "elb")
            if r.state == ResourceState.TERMINATED
        ]
        active = director.world.get_resources_by_state(ResourceState.ACTIVE)
        assert len(terminated) == 2
        assert len(active) == 1


# ===========================================================================
# Test _execute_scripted_event - EBS Volumes
# ===========================================================================


class TestExecuteScriptedEventVolumes:
    """Tests for EBS volume related actions."""

    def test_create_volumes(self, director: FluxDirector) -> None:
        """Test that create_volumes creates EBS resources."""
        event = ScriptedEvent(
            hour=0,
            action="create_volumes",
            count=2,
            volume_type="gp3",
            size_gb=100,
        )

        director._execute_scripted_event(event)

        resources = get_resources_by_type_str(director.world, "ebs")
        assert len(resources) == 2
        for resource in resources:
            assert isinstance(resource, EBSResource)
            assert resource.size_gb == 100

    def test_delete_volumes(self, director: FluxDirector) -> None:
        """Test that delete_volumes removes EBS resources."""
        create_event = ScriptedEvent(hour=0, action="create_volumes", count=3)
        director._execute_scripted_event(create_event)

        for resource in get_resources_by_type_str(director.world, "ebs"):
            if isinstance(resource, EBSResource):
                resource.ebs_state = EBSState.AVAILABLE
                resource.state = ResourceState.RUNNING

        delete_event = ScriptedEvent(
            hour=1,
            action="delete_volumes",
            count=2,
            selector="resource_type=ebs",
        )
        director._execute_scripted_event(delete_event)

        stopping = director.world.get_resources_by_state(ResourceState.STOPPING)
        assert len(stopping) == 2


# ===========================================================================
# Test _execute_scripted_event - Lambda Functions
# ===========================================================================


class TestExecuteScriptedEventLambda:
    """Tests for Lambda function related actions."""

    def test_create_functions(self, director: FluxDirector) -> None:
        """Test that create_functions creates Lambda resources."""
        event = ScriptedEvent(
            hour=0,
            action="create_functions",
            count=2,
            runtime="python3.12",
            memory_mb=256,
        )

        director._execute_scripted_event(event)

        resources = get_resources_by_type_str(director.world, "lambda")
        assert len(resources) == 2
        for resource in resources:
            assert isinstance(resource, LambdaResource)
            assert resource.runtime == "python3.12"
            assert resource.memory_mb == 256

    def test_delete_functions(self, director: FluxDirector) -> None:
        """Test that delete_functions terminates Lambda resources."""
        create_event = ScriptedEvent(hour=0, action="create_functions", count=3)
        director._execute_scripted_event(create_event)

        for resource in get_resources_by_type_str(director.world, "lambda"):
            if isinstance(resource, LambdaResource):
                resource.lambda_state = LambdaState.ACTIVE
                resource.state = ResourceState.ACTIVE

        delete_event = ScriptedEvent(
            hour=1,
            action="delete_functions",
            count=2,
            selector="resource_type=lambda",
        )
        director._execute_scripted_event(delete_event)

        terminated = director.world.get_resources_by_state(ResourceState.TERMINATED)
        assert len(terminated) == 2


# ===========================================================================
# Test Hour Boundary Handling
# ===========================================================================


class TestHourBoundaryHandling:
    """Tests for hour boundary notification and handling."""

    def test_hour_boundary_reaches_observer(self, director: FluxDirector, output_dir: Path) -> None:
        """Each hour boundary reaches the observer once, with its hour."""
        observer = MockObserver(output_dir, director.world)
        director.add_observer(observer)

        director._notify_hour_boundary(5, datetime(2024, 1, 1, 5, 0, 0))

        assert len(observer.hour_boundaries) == 1
        assert observer.hour_boundaries[0][0] == 5

    def test_hour_boundary_timestamp_accuracy(
        self, director: FluxDirector, output_dir: Path
    ) -> None:
        """Test that hour boundary timestamp is accurate."""
        observer = MockObserver(output_dir, director.world)
        director.add_observer(observer)

        timestamp = datetime(2024, 6, 15, 14, 30, 45)
        director._notify_hour_boundary(14, timestamp)

        assert observer.hour_boundaries[0][1] == timestamp

    def test_multiple_observers_receive_hour_boundary(
        self, director: FluxDirector, output_dir: Path
    ) -> None:
        """Test all observers receive hour boundary notification."""
        observers = [MockObserver(output_dir, director.world) for _ in range(5)]
        for obs in observers:
            director.add_observer(obs)

        director._notify_hour_boundary(10, datetime(2024, 1, 1, 10, 0, 0))

        for obs in observers:
            assert len(obs.hour_boundaries) == 1
            assert obs.hour_boundaries[0][0] == 10


# ===========================================================================
# Test Selector Failures
# ===========================================================================


class TestSelectorFailures:
    """Tests for selector edge cases and failures."""

    def test_selector_no_resources_found(self, director: FluxDirector) -> None:
        """Test that actions with no matching resources complete without error."""
        # No resources exist
        event = ScriptedEvent(
            hour=0,
            action="terminate_instances",
            count=5,
            selector="instance_type=t3.micro",
        )

        # Should not raise
        director._execute_scripted_event(event)

    def test_selector_fewer_resources_than_count(self, director: FluxDirector) -> None:
        """Test that selector returns available resources when fewer than count."""
        launch_event = ScriptedEvent(
            hour=0, action="launch_instances", count=2, instance_type="t3.micro"
        )
        director._execute_scripted_event(launch_event)

        for resource in director.world.get_all_resources():
            resource.state = ResourceState.RUNNING

        term_event = ScriptedEvent(
            hour=1,
            action="terminate_instances",
            count=10,
            selector="instance_type=t3.micro",
        )
        director._execute_scripted_event(term_event)

        stopping = director.world.get_resources_by_state(ResourceState.STOPPING)
        assert len(stopping) == 2

    def test_tag_selector_exact_match(self, director: FluxDirector) -> None:
        """Test that tag selector requires exact value match."""
        launch1 = ScriptedEvent(
            hour=0,
            action="launch_instances",
            count=1,
            instance_type="t3.micro",
            tags={"Team": "platform"},
        )
        launch2 = ScriptedEvent(
            hour=0,
            action="launch_instances",
            count=1,
            instance_type="t3.micro",
            tags={"Team": "platform-core"},
        )
        director._execute_scripted_event(launch1)
        director._execute_scripted_event(launch2)

        for resource in director.world.get_all_resources():
            resource.state = ResourceState.RUNNING

        term_event = ScriptedEvent(
            hour=1,
            action="terminate_instances",
            count=5,
            selector="tag:Team=platform",
        )
        director._execute_scripted_event(term_event)

        stopping = director.world.get_resources_by_state(ResourceState.STOPPING)
        assert len(stopping) == 1

    def test_state_selector(self, director: FluxDirector) -> None:
        """Test that state selector correctly filters by state."""
        launch_event = ScriptedEvent(
            hour=0, action="launch_instances", count=4, instance_type="t3.micro"
        )
        director._execute_scripted_event(launch_event)

        resources = director.world.get_all_resources()
        resources[0].state = ResourceState.RUNNING
        resources[1].state = ResourceState.RUNNING
        resources[2].state = ResourceState.STOPPED
        resources[3].state = ResourceState.PENDING

        term_event = ScriptedEvent(
            hour=1,
            action="terminate_instances",
            count=10,
            selector="state=running",
        )
        director._execute_scripted_event(term_event)

        stopping = director.world.get_resources_by_state(ResourceState.STOPPING)
        assert len(stopping) == 2


# ===========================================================================
# Test Event Execution Counter
# ===========================================================================


class TestEventExecutionCounter:
    """Tests for event execution tracking."""

    def test_events_executed_increments(self, director: FluxDirector) -> None:
        """Test that total_events_executed increments for each event."""
        assert director.total_events_executed == 0

        event1 = ScriptedEvent(hour=0, action="launch_instances", count=1)
        event2 = ScriptedEvent(hour=0, action="launch_instances", count=1)

        director._execute_scripted_event(event1)
        assert director.total_events_executed == 1

        director._execute_scripted_event(event2)
        assert director.total_events_executed == 2

    def test_failed_selector_still_increments_counter(self, director: FluxDirector) -> None:
        """Test that events with no matching selector still increment counter."""
        event = ScriptedEvent(
            hour=0,
            action="terminate_instances",
            count=5,
            selector="instance_type=nonexistent",
        )

        director._execute_scripted_event(event)
        assert director.total_events_executed == 1


# ===========================================================================
# Test Resource ID Generation
# ===========================================================================


class TestResourceIdGeneration:
    """Tests for deterministic resource ID generation."""

    def test_resource_ids_are_deterministic(
        self, minimal_scenario: ScenarioConfig, output_dir: Path
    ) -> None:
        """Test that same seed produces same resource IDs."""
        director1 = FluxDirector(scenario=minimal_scenario, output_dir=output_dir)
        director2 = FluxDirector(scenario=minimal_scenario, output_dir=output_dir)

        event = ScriptedEvent(hour=0, action="launch_instances", count=3)

        director1._execute_scripted_event(event)
        director2._execute_scripted_event(event)

        ids1 = sorted([r.id for r in director1.world.get_all_resources()])
        ids2 = sorted([r.id for r in director2.world.get_all_resources()])

        assert ids1 == ids2

    def test_resource_ids_are_unique(self, director: FluxDirector) -> None:
        """Test that generated resource IDs are unique."""
        event = ScriptedEvent(hour=0, action="launch_instances", count=100)
        director._execute_scripted_event(event)

        ids = [r.id for r in director.world.get_all_resources()]
        assert len(ids) == len(set(ids))


# ===========================================================================
# Test Observer Add/Remove
# ===========================================================================


class TestObserverManagement:
    """Tests for observer add and remove operations."""

    def test_add_observer(self, director: FluxDirector, output_dir: Path) -> None:
        """Test adding an observer."""
        assert len(director.observers) == 0

        observer = MockObserver(output_dir, director.world)
        director.add_observer(observer)

        assert len(director.observers) == 1
        assert director.observers[0] == observer

    def test_remove_observer(self, director: FluxDirector, output_dir: Path) -> None:
        """Test removing an observer."""
        observer = MockObserver(output_dir, director.world)
        director.add_observer(observer)

        director.remove_observer(observer)

        assert len(director.observers) == 0

    def test_remove_nonexistent_observer(self, director: FluxDirector, output_dir: Path) -> None:
        """Test removing an observer that was never added."""
        observer = MockObserver(output_dir, director.world)

        # Should not raise
        director.remove_observer(observer)
        assert len(director.observers) == 0


# ===========================================================================
# Test DynamoDB Table Actions
# ===========================================================================


class TestExecuteScriptedEventDynamoDB:
    """Tests for DynamoDB table related actions."""

    def test_create_tables(self, director: FluxDirector) -> None:
        """Test that create_tables creates DynamoDB resources."""
        event = ScriptedEvent(
            hour=0,
            action="create_tables",
            count=2,
        )

        director._execute_scripted_event(event)

        resources = get_resources_by_type_str(director.world, "dynamodb")
        assert len(resources) == 2

    def test_delete_tables(self, director: FluxDirector) -> None:
        """Test that delete_tables transitions tables to DELETING."""
        create_event = ScriptedEvent(hour=0, action="create_tables", count=3)
        director._execute_scripted_event(create_event)

        for resource in get_resources_by_type_str(director.world, "dynamodb"):
            resource.state = ResourceState.ACTIVE

        delete_event = ScriptedEvent(
            hour=1,
            action="delete_tables",
            count=2,
            selector="resource_type=dynamodb",
        )
        director._execute_scripted_event(delete_event)

        deleting = director.world.get_resources_by_state(ResourceState.DELETING)
        assert len(deleting) == 2


# ===========================================================================
# Test Simulation Time Tracking
# ===========================================================================


class TestSimulationTimeTracking:
    """Tests for simulation time tracking."""

    def test_initial_time_matches_scenario_start(
        self, minimal_scenario: ScenarioConfig, output_dir: Path
    ) -> None:
        """Test that world time is initialized to scenario start date."""
        director = FluxDirector(scenario=minimal_scenario, output_dir=output_dir)
        assert director.world.current_time == minimal_scenario.simulation.start_date

    def test_current_hour_starts_at_zero(self, director: FluxDirector) -> None:
        """Test that current_hour starts at zero."""
        assert director.current_hour == 0

    def test_total_hours_matches_scenario(
        self, minimal_scenario: ScenarioConfig, output_dir: Path
    ) -> None:
        """Test that total_hours matches scenario duration."""
        director = FluxDirector(scenario=minimal_scenario, output_dir=output_dir)
        assert director.total_hours == minimal_scenario.simulation.duration_hours
