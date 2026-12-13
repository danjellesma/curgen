"""Tests for ELB (Elastic Load Balancer) support in CURGen.

This module tests the ELB resource lifecycle including creation, deletion,
pricing calculations, and observer output formats.
"""

from __future__ import annotations

import json
import tempfile
from datetime import UTC, datetime
from pathlib import Path

import pytest

from curgen.billing_interval import IntervalLedger
from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.models import ELBResource, ELBStateTransition, ResourceState
from curgen.observers import (
    GroundTruthObserver,
)
from curgen.observers.cur2 import CUR2Observer
from curgen.pricing import PricingLoader
from curgen.scenario import ScenarioConfig
from curgen.selector import select_resources
from curgen.world import WorldState


@pytest.fixture
def pricing_loader() -> PricingLoader:
    """Create a pricing loader for testing."""
    return PricingLoader()


@pytest.fixture
def world_state() -> WorldState:
    """Create a fresh world state for testing."""
    return WorldState(seed=42)


@pytest.fixture
def output_dir() -> Path:
    """Create a temporary directory for test output."""
    with tempfile.TemporaryDirectory() as tmpdir:
        yield Path(tmpdir)


@pytest.fixture
def minimal_scenario() -> ScenarioConfig:
    """Create a minimal scenario configuration for testing."""
    return ScenarioConfig(
        scenario_name="ELB Test Scenario",
        company="TestCompany",
        seed=42,
        simulation={
            "start_date": "2024-01-15T00:00:00Z",
            "duration_hours": 24,
            "accounts": [{"id": "123456789012", "name": "TestAccount", "regions": ["us-east-1"]}],
        },
        scripted_events=[],
    )


class TestELBModel:
    """Tests for the ELBResource model."""

    def test_elb_resource_creation(self) -> None:
        """Test that ELBResource can be created with all required fields."""
        now = datetime.now(UTC)
        elb = ELBResource(
            id="elb-test123",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.PROVISIONING,
            created_at=now,
            load_balancer_arn="arn:aws:elasticloadbalancing:us-east-1:123456789012:loadbalancer/app/test/123",
            load_balancer_name="test-lb",
            lb_type="application",
            scheme="internet-facing",
            dns_name="test-lb-123.us-east-1.elb.amazonaws.com",
        )

        assert elb.id == "elb-test123"
        assert elb.resource_type == "elb"
        assert elb.lb_type == "application"
        assert elb.scheme == "internet-facing"
        assert elb.state == ResourceState.PROVISIONING

    def test_elb_state_transitions(self) -> None:
        """Test that ELB state transitions can be recorded."""
        now = datetime.now(UTC)
        elb = ELBResource(
            id="elb-test123",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.PROVISIONING,
            created_at=now,
            load_balancer_arn="arn:aws:elasticloadbalancing:us-east-1:123456789012:loadbalancer/app/test/123",
            load_balancer_name="test-lb",
            lb_type="application",
            scheme="internet-facing",
            dns_name="test-lb-123.us-east-1.elb.amazonaws.com",
            state_transitions=[ELBStateTransition(state=ResourceState.PROVISIONING, timestamp=now)],
        )

        assert len(elb.state_transitions) == 1
        assert elb.state_transitions[0].state == ResourceState.PROVISIONING


class TestELBPricing:
    """Tests for ELB pricing calculations."""

    def test_application_lb_hourly_price(self, pricing_loader: PricingLoader) -> None:
        """Test that ALB hourly price is retrieved correctly."""
        price = pricing_loader.get_elb_hourly_price("application", "us-east-1")
        assert price == 0.0225

    def test_network_lb_hourly_price(self, pricing_loader: PricingLoader) -> None:
        """Test that NLB hourly price is retrieved correctly."""
        price = pricing_loader.get_elb_hourly_price("network", "us-east-1")
        assert price == 0.0225

    def test_gateway_lb_hourly_price(self, pricing_loader: PricingLoader) -> None:
        """Test that Gateway LB hourly price is retrieved correctly."""
        price = pricing_loader.get_elb_hourly_price("gateway", "us-east-1")
        assert price == 0.0125

    def test_unknown_lb_type_returns_default(self, pricing_loader: PricingLoader) -> None:
        """Test that unknown LB type returns default price."""
        price = pricing_loader.get_elb_hourly_price("unknown", "us-east-1")
        assert price == 0.0225  # Default ALB price


