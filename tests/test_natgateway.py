"""Tests for NAT Gateway support in CURGen.

This module contains comprehensive tests for NAT Gateway models, director operations,
pricing calculations, and CUR row generation.
"""

from datetime import datetime
from pathlib import Path

import pytest

from curgen.billing_interval import IntervalLedger
from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.models import (
    NATGatewayResource,
    NATGatewayState,
    NATGatewayStateTransition,
    ResourceState,
)
from curgen.observers.cur2 import CUR2Observer
from curgen.observers.ground_truth import GroundTruthObserver
from curgen.pricing import PricingLoader
from curgen.scenario import ScenarioConfig, ScriptedEvent
from curgen.selector import select_resources
from curgen.world import WorldState

# ========== Fixtures ==========


@pytest.fixture
def pricing_loader() -> PricingLoader:
    """Create a pricing loader with default data."""
    return PricingLoader()


@pytest.fixture
def world_state() -> WorldState:
    """Create a fresh world state for testing."""
    return WorldState(seed=42)


@pytest.fixture
def sample_scenario() -> ScenarioConfig:
    """Create a sample scenario configuration."""
    scenario_data = {
        "seed": 42,
        "company": "test-company",
        "simulation": {
            "start_date": "2024-01-15T00:00:00Z",
            "duration_hours": 24,
            "accounts": [
                {
                    "id": "123456789012",
                    "name": "test-account",
                    "regions": ["us-east-1"],
                }
            ],
        },
        "scripted_events": [],
    }
    return ScenarioConfig.model_validate(scenario_data)


@pytest.fixture
def director(sample_scenario: ScenarioConfig, tmp_path: Path) -> FluxDirector:
    """Create a FluxDirector instance."""
    return FluxDirector(
        scenario=sample_scenario,
        output_dir=tmp_path,
    )


@pytest.fixture
def sample_public_nat_gateway() -> NATGatewayResource:
    """Create a sample public NAT Gateway resource."""
    return NATGatewayResource(
        id="arn:aws:ec2:us-east-1:123456789012:natgateway/nat-0123456789abcdef0",
        resource_type="natgateway",
        account_id="123456789012",
        region="us-east-1",
        state=ResourceState.ACTIVE,
        created_at=datetime(2024, 1, 15, 10, 0, 0),
        nat_gateway_id="nat-0123456789abcdef0",
        nat_gateway_arn="arn:aws:ec2:us-east-1:123456789012:natgateway/nat-0123456789abcdef0",
        vpc_id="vpc-0123456789abcdef0",
        subnet_id="subnet-0123456789abcdef0",
        connectivity_type="public",
        elastic_ip_allocation_id="eipalloc-0123456789abcdef0",
        nat_state=NATGatewayState.AVAILABLE,
        tags={"Environment": "production", "Team": "networking"},
    )


@pytest.fixture
def sample_private_nat_gateway() -> NATGatewayResource:
    """Create a sample private NAT Gateway resource."""
    return NATGatewayResource(
        id="arn:aws:ec2:us-east-1:123456789012:natgateway/nat-private123456789",
        resource_type="natgateway",
        account_id="123456789012",
        region="us-east-1",
        state=ResourceState.ACTIVE,
        created_at=datetime(2024, 1, 15, 10, 0, 0),
        nat_gateway_id="nat-private123456789",
        nat_gateway_arn="arn:aws:ec2:us-east-1:123456789012:natgateway/nat-private123456789",
        vpc_id="vpc-private123456789",
        subnet_id="subnet-private12345678",
        connectivity_type="private",
        nat_state=NATGatewayState.AVAILABLE,
    )


# ========== NAT Gateway State Tests ==========


class TestNATGatewayState:
    """Tests for NATGatewayState enum."""

    def test_pending_state(self) -> None:
        """Test PENDING state value."""
        assert NATGatewayState.PENDING.value == "pending"

    def test_available_state(self) -> None:
        """Test AVAILABLE state value."""
        assert NATGatewayState.AVAILABLE.value == "available"

    def test_deleting_state(self) -> None:
        """Test DELETING state value."""
        assert NATGatewayState.DELETING.value == "deleting"

    def test_deleted_state(self) -> None:
        """Test DELETED state value."""
        assert NATGatewayState.DELETED.value == "deleted"

    def test_failed_state(self) -> None:
        """Test FAILED state value."""
        assert NATGatewayState.FAILED.value == "failed"

    def test_all_states_present(self) -> None:
        """Test all expected states are present."""
        expected_states = {"pending", "available", "deleting", "deleted", "failed"}
        actual_states = {state.value for state in NATGatewayState}
        assert actual_states == expected_states


# ========== NAT Gateway State Transition Tests ==========


class TestNATGatewayStateTransition:
    """Tests for NATGatewayStateTransition model."""

    def test_create_state_transition(self) -> None:
        """Test creating a state transition."""
        timestamp = datetime(2024, 1, 15, 10, 0, 0)
        transition = NATGatewayStateTransition(
            state=NATGatewayState.PENDING,
            timestamp=timestamp,
        )
        assert transition.state == NATGatewayState.PENDING
        assert transition.timestamp == timestamp

    def test_transition_to_available(self) -> None:
        """Test transition to AVAILABLE state."""
        timestamp = datetime(2024, 1, 15, 10, 2, 0)
        transition = NATGatewayStateTransition(
            state=NATGatewayState.AVAILABLE,
            timestamp=timestamp,
        )
        assert transition.state == NATGatewayState.AVAILABLE

    def test_transition_to_deleting(self) -> None:
        """Test transition to DELETING state."""
        timestamp = datetime(2024, 1, 15, 12, 0, 0)
        transition = NATGatewayStateTransition(
            state=NATGatewayState.DELETING,
            timestamp=timestamp,
        )
        assert transition.state == NATGatewayState.DELETING

    def test_transition_to_deleted(self) -> None:
        """Test transition to DELETED state."""
        timestamp = datetime(2024, 1, 15, 12, 1, 0)
        transition = NATGatewayStateTransition(
            state=NATGatewayState.DELETED,
            timestamp=timestamp,
        )
        assert transition.state == NATGatewayState.DELETED


