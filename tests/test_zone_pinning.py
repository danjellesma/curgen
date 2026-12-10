"""Tests for scenario-pinned Availability Zones.

Zonal resources used to all bill in ``<region>a``. They now take a zone from their resource
ID (spread across the region's zones, fixed by the seed) unless the scenario pins one.
These tests cover the pin itself -- the ``WorldState`` context manager, the scenario fields
that feed it, and a director run that applies it -- not the rendering side.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from curgen.director import FluxDirector
from curgen.models import Resource, ResourceState
from curgen.scenario import BaselineResource, ScenarioConfig, ScriptedEvent
from curgen.world import WorldState
from curgen.zones import (
    default_availability_zone,
    region_availability_zones,
    resolve_availability_zone,
)

# ===========================================================================
# Helper Functions
# ===========================================================================


def _make_resource(resource_id: str, zone: str | None = None) -> Resource:
    """Build a bare resource that only carries placement-relevant fields."""
    return Resource(
        id=resource_id,
        resource_type="ec2",
        account_id="123456789012",
        region="us-east-1",
        state=ResourceState.RUNNING,
        created_at=datetime(2024, 1, 1),
        availability_zone=zone,
    )


def _make_scenario(
    baseline_resources: list[dict] | None = None,
    scripted_events: list[dict] | None = None,
    duration_hours: int = 4,
) -> ScenarioConfig:
    """Build a us-east-1 scenario with optional baseline entries and events."""
    scenario: dict = {
        "scenario_name": "zone_pinning_test",
        "company": "Test Corp",
        "seed": 42,
        "simulation": {
            "start_date": "2024-01-01T00:00:00",
            "duration_hours": duration_hours,
            "accounts": [{"id": "123456789012", "name": "test", "regions": ["us-east-1"]}],
        },
        "scripted_events": scripted_events or [],
    }
    if baseline_resources:
        scenario["baseline"] = {"resources": baseline_resources}
    return ScenarioConfig(**scenario)


def _run(scenario: ScenarioConfig, output_dir: Path) -> FluxDirector:
    """Run a scenario with no observers and return the director."""
    output_dir.mkdir(parents=True, exist_ok=True)
    director = FluxDirector(scenario=scenario, output_dir=output_dir, scenario_path="test")
    director.run()
    return director


def _ec2_instances(director: FluxDirector) -> list[Resource]:
    """Return the EC2 instance resources in a director's world state."""
    return [r for r in director.world.resources.values() if r.resource_type == "ec2"]


# ===========================================================================
# WorldState.pinned_availability_zone
# ===========================================================================


class TestWorldPin:
    """Tests for the WorldState zone-pinning context manager."""

    def test_pins_resources_added_inside_the_block(self) -> None:
        """A resource added inside the block inherits the pinned zone."""
        world = WorldState(seed=1)
        with world.pinned_availability_zone("us-east-1c"):
            world.add_resource(_make_resource("i-pinned"))
        assert world.resources["i-pinned"].availability_zone == "us-east-1c"

    def test_restores_the_previous_pin_on_exit(self) -> None:
        """Leaving the block restores the previous (absent) pin."""
        world = WorldState(seed=1)
        with world.pinned_availability_zone("us-east-1c"):
            world.add_resource(_make_resource("i-pinned"))
        world.add_resource(_make_resource("i-unpinned"))
        assert world.resources["i-unpinned"].availability_zone is None
        assert world._pinned_availability_zone is None

    def test_nests_with_the_innermost_pin_winning(self) -> None:
        """A nested block pins its own zone and restores the outer one after."""
        world = WorldState(seed=1)
        with world.pinned_availability_zone("us-east-1b"):
            world.add_resource(_make_resource("i-outer"))
            with world.pinned_availability_zone("us-east-1d"):
                world.add_resource(_make_resource("i-inner"))
            world.add_resource(_make_resource("i-outer-again"))
        assert world.resources["i-outer"].availability_zone == "us-east-1b"
        assert world.resources["i-inner"].availability_zone == "us-east-1d"
        assert world.resources["i-outer-again"].availability_zone == "us-east-1b"

    def test_does_not_overwrite_an_explicit_zone(self) -> None:
        """A resource that already carries a zone keeps it."""
        world = WorldState(seed=1)
        with world.pinned_availability_zone("us-east-1c"):
            world.add_resource(_make_resource("i-explicit", zone="us-east-1a"))
        assert world.resources["i-explicit"].availability_zone == "us-east-1a"

    def test_none_pin_leaves_placement_to_the_resource(self) -> None:
        """Pinning None is a no-op, which is how the director skips an unpinned group."""
        world = WorldState(seed=1)
        with world.pinned_availability_zone(None):
            world.add_resource(_make_resource("i-none"))
        assert world.resources["i-none"].availability_zone is None

    def test_restores_the_pin_when_the_body_raises(self) -> None:
        """An exception inside the block must not leak the pin."""
        world = WorldState(seed=1)
        with pytest.raises(RuntimeError), world.pinned_availability_zone("us-east-1c"):
            raise RuntimeError("boom")
        assert world._pinned_availability_zone is None


