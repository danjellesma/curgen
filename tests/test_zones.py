"""Cross-cutting tests for Availability Zone placement.

A zonal resource's zone is a pure function of its ID (or of the scenario's pinned
zone), spread across the region's real Availability Zones, and identical in every
renderer because CUR 2.0, FOCUS, ground truth and the commitment allocator all
call :func:`curgen.zones.resolve_availability_zone`. That shared answer is what
lets a zonal Reserved Instance match the same usage everywhere: the zone the RI
is bought in, the zone the usage bills in, and the zone the allocator compares
against are one value.

These tests pin the pure functions, then check the spread survives both
renderers, then exercise a zonal RI end to end through the director.
"""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from curgen.billing_interval import IntervalLedger
from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.focus_files import read_focus_table
from curgen.models import EC2Resource, ResourceState
from curgen.observers.cur2 import CUR2Observer
from curgen.observers.focus import FocusObserver
from curgen.pricing import PricingLoader
from curgen.scenario import AccountConfig, ScenarioConfig, SimulationConfig
from curgen.world import WorldState
from curgen.zones import (
    default_availability_zone,
    region_availability_zones,
    resolve_availability_zone,
    validate_availability_zone,
)

T0 = datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC)
ACCOUNT_ID = "111122223333"
ACCOUNT_NAME = "Test Account"
REGION = "us-east-1"
INSTANCE_TYPE = "m5.large"
START = "2024-01-01T00:00:00"


def make_ec2(resource_id: str, *, region: str = REGION) -> EC2Resource:
    """Build one running EC2 resource for the world in these tests."""
    return EC2Resource(
        id=resource_id,
        account_id=ACCOUNT_ID,
        region=region,
        state=ResourceState.RUNNING,
        created_at=T0,
        instance_type=INSTANCE_TYPE,
        launch_time=T0,
    )


def make_scenario(*, seed: int = 42, duration_hours: int = 8) -> ScenarioConfig:
    """Build a minimal in-process scenario for observer construction."""
    return ScenarioConfig(
        company="TestCo",
        seed=seed,
        simulation=SimulationConfig(
            start_date=T0,
            duration_hours=duration_hours,
            accounts=[AccountConfig(id=ACCOUNT_ID, name=ACCOUNT_NAME, regions=[REGION])],
        ),
    )


def make_world(resource_ids: list[str]) -> tuple[WorldState, IntervalLedger]:
    """Add one running EC2 instance per ID and bill it for one hour."""
    world = WorldState(seed=1)
    ledger = IntervalLedger()
    for resource_id in resource_ids:
        resource = make_ec2(resource_id)
        world.add_resource(resource)
        ledger.record_change(resource, T0)
    ledger.close_all(T0 + timedelta(hours=1))
    return world, ledger


def pylist(table: Any, name: str) -> list[Any]:
    """Return a column's contents as Python objects."""
    return table.column(name).to_pylist()