# ========== NAT Gateway Resource Model Tests ==========


class TestNATGatewayResource:
    """Tests for NATGatewayResource model."""

    def test_create_public_nat_gateway(self) -> None:
        """Test creating a public NAT Gateway."""
        nat_gateway = NATGatewayResource(
            id="arn:aws:ec2:us-east-1:123456789012:natgateway/nat-0123456789abcdef0",
            resource_type="natgateway",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.PENDING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            nat_gateway_id="nat-0123456789abcdef0",
            nat_gateway_arn="arn:aws:ec2:us-east-1:123456789012:natgateway/nat-0123456789abcdef0",
            vpc_id="vpc-0123456789abcdef0",
            subnet_id="subnet-0123456789abcdef0",
            connectivity_type="public",
            elastic_ip_allocation_id="eipalloc-0123456789abcdef0",
        )
        assert nat_gateway.nat_gateway_id == "nat-0123456789abcdef0"
        assert nat_gateway.vpc_id == "vpc-0123456789abcdef0"
        assert nat_gateway.subnet_id == "subnet-0123456789abcdef0"
        assert nat_gateway.connectivity_type == "public"
        assert nat_gateway.elastic_ip_allocation_id == "eipalloc-0123456789abcdef0"
        assert nat_gateway.nat_state == NATGatewayState.PENDING

    def test_create_private_nat_gateway(self) -> None:
        """Test creating a private NAT Gateway."""
        nat_gateway = NATGatewayResource(
            id="arn:aws:ec2:us-east-1:123456789012:natgateway/nat-abcdef0123456789a",
            resource_type="natgateway",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.PENDING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            nat_gateway_id="nat-abcdef0123456789a",
            nat_gateway_arn="arn:aws:ec2:us-east-1:123456789012:natgateway/nat-abcdef0123456789a",
            vpc_id="vpc-abcdef0123456789a",
            subnet_id="subnet-abcdef0123456789a",
            connectivity_type="private",
        )
        assert nat_gateway.connectivity_type == "private"
        assert nat_gateway.elastic_ip_allocation_id is None

    def test_nat_gateway_with_data_processed(self) -> None:
        """Test NAT Gateway with data processed."""
        nat_gateway = NATGatewayResource(
            id="arn:aws:ec2:us-east-1:123456789012:natgateway/nat-data12345678901",
            resource_type="natgateway",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            nat_gateway_id="nat-data12345678901",
            nat_gateway_arn="arn:aws:ec2:us-east-1:123456789012:natgateway/nat-data12345678901",
            vpc_id="vpc-data12345678901",
            subnet_id="subnet-data12345678901",
            data_processed_gb=100.5,
            nat_state=NATGatewayState.AVAILABLE,
        )
        assert nat_gateway.data_processed_gb == 100.5

    def test_nat_gateway_with_tags(self) -> None:
        """Test creating a NAT Gateway with tags."""
        nat_gateway = NATGatewayResource(
            id="arn:aws:ec2:us-east-1:123456789012:natgateway/nat-tagged1234567890",
            resource_type="natgateway",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.PENDING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            nat_gateway_id="nat-tagged1234567890",
            nat_gateway_arn="arn:aws:ec2:us-east-1:123456789012:natgateway/nat-tagged1234567890",
            vpc_id="vpc-tagged1234567890",
            subnet_id="subnet-tagged123456789",
            tags={"Environment": "production", "Team": "networking"},
        )
        assert nat_gateway.tags["Environment"] == "production"
        assert nat_gateway.tags["Team"] == "networking"

    def test_state_transitions_list(self) -> None:
        """Test adding state transitions to a NAT Gateway."""
        nat_gateway = NATGatewayResource(
            id="arn:aws:ec2:us-east-1:123456789012:natgateway/nat-trans12345678901",
            resource_type="natgateway",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.PENDING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            nat_gateway_id="nat-trans12345678901",
            nat_gateway_arn="arn:aws:ec2:us-east-1:123456789012:natgateway/nat-trans12345678901",
            vpc_id="vpc-trans12345678901",
            subnet_id="subnet-trans12345678",
        )

        # Add initial transition
        nat_gateway.state_transitions.append(
            NATGatewayStateTransition(
                state=NATGatewayState.PENDING,
                timestamp=datetime(2024, 1, 15, 10, 0, 0),
            )
        )

        # Add available transition
        nat_gateway.state_transitions.append(
            NATGatewayStateTransition(
                state=NATGatewayState.AVAILABLE,
                timestamp=datetime(2024, 1, 15, 10, 1, 30),
            )
        )

        assert len(nat_gateway.state_transitions) == 2
        assert nat_gateway.state_transitions[0].state == NATGatewayState.PENDING
        assert nat_gateway.state_transitions[1].state == NATGatewayState.AVAILABLE

    def test_default_data_processed_is_zero(self) -> None:
        """Test default data processed is zero."""
        nat_gateway = NATGatewayResource(
            id="arn:aws:ec2:us-east-1:123456789012:natgateway/nat-default123456789",
            resource_type="natgateway",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.PENDING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            nat_gateway_id="nat-default123456789",
            nat_gateway_arn="arn:aws:ec2:us-east-1:123456789012:natgateway/nat-default123456789",
            vpc_id="vpc-default123456789",
            subnet_id="subnet-default12345678",
        )
        assert nat_gateway.data_processed_gb == 0.0

    def test_resource_type_is_natgateway(self) -> None:
        """Test resource_type defaults to 'natgateway'."""
        nat_gateway = NATGatewayResource(
            id="test-id",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.PENDING,
            created_at=datetime.now(),
            nat_gateway_id="nat-test123456789",
            nat_gateway_arn="arn:aws:ec2:us-east-1:123456789012:natgateway/nat-test123456789",
            vpc_id="vpc-test123456789",
            subnet_id="subnet-test123456789",
        )
        assert nat_gateway.resource_type == "natgateway"