class TestELBLifecycle:
    """Tests for ELB lifecycle operations in FluxDirector."""

    def test_create_load_balancer(self, minimal_scenario: ScenarioConfig, output_dir: Path) -> None:
        """Test that create_load_balancer creates an ELB resource."""
        director = FluxDirector(scenario=minimal_scenario, output_dir=output_dir)

        elb_id = director.create_load_balancer(
            lb_type="application",
            scheme="internet-facing",
            account_id="123456789012",
            region="us-east-1",
            tags={"Name": "test-lb"},
        )

        assert elb_id.startswith("elb-")
        resource = director.world.get_resource(elb_id)
        assert resource is not None
        assert isinstance(resource, ELBResource)
        assert resource.lb_type == "application"
        assert resource.scheme == "internet-facing"
        assert resource.state == ResourceState.PROVISIONING
        assert director.total_resources_created == 1

    def test_create_network_load_balancer(
        self, minimal_scenario: ScenarioConfig, output_dir: Path
    ) -> None:
        """Test creating a Network Load Balancer."""
        director = FluxDirector(scenario=minimal_scenario, output_dir=output_dir)

        elb_id = director.create_load_balancer(
            lb_type="network",
            scheme="internal",
            account_id="123456789012",
            region="us-east-1",
        )

        resource = director.world.get_resource(elb_id)
        assert isinstance(resource, ELBResource)
        assert resource.lb_type == "network"
        assert resource.scheme == "internal"

    def test_elb_transitions_to_active(
        self, minimal_scenario: ScenarioConfig, output_dir: Path
    ) -> None:
        """Test that ELB transitions from PROVISIONING to ACTIVE."""
        director = FluxDirector(scenario=minimal_scenario, output_dir=output_dir)

        elb_id = director.create_load_balancer(
            lb_type="application",
            scheme="internet-facing",
            account_id="123456789012",
            region="us-east-1",
        )

        # Run simulation for a short time to allow transition
        director.env.run(until=60)  # 60 seconds should be enough

        resource = director.world.get_resource(elb_id)
        assert isinstance(resource, ELBResource)
        assert resource.state == ResourceState.ACTIVE
        assert len(resource.state_transitions) >= 2

    def test_delete_load_balancer(self, minimal_scenario: ScenarioConfig, output_dir: Path) -> None:
        """Test that delete_load_balancer terminates an ELB resource."""
        director = FluxDirector(scenario=minimal_scenario, output_dir=output_dir)

        elb_id = director.create_load_balancer(
            lb_type="application",
            scheme="internet-facing",
            account_id="123456789012",
            region="us-east-1",
        )

        # Wait for ELB to become active
        director.env.run(until=60)

        resource = director.world.get_resource(elb_id)
        assert resource is not None
        assert resource.state == ResourceState.ACTIVE

        # Delete the load balancer
        result = director.delete_load_balancer(elb_id)
        assert result is True

        resource = director.world.get_resource(elb_id)
        assert resource is not None
        assert resource.state == ResourceState.TERMINATED

    def test_delete_provisioning_lb_fails(
        self, minimal_scenario: ScenarioConfig, output_dir: Path
    ) -> None:
        """Test that deleting a PROVISIONING load balancer fails."""
        director = FluxDirector(scenario=minimal_scenario, output_dir=output_dir)

        elb_id = director.create_load_balancer(
            lb_type="application",
            scheme="internet-facing",
            account_id="123456789012",
            region="us-east-1",
        )

        # Attempt to delete immediately (still in PROVISIONING state)
        result = director.delete_load_balancer(elb_id)
        assert result is False

    def test_update_load_balancer_lcu_hours(
        self, minimal_scenario: ScenarioConfig, output_dir: Path
    ) -> None:
        """Test updating an ELB's LCU-hours volume."""
        director = FluxDirector(scenario=minimal_scenario, output_dir=output_dir)

        elb_id = director.create_load_balancer(
            lb_type="application",
            scheme="internet-facing",
            account_id="123456789012",
            region="us-east-1",
        )
        director.env.run(until=60)  # let it reach ACTIVE

        result = director.update_load_balancer(elb_id, lcu_hours=12.5)
        assert result is True

        resource = director.world.get_resource(elb_id)
        assert isinstance(resource, ELBResource)
        assert resource.lcu_hours == 12.5

    def test_update_load_balancer_non_existent(
        self, minimal_scenario: ScenarioConfig, output_dir: Path
    ) -> None:
        """Test updating a non-existent load balancer returns False."""
        director = FluxDirector(scenario=minimal_scenario, output_dir=output_dir)
        result = director.update_load_balancer("elb-nonexistent", lcu_hours=5.0)
        assert result is False

    def test_update_load_balancer_provisioning_fails(
        self, minimal_scenario: ScenarioConfig, output_dir: Path
    ) -> None:
        """Test that updating a PROVISIONING (not yet ACTIVE) load balancer fails."""
        director = FluxDirector(scenario=minimal_scenario, output_dir=output_dir)

        elb_id = director.create_load_balancer(
            lb_type="application",
            scheme="internet-facing",
            account_id="123456789012",
            region="us-east-1",
        )

        result = director.update_load_balancer(elb_id, lcu_hours=5.0)
        assert result is False