class TestZonePureFunctions:
    """``curgen.zones`` is a deterministic, region-aware, pure oracle."""

    def test_known_region_lists_its_real_zones(self) -> None:
        """us-east-1 has six zones, in letter order."""
        assert region_availability_zones("us-east-1") == (
            "us-east-1a",
            "us-east-1b",
            "us-east-1c",
            "us-east-1d",
            "us-east-1e",
            "us-east-1f",
        )
        assert len(region_availability_zones("us-east-1")) == 6

    def test_unknown_region_falls_back_to_three_zone_letters(self) -> None:
        """A region absent from the table still gets a, b, c."""
        assert region_availability_zones("eu-north-1") == (
            "eu-north-1a",
            "eu-north-1b",
            "eu-north-1c",
        )

    def test_default_zone_is_deterministic_and_spread(self) -> None:
        """A resource ID always picks one real zone, and IDs spread across them."""
        zones = region_availability_zones(REGION)
        assert default_availability_zone("i-stable", REGION) == default_availability_zone(
            "i-stable", REGION
        )
        derived = {default_availability_zone(f"i-spread-{i}", REGION) for i in range(200)}
        assert derived <= set(zones)
        assert len(derived) > 1

    def test_resolve_prefers_a_pin_over_derivation(self) -> None:
        """A pinned zone wins even when the ID would derive another zone."""
        derived = default_availability_zone("i-pinned", "us-west-1")
        pinned = next(zone for zone in region_availability_zones("us-west-1") if zone != derived)
        assert resolve_availability_zone("i-pinned", "us-west-1", None) == derived
        assert resolve_availability_zone("i-pinned", "us-west-1", pinned) == pinned
        # The resolver does not validate; a pin outside the region's letters
        # still wins. validate_availability_zone is the gate that rejects it.
        assert resolve_availability_zone("i-pinned", "us-west-1", "eu-west-1c") == "eu-west-1c"

    def test_resolve_without_a_region_has_no_zone(self) -> None:
        """An empty region means no zone, pinned or not."""
        assert resolve_availability_zone("i-regionless", "", None) is None
        assert resolve_availability_zone("i-regionless", "", "us-east-1c") == "us-east-1c"

    def test_resolve_returns_a_member_of_the_region_zones(self) -> None:
        """A non-empty region always resolves into that region's own zones."""
        zone = resolve_availability_zone("i-member", "eu-west-2", None)
        assert zone in region_availability_zones("eu-west-2")

    def test_validate_accepts_a_real_zone_unchanged(self) -> None:
        """A valid pair passes through untouched."""
        assert validate_availability_zone("us-east-1a", "us-east-1") == "us-east-1a"

    def test_validate_rejects_a_foreign_zone(self) -> None:
        """A zone from another region names both the zone and the region."""
        with pytest.raises(ValueError) as excinfo:
            validate_availability_zone("us-east-1a", "us-west-2")
        message = str(excinfo.value)
        assert "us-east-1a" in message
        assert "us-west-2" in message

    def test_validate_rejects_a_letter_the_region_lacks(self) -> None:
        """us-west-1 has a and c, so its 'b' is not a zone."""
        with pytest.raises(ValueError) as excinfo:
            validate_availability_zone("us-west-1b", "us-west-1")
        message = str(excinfo.value)
        assert "us-west-1b" in message
        assert "us-west-1" in message


class TestSpreadAcrossRenderers:
    """CUR 2.0 and FOCUS bill the same resource in the same resolved zone."""

    def test_every_renderer_agrees_on_each_resources_zone(self, tmp_path: Path) -> None:
        """Twenty instances spread across zones, consistently in both renderers."""
        resource_ids = [f"i-zone{i:03d}" for i in range(20)]
        world, ledger = make_world(resource_ids)
        scenario = make_scenario()

        cur_dir = tmp_path / "cur"
        focus_dir = tmp_path / "focus"
        CUR2Observer(cur_dir, world, PricingLoader(), ledger, scenario).finalize()
        FocusObserver(focus_dir, world, PricingLoader(), ledger, scenario).finalize()

        cur = read_cur2_table(
            cur_dir, columns=["line_item_resource_id", "line_item_availability_zone"]
        )
        zones_by_resource: dict[str, set[str | None]] = {}
        for resource_id, zone in zip(
            pylist(cur, "line_item_resource_id"),
            pylist(cur, "line_item_availability_zone"),
            strict=True,
        ):
            zones_by_resource.setdefault(resource_id, set()).add(zone)

        assert set(zones_by_resource) == set(resource_ids)
        for resource_id, zones in zones_by_resource.items():
            assert len(zones) == 1, resource_id
            assert zones == {resolve_availability_zone(resource_id, REGION, None)}

        all_zones = {zone for zones in zones_by_resource.values() for zone in zones}
        assert all_zones <= set(region_availability_zones(REGION))
        assert len(all_zones) > 1

        focus = read_focus_table(focus_dir, columns=["ResourceId", "AvailabilityZone"])
        focus_zones: dict[str, set[str | None]] = {}
        for resource_id, zone in zip(
            pylist(focus, "ResourceId"),
            pylist(focus, "AvailabilityZone"),
            strict=True,
        ):
            focus_zones.setdefault(resource_id, set()).add(zone)

        assert set(focus_zones) == set(resource_ids)
        for resource_id, zones in zones_by_resource.items():
            assert focus_zones[resource_id] == zones