# ========== NAT Gateway Pricing Tests ==========


class TestNATGatewayPricing:
    """Tests for NAT Gateway pricing calculations."""

    def test_base_hourly_pricing_us_east_1(self) -> None:
        """Test base hourly pricing in us-east-1."""
        loader = PricingLoader()
        price = loader.get_natgateway_hourly_price(
            data_processed_gb=0.0,
            region="us-east-1",
        )
        assert price == pytest.approx(0.045, rel=0.01)

    def test_base_hourly_pricing_us_west_1(self) -> None:
        """Test base hourly pricing in us-west-1."""
        loader = PricingLoader()
        price = loader.get_natgateway_hourly_price(
            data_processed_gb=0.0,
            region="us-west-1",
        )
        assert price == pytest.approx(0.048, rel=0.01)

    def test_pricing_with_data_processing(self) -> None:
        """Test pricing with data processing included."""
        loader = PricingLoader()
        price = loader.get_natgateway_hourly_price(
            data_processed_gb=10.0,
            region="us-east-1",
        )
        # $0.045/hour + $0.045/GB * 10GB = $0.045 + $0.45 = $0.495
        assert price == pytest.approx(0.495, rel=0.01)

    def test_pricing_with_large_data_processing(self) -> None:
        """Test pricing with large data processing."""
        loader = PricingLoader()
        price = loader.get_natgateway_hourly_price(
            data_processed_gb=100.0,
            region="us-east-1",
        )
        # $0.045/hour + $0.045/GB * 100GB = $0.045 + $4.50 = $4.545
        assert price == pytest.approx(4.545, rel=0.01)

    def test_pricing_unknown_region_uses_default(self) -> None:
        """Test that unknown region falls back to default pricing."""
        loader = PricingLoader()
        price = loader.get_natgateway_hourly_price(
            data_processed_gb=0.0,
            region="unknown-region-1",
        )
        # Should fall back to default $0.045/hour
        assert price == pytest.approx(0.045, rel=0.01)

    def test_pricing_zero_data_equals_base(self) -> None:
        """Test that zero data processed equals base hourly price."""
        loader = PricingLoader()
        price_zero = loader.get_natgateway_hourly_price(
            data_processed_gb=0.0,
            region="us-east-1",
        )
        # Zero data should equal just the base hourly rate
        assert price_zero == pytest.approx(0.045, rel=0.01)

    def test_pricing_scales_linearly_with_data(self) -> None:
        """Test that pricing scales linearly with data processed."""
        loader = PricingLoader()
        price_10gb = loader.get_natgateway_hourly_price(
            data_processed_gb=10.0,
            region="us-east-1",
        )
        price_20gb = loader.get_natgateway_hourly_price(
            data_processed_gb=20.0,
            region="us-east-1",
        )
        # The difference should be 10GB * $0.045/GB = $0.45
        assert price_20gb - price_10gb == pytest.approx(0.45, rel=0.01)

    def test_public_and_private_same_base_pricing(self) -> None:
        """Test that public and private NAT Gateways have the same base pricing.

        Note: In AWS, both public and private NAT Gateways have the same
        hourly charge. The main difference is data processing pricing
        for inter-AZ data transfer (private NAT Gateway) vs internet
        data transfer (public NAT Gateway).
        """
        loader = PricingLoader()
        # Both public and private NAT Gateways should have the same base price
        price = loader.get_natgateway_hourly_price(
            data_processed_gb=0.0,
            region="us-east-1",
        )
        assert price == pytest.approx(0.045, rel=0.01)


# ========== NAT Gateway ARN Tests ==========


class TestNATGatewayARN:
    """Tests for NAT Gateway ARN format."""

    def test_arn_format(self) -> None:
        """Test NAT Gateway ARN follows expected format."""
        nat_gateway = NATGatewayResource(
            id="arn:aws:ec2:us-east-1:123456789012:natgateway/nat-0123456789abcdef0",
            resource_type="natgateway",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.PENDING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            nat_gateway_id="nat-0123456789abcdef0",
            nat_gateway_arn="arn:aws:ec2:us-east-1:123456789012:natgateway/nat-0123456789abcdef0",
            vpc_id="vpc-0123456789abcdef0",
            subnet_id="subnet-0123456789abcdef0",
        )
        assert nat_gateway.nat_gateway_arn.startswith("arn:aws:ec2:")
        assert ":natgateway/" in nat_gateway.nat_gateway_arn
        assert nat_gateway.nat_gateway_id in nat_gateway.nat_gateway_arn

    def test_arn_contains_region(self) -> None:
        """Test NAT Gateway ARN contains the correct region."""
        nat_gateway = NATGatewayResource(
            id="arn:aws:ec2:eu-west-1:123456789012:natgateway/nat-eu123456789012345",
            resource_type="natgateway",
            account_id="123456789012",
            region="eu-west-1",
            state=ResourceState.PENDING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            nat_gateway_id="nat-eu123456789012345",
            nat_gateway_arn="arn:aws:ec2:eu-west-1:123456789012:natgateway/nat-eu123456789012345",
            vpc_id="vpc-eu123456789012345",
            subnet_id="subnet-eu1234567890123",
        )
        assert "eu-west-1" in nat_gateway.nat_gateway_arn

    def test_arn_contains_account_id(self) -> None:
        """Test NAT Gateway ARN contains the correct account ID."""
        nat_gateway = NATGatewayResource(
            id="arn:aws:ec2:us-east-1:987654321098:natgateway/nat-acct1234567890123",
            resource_type="natgateway",
            account_id="987654321098",
            region="us-east-1",
            state=ResourceState.PENDING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            nat_gateway_id="nat-acct1234567890123",
            nat_gateway_arn="arn:aws:ec2:us-east-1:987654321098:natgateway/nat-acct1234567890123",
            vpc_id="vpc-acct1234567890123",
            subnet_id="subnet-acct123456789012",
        )
        assert "987654321098" in nat_gateway.nat_gateway_arn