class TestELBSelector:
    """Tests for ELB resource selection."""

    def test_select_by_lb_type(self) -> None:
        """Test selecting ELB resources by lb_type."""
        world = WorldState(seed=42)
        now = datetime.now(UTC)

        # Create application LB
        alb = ELBResource(
            id="elb-alb123",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=now,
            load_balancer_arn="arn:aws:...:app/test/123",
            load_balancer_name="test-alb",
            lb_type="application",
            scheme="internet-facing",
            dns_name="test-alb.elb.amazonaws.com",
        )

        # Create network LB
        nlb = ELBResource(
            id="elb-nlb456",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=now,
            load_balancer_arn="arn:aws:...:net/test/456",
            load_balancer_name="test-nlb",
            lb_type="network",
            scheme="internal",
            dns_name="test-nlb.elb.amazonaws.com",
        )

        world.add_resource(alb)
        world.add_resource(nlb)

        # Select only application load balancers
        selected = select_resources(world, "lb_type=application", 10)
        assert len(selected) == 1
        assert selected[0].id == "elb-alb123"

        # Select only network load balancers
        selected = select_resources(world, "lb_type=network", 10)
        assert len(selected) == 1
        assert selected[0].id == "elb-nlb456"

    def test_select_by_scheme(self) -> None:
        """Test selecting ELB resources by scheme."""
        world = WorldState(seed=42)
        now = datetime.now(UTC)

        # Create internet-facing LB
        public_lb = ELBResource(
            id="elb-public",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=now,
            load_balancer_arn="arn:aws:...:app/test/123",
            load_balancer_name="public-lb",
            lb_type="application",
            scheme="internet-facing",
            dns_name="public.elb.amazonaws.com",
        )

        # Create internal LB
        internal_lb = ELBResource(
            id="elb-internal",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=now,
            load_balancer_arn="arn:aws:...:app/test/456",
            load_balancer_name="internal-lb",
            lb_type="application",
            scheme="internal",
            dns_name="internal.elb.amazonaws.com",
        )

        world.add_resource(public_lb)
        world.add_resource(internal_lb)

        # Select only internet-facing load balancers
        selected = select_resources(world, "scheme=internet-facing", 10)
        assert len(selected) == 1
        assert selected[0].id == "elb-public"

        # Select only internal load balancers
        selected = select_resources(world, "scheme=internal", 10)
        assert len(selected) == 1
        assert selected[0].id == "elb-internal"


class TestELBObservers:
    """Tests for ELB output in observers."""

    def test_cur_elb_line_item(self, minimal_scenario: ScenarioConfig, output_dir: Path) -> None:
        """Test that CUR observer generates ELB line items."""
        director = FluxDirector(scenario=minimal_scenario, output_dir=output_dir)

        cur_observer = CUR2Observer(
            output_dir=output_dir,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
            interval_ledger=director.interval_ledger,
            scenario=minimal_scenario,
        )
        director.add_observer(cur_observer)

        director.create_load_balancer(
            lb_type="application",
            scheme="internet-facing",
            account_id="123456789012",
            region="us-east-1",
        )

        # Run for 2 hours to generate CUR records
        director.run()

        cur_observer.finalize()

        # Check CUR2 output
        table = read_cur2_table(output_dir)
        assert table.num_rows > 0
        assert set(table.column("line_item_product_code").to_pylist()) == {"AWSELB"}
        product_maps = table.column("product").to_pylist()
        assert any(dict(m).get("loadbalancerType") == "application" for m in product_maps)

    def test_cur_elb_decomposes_into_base_and_lcu_line_items(
        self,
        tmp_path: Path,
        world_state: WorldState,
        pricing_loader: PricingLoader,
        minimal_scenario: ScenarioConfig,
    ) -> None:
        """ELB decomposes into 2 line items (base hourly + LCU usage) once
        lcu_hours is nonzero, mirroring NAT Gateway's Hours + BytesProcessed
        split."""
        start = datetime(2024, 1, 15, 0, 0, 0)
        end = datetime(2024, 1, 15, 1, 0, 0)
        elb = ELBResource(
            id="elb-cur1",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=start,
            load_balancer_arn="arn:aws:elasticloadbalancing:us-east-1:123456789012:loadbalancer/app/cur/1",
            load_balancer_name="cur-lb",
            lb_type="application",
            scheme="internet-facing",
            dns_name="cur-lb.us-east-1.elb.amazonaws.com",
            lcu_hours=10.0,
        )
        world_state.add_resource(elb)

        ledger = IntervalLedger()
        ledger.record_change(elb, start)
        ledger.close_all(end)

        CUR2Observer(
            output_dir=tmp_path,
            world_state=world_state,
            pricing_loader=pricing_loader,
            interval_ledger=ledger,
            scenario=minimal_scenario,
        ).finalize()

        table = read_cur2_table(tmp_path)
        assert table.num_rows == 2
        expected_rate = pricing_loader.get_elb_hourly_price(
            lb_type="application", region="us-east-1", lcu_hours=10.0
        )
        assert sum(table.column("line_item_unblended_cost").to_pylist()) == pytest.approx(
            expected_rate
        )
        assert set(table.column("line_item_usage_type").to_pylist()) == {
            "LoadBalancerUsage",
            "LCUUsage",
        }

    def test_ground_truth_elb_cost_tracking(
        self, minimal_scenario: ScenarioConfig, output_dir: Path
    ) -> None:
        """Test that ground truth tracks ELB costs correctly."""
        director = FluxDirector(scenario=minimal_scenario, output_dir=output_dir)

        ground_truth_observer = GroundTruthObserver(
            output_dir=output_dir,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
        )
        director.add_observer(ground_truth_observer)

        director.create_load_balancer(
            lb_type="application",
            scheme="internet-facing",
            account_id="123456789012",
            region="us-east-1",
        )

        # Run simulation
        director.run()

        ground_truth_observer.finalize()

        # Check ground truth output
        ground_truth_dir = output_dir / "ground_truth"
        assert ground_truth_dir.exists()

        jsonl_files = list(ground_truth_dir.glob("*.jsonl"))
        assert len(jsonl_files) > 0

        # Read records
        records = []
        for jsonl_file in jsonl_files:
            for line in jsonl_file.read_text().strip().split("\n"):
                if line:
                    records.append(json.loads(line))

        # Check for ELB state change records
        elb_records = [r for r in records if r.get("resource_type") == "elb"]
        assert len(elb_records) > 0

        # Check for hourly checkpoints with costs
        checkpoints = [r for r in records if r.get("event_type") == "hourly_checkpoint"]
        assert len(checkpoints) > 0

        # Verify costs are included after ELB becomes active
        later_checkpoints = [c for c in checkpoints if c.get("total_expected_cost", 0) > 0]
        assert len(later_checkpoints) > 0