# ===========================================================================
# Scenario fields
# ===========================================================================


class TestScenarioFields:
    """Tests that scenarios can carry a pinned zone."""

    def test_baseline_resource_accepts_a_zone(self) -> None:
        """A baseline resource group parses ``availability_zone``."""
        config = BaselineResource(service="ec2", count=2, availability_zone="us-east-1c")
        assert config.availability_zone == "us-east-1c"

    def test_baseline_resource_defaults_to_no_zone(self) -> None:
        """Omitting the key leaves placement to the resource ID."""
        assert BaselineResource(service="ec2").availability_zone is None

    def test_scripted_event_accepts_a_zone(self) -> None:
        """A scripted launch parses ``availability_zone``."""
        event = ScriptedEvent(hour=0, action="launch_instances", availability_zone="us-east-1c")
        assert event.availability_zone == "us-east-1c"

    def test_scripted_event_zone_is_not_an_unknown_field(self) -> None:
        """The declared field must not land in ``model_extra`` (which warns)."""
        event = ScriptedEvent(hour=0, action="launch_instances", availability_zone="us-east-1c")
        assert "availability_zone" not in (event.model_extra or {})


# ===========================================================================
# Director integration
# ===========================================================================


class TestDirectorZonePinning:
    """Tests that the director applies a pinned zone to created resources."""

    def test_baseline_group_is_pinned(self, tmp_path: Path) -> None:
        """Every resource of a pinned baseline group lands in the pinned zone."""
        scenario = _make_scenario(
            baseline_resources=[
                {
                    "service": "ec2",
                    "count": 3,
                    "instance_type": "t3.micro",
                    "availability_zone": "us-east-1c",
                }
            ]
        )
        director = _run(scenario, tmp_path)
        instances = _ec2_instances(director)
        assert len(instances) == 3
        assert {r.availability_zone for r in instances} == {"us-east-1c"}

    def test_baseline_group_without_a_zone_is_derived_from_the_id(self, tmp_path: Path) -> None:
        """An unpinned group gets the seed-derived zone of each resource ID."""
        scenario = _make_scenario(
            baseline_resources=[{"service": "ec2", "count": 5, "instance_type": "t3.micro"}]
        )
        director = _run(scenario, tmp_path)
        instances = _ec2_instances(director)
        assert len(instances) == 5
        for resource in instances:
            assert resource.availability_zone is None
            zone = resolve_availability_zone(
                resource.id, resource.region, resource.availability_zone
            )
            assert zone == default_availability_zone(resource.id, resource.region)
            assert zone in region_availability_zones(resource.region)

    def test_scripted_launch_is_pinned(self, tmp_path: Path) -> None:
        """A scripted launch event pins the instances it creates."""
        scenario = _make_scenario(
            scripted_events=[
                {
                    "hour": 0,
                    "action": "launch_instances",
                    "count": 2,
                    "instance_type": "c5.large",
                    "availability_zone": "us-east-1a",
                }
            ]
        )
        director = _run(scenario, tmp_path)
        instances = _ec2_instances(director)
        assert len(instances) == 2
        assert {r.availability_zone for r in instances} == {"us-east-1a"}

    def test_pin_does_not_change_resource_ids(self, tmp_path: Path) -> None:
        """Pinning moves placement only: the seeded IDs stay identical."""
        groups = [{"service": "ec2", "count": 4, "instance_type": "t3.micro"}]
        unpinned = _run(_make_scenario(baseline_resources=groups), tmp_path / "unpinned")
        pinned = _run(
            _make_scenario(baseline_resources=[{**groups[0], "availability_zone": "us-east-1c"}]),
            tmp_path / "pinned",
        )
        assert set(unpinned.world.resources) == set(pinned.world.resources)

    def test_invalid_baseline_zone_raises(self, tmp_path: Path) -> None:
        """A zone from another region is a scenario error naming the group."""
        scenario = _make_scenario(
            baseline_resources=[
                {
                    "service": "ec2",
                    "count": 1,
                    "instance_type": "t3.micro",
                    "availability_zone": "us-west-2a",
                }
            ]
        )
        with pytest.raises(ValueError, match="baseline resource group"):
            _run(scenario, tmp_path)

    def test_invalid_scripted_zone_raises(self, tmp_path: Path) -> None:
        """A scripted event with a zone from another region is a run error."""
        scenario = _make_scenario(
            scripted_events=[
                {
                    "hour": 0,
                    "action": "launch_instances",
                    "count": 1,
                    "instance_type": "t3.micro",
                    "availability_zone": "us-west-2a",
                }
            ]
        )
        with pytest.raises(ValueError, match="scripted event at hour 0"):
            _run(scenario, tmp_path)