# ========== NAT Gateway Connectivity Type Tests ==========


class TestNATGatewayConnectivityType:
    """Tests for NAT Gateway connectivity type."""

    def test_default_connectivity_type_is_public(self) -> None:
        """Test default connectivity type is public."""
        nat_gateway = NATGatewayResource(
            id="arn:aws:ec2:us-east-1:123456789012:natgateway/nat-defcon12345678901",
            resource_type="natgateway",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.PENDING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            nat_gateway_id="nat-defcon12345678901",
            nat_gateway_arn="arn:aws:ec2:us-east-1:123456789012:natgateway/nat-defcon12345678901",
            vpc_id="vpc-defcon12345678901",
            subnet_id="subnet-defcon1234567890",
        )
        assert nat_gateway.connectivity_type == "public"

    def test_private_connectivity_type(self) -> None:
        """Test setting private connectivity type."""
        nat_gateway = NATGatewayResource(
            id="arn:aws:ec2:us-east-1:123456789012:natgateway/nat-privat12345678901",
            resource_type="natgateway",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.PENDING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            nat_gateway_id="nat-privat12345678901",
            nat_gateway_arn="arn:aws:ec2:us-east-1:123456789012:natgateway/nat-privat12345678901",
            vpc_id="vpc-privat12345678901",
            subnet_id="subnet-privat1234567890",
            connectivity_type="private",
        )
        assert nat_gateway.connectivity_type == "private"

    def test_public_nat_gateway_has_elastic_ip(self) -> None:
        """Test that public NAT Gateway can have an Elastic IP allocation ID."""
        nat_gateway = NATGatewayResource(
            id="test-id",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.PENDING,
            created_at=datetime.now(),
            nat_gateway_id="nat-public123456789",
            nat_gateway_arn="arn:aws:ec2:us-east-1:123456789012:natgateway/nat-public123456789",
            vpc_id="vpc-public123456789",
            subnet_id="subnet-public12345678",
            connectivity_type="public",
            elastic_ip_allocation_id="eipalloc-0123456789abcdef0",
        )
        assert nat_gateway.connectivity_type == "public"
        assert nat_gateway.elastic_ip_allocation_id == "eipalloc-0123456789abcdef0"

    def test_private_nat_gateway_no_elastic_ip(self) -> None:
        """Test that private NAT Gateway does not require an Elastic IP."""
        nat_gateway = NATGatewayResource(
            id="test-id",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.PENDING,
            created_at=datetime.now(),
            nat_gateway_id="nat-private12345678",
            nat_gateway_arn="arn:aws:ec2:us-east-1:123456789012:natgateway/nat-private12345678",
            vpc_id="vpc-private12345678",
            subnet_id="subnet-private1234567",
            connectivity_type="private",
        )
        assert nat_gateway.connectivity_type == "private"
        assert nat_gateway.elastic_ip_allocation_id is None


# ========== Director NAT Gateway Methods Tests ==========