class TestELBPriceLineItems:
    """ELB bills a fixed hourly charge plus a usage-based LCU-hours charge
    (ALB/NLB/GLB each bill a differently-named capacity unit), so price_elb
    returns two LineItems: base LoadBalancerUsage + LCU usage."""

    def test_price_elb_returns_two_line_items(self, pricing_loader: PricingLoader) -> None:
        from curgen.pricing import LineItem, sum_line_items

        items = pricing_loader.price_elb(lb_type="application", region="us-east-1", lcu_hours=5.0)

        assert len(items) == 2
        for item in items:
            assert isinstance(item, LineItem)
            assert item.cost == item.quantity * item.rate

        wrapper_price = pricing_loader.get_elb_hourly_price(
            lb_type="application", region="us-east-1", lcu_hours=5.0
        )
        assert abs(sum_line_items(items) - wrapper_price) < 1e-9

    def test_price_elb_zero_lcu_hours_bills_only_base(self, pricing_loader: PricingLoader) -> None:
        items = pricing_loader.price_elb(lb_type="application", region="us-east-1")

        assert len(items) == 2
        lcu_item = next(i for i in items if i.usage_type == "LCUUsage")
        assert lcu_item.quantity == 0

        price = pricing_loader.get_elb_hourly_price(lb_type="application", region="us-east-1")
        assert price == 0.0225


class TestELBScenarioExecution:
    """Tests for ELB scripted-event execution (create -> update)."""

    def test_update_load_balancers_scripted_event(self, tmp_path: Path) -> None:
        """Test executing an update_load_balancers scripted event via the scenario path."""
        scenario_data = {
            "seed": 42,
            "company": "test-company",
            "simulation": {
                "start_date": "2024-01-15T00:00:00Z",
                "duration_hours": 48,
                "accounts": [
                    {
                        "id": "123456789012",
                        "name": "test-account",
                        "regions": ["us-east-1"],
                    }
                ],
            },
            # This test checks the value the update event writes; the demand
            # curve would scale it away from the declared quantity.
            "demand": {"enabled": False},
            "scripted_events": [
                {
                    "hour": 0,
                    "action": "create_load_balancers",
                    "count": 1,
                    "lb_type": "application",
                },
                {
                    "hour": 24,
                    "action": "update_load_balancers",
                    "count": 1,
                    "selector": "resource_type=elb",
                    "lcu_hours": 8.0,
                },
            ],
        }
        scenario = ScenarioConfig.model_validate(scenario_data)
        director = FluxDirector(scenario=scenario, output_dir=tmp_path)

        director.run()

        elbs = [r for r in director.world.resources.values() if isinstance(r, ELBResource)]
        assert len(elbs) == 1
        assert elbs[0].lcu_hours == 8.0