def _scenario(commitments: list[dict[str, Any]]) -> ScenarioConfig:
    """Build the zonal-RI scenario: twenty identical launches in one region."""
    return ScenarioConfig.model_validate(
        {
            "scenario_name": "zones-zonal-ri",
            "company": "Test Corp",
            "seed": 7,
            "simulation": {
                "start_date": START,
                "duration_hours": 2,
                "accounts": [{"id": ACCOUNT_ID, "name": ACCOUNT_NAME, "regions": [REGION]}],
            },
            "commitments": commitments,
            "scripted_events": [
                {
                    "hour": 0,
                    "action": "launch_instances",
                    "count": 20,
                    "instance_type": INSTANCE_TYPE,
                }
            ],
        }
    )


def _run(tmp_path: Path, scenario: ScenarioConfig, name: str) -> Path:
    """Run a director with a CUR 2.0 observer and return the output directory."""
    out = tmp_path / name
    director = FluxDirector(scenario=scenario, output_dir=out)
    director.add_observer(
        CUR2Observer(
            out,
            director.world,
            director.pricing_loader,
            director.interval_ledger,
            scenario,
            commitment_ledger=director.commitment_ledger,
        )
    )
    director.run()
    return out


def _zone_of(out: Path) -> dict[str, str]:
    """Map every resource in a run to its single billed Availability Zone."""
    table = read_cur2_table(out, columns=["line_item_resource_id", "line_item_availability_zone"])
    zones: dict[str, set[str | None]] = {}
    for resource_id, zone in zip(
        pylist(table, "line_item_resource_id"),
        pylist(table, "line_item_availability_zone"),
        strict=True,
    ):
        if resource_id:
            zones.setdefault(resource_id, set()).add(zone)
    for resource_id, seen in zones.items():
        assert len(seen) == 1, (resource_id, seen)
    return {resource_id: next(iter(seen)) for resource_id, seen in zones.items()}


class TestZonalReservedInstance:
    """A zonal RI covers only the usage that bills in its own zone."""

    def test_zonal_ri_covers_only_usage_in_its_zone(self, tmp_path: Path) -> None:
        """Two identical runs; the second buys a zonal RI in the busiest zone."""
        on_demand = _run(tmp_path, _scenario([]), "on-demand")
        on_demand_zones = _zone_of(on_demand)
        assert len(set(on_demand_zones.values())) > 1
        target_zone = Counter(on_demand_zones.values()).most_common(1)[0][0]
        assert target_zone in region_availability_zones(REGION)

        commitments = [
            {
                "type": "reserved_instance",
                "region": REGION,
                "instance_type": INSTANCE_TYPE,
                "count": 20,
                "payment_option": "No Upfront",
                "term": "1yr",
                "discount_rate": "0.25",
                "scope": "Availability Zone",
                "availability_zone": target_zone,
                "name": "ri-zonal",
            }
        ]
        covered_run = _run(tmp_path, _scenario(commitments), "zonal-ri")
        covered_zones = _zone_of(covered_run)

        table = read_cur2_table(
            covered_run,
            columns=[
                "line_item_resource_id",
                "line_item_availability_zone",
                "line_item_line_item_type",
                "reservation_availability_zone",
            ],
        )
        rows = table.to_pylist()

        # This is the #24 regression: before zone placement became
        # resource-derived, every zonal resource billed in ``<region>a``, so a
        # zonal RI in the "right" zone either covered the wrong instance or the
        # same instance in every zone. Here the RI must cover exactly the
        # resources that bill in ``target_zone``, and nothing else.
        covered = {
            row["line_item_resource_id"]
            for row in rows
            if row["line_item_line_item_type"] == "DiscountedUsage"
        }
        assert covered
        in_target_zone = {
            resource_id for resource_id, zone in covered_zones.items() if zone == target_zone
        }
        assert covered == in_target_zone

        for row in rows:
            if row["line_item_line_item_type"] != "DiscountedUsage":
                continue
            assert row["line_item_availability_zone"] == target_zone
            assert row["reservation_availability_zone"] == target_zone

        other_zone_usage = {
            row["line_item_resource_id"]
            for row in rows
            if row["line_item_line_item_type"] == "Usage" and row["line_item_resource_id"]
        }
        assert other_zone_usage == set(covered_zones) - in_target_zone