class TestDirectorNATGatewayMethods:
    """Tests for FluxDirector NAT Gateway methods."""

    def test_create_nat_gateway_public(self, director: FluxDirector) -> None:
        """Test creating a public NAT Gateway."""
        resource_id = director.create_nat_gateway(
            account_id="123456789012",
            region="us-east-1",
            connectivity_type="public",
            tags={"Environment": "test"},
        )

        assert resource_id.startswith("arn:aws:ec2:")
        assert ":natgateway/" in resource_id

        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, NATGatewayResource)
        assert resource.connectivity_type == "public"
        assert resource.elastic_ip_allocation_id is not None
        assert resource.nat_state == NATGatewayState.PENDING
        assert resource.tags["Environment"] == "test"

    def test_create_nat_gateway_private(self, director: FluxDirector) -> None:
        """Test creating a private NAT Gateway."""
        resource_id = director.create_nat_gateway(
            account_id="123456789012",
            region="us-east-1",
            connectivity_type="private",
        )

        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, NATGatewayResource)
        assert resource.connectivity_type == "private"
        assert resource.elastic_ip_allocation_id is None

    def test_create_nat_gateway_with_vpc_subnet(self, director: FluxDirector) -> None:
        """Test creating a NAT Gateway with specific VPC and subnet IDs."""
        resource_id = director.create_nat_gateway(
            account_id="123456789012",
            region="us-east-1",
            vpc_id="vpc-custom123456789",
            subnet_id="subnet-custom1234567",
        )

        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, NATGatewayResource)
        assert resource.vpc_id == "vpc-custom123456789"
        assert resource.subnet_id == "subnet-custom1234567"

    def test_create_nat_gateway_generates_vpc_subnet(self, director: FluxDirector) -> None:
        """Test that NAT Gateway creation generates VPC and subnet IDs if not provided."""
        resource_id = director.create_nat_gateway(
            account_id="123456789012",
            region="us-east-1",
        )

        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, NATGatewayResource)
        assert resource.vpc_id.startswith("vpc-")
        assert resource.subnet_id.startswith("subnet-")

    def test_delete_nat_gateway(self, director: FluxDirector) -> None:
        """Test deleting a NAT Gateway."""
        # Create NAT Gateway first
        resource_id = director.create_nat_gateway(
            account_id="123456789012",
            region="us-east-1",
        )

        # Manually set to AVAILABLE state (simulate transition)
        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, NATGatewayResource)
        resource.nat_state = NATGatewayState.AVAILABLE
        resource.state = ResourceState.ACTIVE

        # Delete should succeed
        result = director.delete_nat_gateway(resource_id)
        assert result is True

        # Verify state changed to DELETING
        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, NATGatewayResource)
        assert resource.nat_state == NATGatewayState.DELETING

    def test_delete_nat_gateway_non_existent(self, director: FluxDirector) -> None:
        """Test deleting a non-existent NAT Gateway returns False."""
        result = director.delete_nat_gateway("arn:aws:ec2:us-east-1:123:natgateway/nat-nonexistent")
        assert result is False

    def test_delete_nat_gateway_pending_fails(self, director: FluxDirector) -> None:
        """Test that deleting a PENDING NAT Gateway fails."""
        # Create NAT Gateway (starts in PENDING state)
        resource_id = director.create_nat_gateway(
            account_id="123456789012",
            region="us-east-1",
        )

        # Try to delete while still PENDING
        result = director.delete_nat_gateway(resource_id)
        assert result is False

    def test_update_nat_gateway_data_processed(self, director: FluxDirector) -> None:
        """Test updating a NAT Gateway's data processed volume."""
        resource_id = director.create_nat_gateway(
            account_id="123456789012",
            region="us-east-1",
        )

        # Manually set to AVAILABLE state (simulate transition)
        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, NATGatewayResource)
        resource.nat_state = NATGatewayState.AVAILABLE
        resource.state = ResourceState.ACTIVE

        result = director.update_nat_gateway(resource_id, data_processed_gb=2500.0)
        assert result is True

        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, NATGatewayResource)
        assert resource.data_processed_gb == 2500.0

    def test_update_nat_gateway_non_existent(self, director: FluxDirector) -> None:
        """Test updating a non-existent NAT Gateway returns False."""
        result = director.update_nat_gateway(
            "arn:aws:ec2:us-east-1:123:natgateway/nat-nonexistent", data_processed_gb=100.0
        )
        assert result is False

    def test_update_nat_gateway_pending_fails(self, director: FluxDirector) -> None:
        """Test that updating a PENDING (not yet AVAILABLE) NAT Gateway fails."""
        resource_id = director.create_nat_gateway(
            account_id="123456789012",
            region="us-east-1",
        )

        # Resource is in PENDING state by default
        result = director.update_nat_gateway(resource_id, data_processed_gb=100.0)
        assert result is False

    def test_create_nat_gateway_adds_state_transition(self, director: FluxDirector) -> None:
        """Test that creating a NAT Gateway adds initial state transition."""
        resource_id = director.create_nat_gateway(
            account_id="123456789012",
            region="us-east-1",
        )

        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, NATGatewayResource)
        assert len(resource.state_transitions) >= 1
        assert resource.state_transitions[0].state == NATGatewayState.PENDING


# ========== NAT Gateway Selector Tests ==========


class TestNATGatewaySelector:
    """Tests for NAT Gateway resource selection."""

    def test_select_by_connectivity_type(self, world_state: WorldState) -> None:
        """Test selecting NAT Gateways by connectivity type."""
        # Add NAT Gateway resources
        ng1 = NATGatewayResource(
            id="ng1",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={},
            nat_gateway_id="nat-public1234567890",
            nat_gateway_arn="arn:aws:ec2:us-east-1:123456789012:natgateway/nat-public1234567890",
            vpc_id="vpc-public1234567890",
            subnet_id="subnet-public123456789",
            connectivity_type="public",
        )
        ng1.nat_state = NATGatewayState.AVAILABLE

        ng2 = NATGatewayResource(
            id="ng2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={},
            nat_gateway_id="nat-private123456789",
            nat_gateway_arn="arn:aws:ec2:us-east-1:123456789012:natgateway/nat-private123456789",
            vpc_id="vpc-private123456789",
            subnet_id="subnet-private12345678",
            connectivity_type="private",
        )
        ng2.nat_state = NATGatewayState.AVAILABLE

        world_state.add_resource(ng1)
        world_state.add_resource(ng2)

        # Select public NAT Gateways
        selected = select_resources(world_state, "connectivity_type=public", 10)
        assert len(selected) == 1
        assert isinstance(selected[0], NATGatewayResource)
        assert selected[0].connectivity_type == "public"

    def test_select_by_vpc_id(self, world_state: WorldState) -> None:
        """Test selecting NAT Gateways by VPC ID."""
        ng1 = NATGatewayResource(
            id="ng1",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={},
            nat_gateway_id="nat-vpc1-1234567890",
            nat_gateway_arn="arn:aws:ec2:us-east-1:123456789012:natgateway/nat-vpc1-1234567890",
            vpc_id="vpc-target12345678901",
            subnet_id="subnet-vpc1-123456789",
        )

        ng2 = NATGatewayResource(
            id="ng2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={},
            nat_gateway_id="nat-vpc2-1234567890",
            nat_gateway_arn="arn:aws:ec2:us-east-1:123456789012:natgateway/nat-vpc2-1234567890",
            vpc_id="vpc-other12345678901",
            subnet_id="subnet-vpc2-123456789",
        )

        world_state.add_resource(ng1)
        world_state.add_resource(ng2)

        # Select by VPC ID
        selected = select_resources(world_state, "vpc_id=vpc-target12345678901", 10)
        assert len(selected) == 1
        assert isinstance(selected[0], NATGatewayResource)
        assert selected[0].vpc_id == "vpc-target12345678901"

    def test_select_by_subnet_id(self, world_state: WorldState) -> None:
        """Test selecting NAT Gateways by subnet ID."""
        ng = NATGatewayResource(
            id="ng1",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={},
            nat_gateway_id="nat-subnet-123456789",
            nat_gateway_arn="arn:aws:ec2:us-east-1:123456789012:natgateway/nat-subnet-123456789",
            vpc_id="vpc-subnet-123456789",
            subnet_id="subnet-target12345678",
        )

        world_state.add_resource(ng)

        selected = select_resources(world_state, "subnet_id=subnet-target12345678", 10)
        assert len(selected) == 1
        assert isinstance(selected[0], NATGatewayResource)
        assert selected[0].subnet_id == "subnet-target12345678"

    def test_select_by_nat_gateway_id(self, world_state: WorldState) -> None:
        """Test selecting NAT Gateways by NAT Gateway ID."""
        ng = NATGatewayResource(
            id="ng1",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={},
            nat_gateway_id="nat-specific12345678",
            nat_gateway_arn="arn:aws:ec2:us-east-1:123456789012:natgateway/nat-specific12345678",
            vpc_id="vpc-specific12345678",
            subnet_id="subnet-specific1234567",
        )

        world_state.add_resource(ng)

        selected = select_resources(world_state, "nat_gateway_id=nat-specific12345678", 10)
        assert len(selected) == 1
        assert isinstance(selected[0], NATGatewayResource)
        assert selected[0].nat_gateway_id == "nat-specific12345678"

    def test_select_by_nat_state(self, world_state: WorldState) -> None:
        """Test selecting NAT Gateways by NAT state."""
        ng1 = NATGatewayResource(
            id="ng1",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={},
            nat_gateway_id="nat-available1234567",
            nat_gateway_arn="arn:aws:ec2:us-east-1:123456789012:natgateway/nat-available1234567",
            vpc_id="vpc-available1234567",
            subnet_id="subnet-available123456",
            nat_state=NATGatewayState.AVAILABLE,
        )

        ng2 = NATGatewayResource(
            id="ng2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.PENDING,
            created_at=datetime.now(),
            tags={},
            nat_gateway_id="nat-pending12345678",
            nat_gateway_arn="arn:aws:ec2:us-east-1:123456789012:natgateway/nat-pending12345678",
            vpc_id="vpc-pending12345678",
            subnet_id="subnet-pending1234567",
            nat_state=NATGatewayState.PENDING,
        )

        world_state.add_resource(ng1)
        world_state.add_resource(ng2)

        # Select available NAT Gateways
        selected = select_resources(world_state, "nat_state=available", 10)
        assert len(selected) == 1
        assert isinstance(selected[0], NATGatewayResource)
        assert selected[0].nat_state == NATGatewayState.AVAILABLE

    def test_select_by_resource_type(self, world_state: WorldState) -> None:
        """Test selecting resources by type (natgateway)."""
        ng = NATGatewayResource(
            id="ng1",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={},
            nat_gateway_id="nat-type1234567890",
            nat_gateway_arn="arn:aws:ec2:us-east-1:123456789012:natgateway/nat-type1234567890",
            vpc_id="vpc-type1234567890",
            subnet_id="subnet-type123456789",
        )
        world_state.add_resource(ng)

        selected = select_resources(world_state, "resource_type=natgateway", 10)
        assert len(selected) == 1
        assert selected[0].resource_type == "natgateway"


# ========== NAT Gateway Observer Tests ==========


class TestNATGatewayCUR2Observer:
    """Tests for NAT Gateway support in the CUR 2.0 observer."""

    def _finalize(
        self,
        tmp_path: Path,
        world_state: WorldState,
        pricing_loader: PricingLoader,
        scenario: ScenarioConfig,
        ledger: IntervalLedger,
    ) -> None:
        CUR2Observer(
            output_dir=tmp_path,
            world_state=world_state,
            pricing_loader=pricing_loader,
            interval_ledger=ledger,
            scenario=scenario,
        ).finalize()

    def test_cur_nat_gateway_row(
        self,
        tmp_path: Path,
        world_state: WorldState,
        pricing_loader: PricingLoader,
        sample_scenario: ScenarioConfig,
    ) -> None:
        """Test CUR 2.0 observer generates a NAT Gateway line item with the base hourly rate."""
        start = datetime(2024, 1, 15, 0, 0, 0)
        end = datetime(2024, 1, 15, 1, 0, 0)
        ng = NATGatewayResource(
            id="ng1",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=start,
            tags={},
            nat_gateway_id="nat-cur1234567890123",
            nat_gateway_arn="arn:aws:ec2:us-east-1:123456789012:natgateway/nat-cur1234567890123",
            vpc_id="vpc-cur1234567890123",
            subnet_id="subnet-cur12345678901",
            nat_state=NATGatewayState.AVAILABLE,
        )
        world_state.add_resource(ng)

        ledger = IntervalLedger()
        ledger.record_change(ng, start)
        ledger.close_all(end)
        self._finalize(tmp_path, world_state, pricing_loader, sample_scenario, ledger)

        table = read_cur2_table(tmp_path)
        # NAT Gateway decomposes into Hours + BytesProcessed (P4-B); with no data
        # processed only the Hours row is billed.
        assert table.num_rows == 1
        expected_rate = pricing_loader.get_natgateway_hourly_price(
            data_processed_gb=0.0, region="us-east-1"
        )
        assert sum(table.column("line_item_unblended_cost").to_pylist()) == pytest.approx(
            expected_rate
        )
        assert set(table.column("line_item_usage_type").to_pylist()) == {
            "NatGateway-Hours",
        }

    def test_cur_nat_gateway_with_data_processing(
        self,
        tmp_path: Path,
        world_state: WorldState,
        pricing_loader: PricingLoader,
        sample_scenario: ScenarioConfig,
    ) -> None:
        """Test CUR 2.0 observer includes data processing costs in the unblended cost."""
        start = datetime(2024, 1, 15, 0, 0, 0)
        end = datetime(2024, 1, 15, 1, 0, 0)
        ng = NATGatewayResource(
            id="ng1",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=start,
            tags={},
            nat_gateway_id="nat-data1234567890",
            nat_gateway_arn="arn:aws:ec2:us-east-1:123456789012:natgateway/nat-data1234567890",
            vpc_id="vpc-data1234567890",
            subnet_id="subnet-data123456789",
            nat_state=NATGatewayState.AVAILABLE,
            data_processed_gb=50.0,
        )
        world_state.add_resource(ng)

        ledger = IntervalLedger()
        ledger.record_change(ng, start)
        ledger.close_all(end)
        self._finalize(tmp_path, world_state, pricing_loader, sample_scenario, ledger)

        table = read_cur2_table(tmp_path)
        # NAT Gateway decomposes into 2 line items (Hours + BytesProcessed, P4-B).
        assert table.num_rows == 2
        expected_rate = pricing_loader.get_natgateway_hourly_price(
            data_processed_gb=50.0, region="us-east-1"
        )
        base_rate = pricing_loader.get_natgateway_hourly_price(
            data_processed_gb=0.0, region="us-east-1"
        )
        assert expected_rate > base_rate
        assert sum(table.column("line_item_unblended_cost").to_pylist()) == pytest.approx(
            expected_rate
        )

    def test_cur_pending_nat_gateway_not_billed(
        self,
        tmp_path: Path,
        world_state: WorldState,
        pricing_loader: PricingLoader,
        sample_scenario: ScenarioConfig,
    ) -> None:
        """Test CUR 2.0 observer does not bill PENDING NAT Gateways."""
        start = datetime(2024, 1, 15, 0, 0, 0)
        end = datetime(2024, 1, 15, 1, 0, 0)
        ng = NATGatewayResource(
            id="ng1",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.PENDING,
            created_at=start,
            tags={},
            nat_gateway_id="nat-pending123456789",
            nat_gateway_arn="arn:aws:ec2:us-east-1:123456789012:natgateway/nat-pending123456789",
            vpc_id="vpc-pending123456789",
            subnet_id="subnet-pending1234567",
            nat_state=NATGatewayState.PENDING,
        )
        world_state.add_resource(ng)

        ledger = IntervalLedger()
        ledger.record_change(ng, start)
        ledger.close_all(end)
        self._finalize(tmp_path, world_state, pricing_loader, sample_scenario, ledger)

        table = read_cur2_table(tmp_path)
        assert table.num_rows == 0


class TestNATGatewayGroundTruthObserver:
    """Tests for NAT Gateway support in GroundTruth observer.

    Note: Currently the GroundTruthObserver has limited NAT Gateway support.
    These tests document the current behavior and expected enhancements.
    """

    def test_ground_truth_nat_gateway_state_change(
        self, tmp_path: Path, world_state: WorldState, pricing_loader: PricingLoader
    ) -> None:
        """Test GroundTruth observer tracks NAT Gateway state changes."""
        observer = GroundTruthObserver(
            output_dir=tmp_path, world_state=world_state, pricing_loader=pricing_loader
        )

        ng = NATGatewayResource(
            id="ng1",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={},
            nat_gateway_id="nat-gt12345678901234",
            nat_gateway_arn="arn:aws:ec2:us-east-1:123456789012:natgateway/nat-gt12345678901234",
            vpc_id="vpc-gt12345678901234",
            subnet_id="subnet-gt1234567890123",
            nat_state=NATGatewayState.AVAILABLE,
        )

        world_state.add_resource(ng)

        # Trigger state change
        timestamp = datetime(2024, 1, 15, 12, 0, 0)
        observer.on_state_change(ng, ResourceState.PENDING, ResourceState.ACTIVE, timestamp)
        observer.finalize()

        # Check ground truth file
        gt_dir = tmp_path / "ground_truth"
        assert gt_dir.exists()
        gt_files = list(gt_dir.glob("*.jsonl"))
        assert len(gt_files) == 1


# ========== NAT Gateway Full Lifecycle Tests ==========


class TestNATGatewayLifecycle:
    """Tests for NAT Gateway full lifecycle operations."""

    def test_full_lifecycle_public_nat_gateway(self, tmp_path: Path) -> None:
        """Test complete lifecycle of a public NAT Gateway."""
        scenario_data = {
            "seed": 42,
            "company": "test-company",
            "simulation": {
                "start_date": "2024-01-15T00:00:00Z",
                "duration_hours": 4,
                "accounts": [
                    {"id": "123456789012", "name": "test-account", "regions": ["us-east-1"]}
                ],
            },
            "scripted_events": [],
        }
        scenario = ScenarioConfig.model_validate(scenario_data)
        director = FluxDirector(scenario=scenario, output_dir=tmp_path)

        # Create NAT Gateway
        resource_id = director.create_nat_gateway(
            account_id="123456789012",
            region="us-east-1",
            connectivity_type="public",
            tags={"Environment": "test", "Application": "lifecycle-test"},
        )

        # Verify creation
        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, NATGatewayResource)
        assert resource.nat_state == NATGatewayState.PENDING
        assert resource.connectivity_type == "public"
        assert resource.elastic_ip_allocation_id is not None

        # Simulate transition to AVAILABLE
        resource.nat_state = NATGatewayState.AVAILABLE
        resource.state = ResourceState.ACTIVE

        # Delete NAT Gateway
        result = director.delete_nat_gateway(resource_id)
        assert result is True
        assert resource.nat_state == NATGatewayState.DELETING

    def test_full_lifecycle_private_nat_gateway(self, tmp_path: Path) -> None:
        """Test complete lifecycle of a private NAT Gateway."""
        scenario_data = {
            "seed": 42,
            "company": "test-company",
            "simulation": {
                "start_date": "2024-01-15T00:00:00Z",
                "duration_hours": 4,
                "accounts": [
                    {"id": "123456789012", "name": "test-account", "regions": ["us-east-1"]}
                ],
            },
            "scripted_events": [],
        }
        scenario = ScenarioConfig.model_validate(scenario_data)
        director = FluxDirector(scenario=scenario, output_dir=tmp_path)

        # Create private NAT Gateway
        resource_id = director.create_nat_gateway(
            account_id="123456789012",
            region="us-east-1",
            connectivity_type="private",
        )

        # Verify creation
        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, NATGatewayResource)
        assert resource.connectivity_type == "private"
        assert resource.elastic_ip_allocation_id is None

    def test_multiple_nat_gateways_in_vpc(self, director: FluxDirector) -> None:
        """Test creating multiple NAT Gateways in the same VPC."""
        vpc_id = "vpc-multi1234567890"

        # Create first NAT Gateway in VPC
        ng1_id = director.create_nat_gateway(
            account_id="123456789012",
            region="us-east-1",
            vpc_id=vpc_id,
            subnet_id="subnet-multi1234567890a",
            connectivity_type="public",
        )

        # Create second NAT Gateway in same VPC (different subnet)
        ng2_id = director.create_nat_gateway(
            account_id="123456789012",
            region="us-east-1",
            vpc_id=vpc_id,
            subnet_id="subnet-multi1234567890b",
            connectivity_type="public",
        )

        ng1 = director.world.get_resource(ng1_id)
        ng2 = director.world.get_resource(ng2_id)

        assert ng1 is not None
        assert ng2 is not None
        assert isinstance(ng1, NATGatewayResource)
        assert isinstance(ng2, NATGatewayResource)

        # Both should be in the same VPC
        assert ng1.vpc_id == vpc_id
        assert ng2.vpc_id == vpc_id

        # But different subnets
        assert ng1.subnet_id != ng2.subnet_id

        # And different NAT Gateway IDs
        assert ng1.nat_gateway_id != ng2.nat_gateway_id


class TestNATGatewayScenarioExecution:
    """Tests for NAT Gateway scripted-event execution (create -> update)."""

    def test_update_nat_gateways_scripted_event(self, tmp_path: Path) -> None:
        """Test executing an update_nat_gateways scripted event via the scenario path."""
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
                    "action": "create_nat_gateways",
                    "count": 1,
                    "connectivity_type": "public",
                },
                {
                    "hour": 24,
                    "action": "update_nat_gateways",
                    "count": 1,
                    "selector": "resource_type=natgateway",
                    "data_transfer_gb": 3000.0,
                },
            ],
        }
        scenario = ScenarioConfig.model_validate(scenario_data)
        director = FluxDirector(scenario=scenario, output_dir=tmp_path)

        director.run()

        nat_gateways = [
            r for r in director.world.resources.values() if isinstance(r, NATGatewayResource)
        ]
        assert len(nat_gateways) == 1
        assert nat_gateways[0].data_processed_gb == 3000.0

    def test_update_nat_gateway_dispatch_directly(self, director: FluxDirector) -> None:
        """Test the update_nat_gateways dispatch branch in _execute_scripted_event."""
        create_event = ScriptedEvent(
            hour=0,
            action="create_nat_gateways",
            count=1,
        )
        director._execute_scripted_event(create_event)

        resource = next(
            r for r in director.world.resources.values() if isinstance(r, NATGatewayResource)
        )
        resource.nat_state = NATGatewayState.AVAILABLE
        resource.state = ResourceState.ACTIVE

        update_event = ScriptedEvent(
            hour=1,
            action="update_nat_gateways",
            count=1,
            selector="resource_type=natgateway",
            data_transfer_gb=750.0,
        )
        director._execute_scripted_event(update_event)

        resource = director.world.get_resource(resource.id)
        assert resource is not None
        assert isinstance(resource, NATGatewayResource)
        assert resource.data_processed_gb == 750.0


class TestNATGatewayPriceDecomposition:
    """Tests for NAT Gateway price decomposition into structured LineItems."""

    def test_price_natgateway_returns_two_line_items(self, pricing_loader: PricingLoader) -> None:
        from curgen.pricing import LineItem

        items = pricing_loader.price_natgateway(data_processed_gb=100.0, region="us-east-1")

        assert len(items) == 2
        for item in items:
            assert isinstance(item, LineItem)
            assert item.cost == item.quantity * item.rate

        base = items[0]
        assert base.usage_type == "NatGateway-Hours"
        assert base.unit == "Hrs"
        assert base.quantity == 1

        data = items[1]
        assert data.usage_type == "NatGateway-Bytes"
        assert data.unit == "GB"
        assert float(data.quantity) == 100.0

    def test_price_natgateway_zero_data_processed(self, pricing_loader: PricingLoader) -> None:
        items = pricing_loader.price_natgateway(data_processed_gb=0.0, region="us-east-1")

        assert len(items) == 2
        data = items[1]
        assert float(data.quantity) == 0.0
        assert float(data.cost) == 0.0

    def test_price_natgateway_matches_summing_wrapper(self, pricing_loader: PricingLoader) -> None:
        from curgen.pricing import sum_line_items

        for data_gb in (0.0, 100.0, 5000.0):
            items = pricing_loader.price_natgateway(data_processed_gb=data_gb, region="us-east-1")
            wrapper_price = pricing_loader.get_natgateway_hourly_price(
                data_processed_gb=data_gb, region="us-east-1"
            )
            assert abs(sum_line_items(items) - wrapper_price) < 1e-9
