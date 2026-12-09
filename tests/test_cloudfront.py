"""Tests for CloudFront distribution support in CURGen.

This module contains comprehensive tests for CloudFront models, director operations,
pricing calculations, CUR row generation, and selectors.
"""

from datetime import datetime, timedelta
from pathlib import Path

import pytest

from curgen.billing_interval import IntervalLedger
from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.models import (
    CloudFrontDistributionResource,
    CloudFrontState,
    CloudFrontStateTransition,
    ResourceState,
)
from curgen.observers.cur2 import CUR2Observer
from curgen.observers.ground_truth import GroundTruthObserver
from curgen.pricing import PricingLoader
from curgen.scenario import ScenarioConfig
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
def sample_distribution() -> CloudFrontDistributionResource:
    """Create a sample CloudFront distribution for testing."""
    return CloudFrontDistributionResource(
        id="arn:aws:cloudfront::123456789012:distribution/E1234567890ABC",
        resource_type="cloudfront",
        account_id="123456789012",
        region="us-east-1",
        state=ResourceState.PENDING,
        created_at=datetime(2024, 1, 15, 10, 0, 0),
        distribution_id="E1234567890ABC",
        distribution_arn="arn:aws:cloudfront::123456789012:distribution/E1234567890ABC",
        domain_name="e1234567890abc.cloudfront.net",
        origin_domain="origin.example.com",
    )


# ========== CloudFrontState Tests ==========


class TestCloudFrontState:
    """Tests for CloudFrontState enum."""

    def test_deploying_state(self) -> None:
        """Test DEPLOYING state value."""
        assert CloudFrontState.DEPLOYING.value == "Deploying"

    def test_deployed_state(self) -> None:
        """Test DEPLOYED state value."""
        assert CloudFrontState.DEPLOYED.value == "Deployed"

    def test_disabling_state(self) -> None:
        """Test DISABLING state value."""
        assert CloudFrontState.DISABLING.value == "Disabling"

    def test_disabled_state(self) -> None:
        """Test DISABLED state value."""
        assert CloudFrontState.DISABLED.value == "Disabled"

    def test_deleting_state(self) -> None:
        """Test DELETING state value."""
        assert CloudFrontState.DELETING.value == "Deleting"

    def test_deleted_state(self) -> None:
        """Test DELETED state value."""
        assert CloudFrontState.DELETED.value == "Deleted"

    def test_all_states_present(self) -> None:
        """Test all expected states are present."""
        expected_states = {"Deploying", "Deployed", "Disabling", "Disabled", "Deleting", "Deleted"}
        actual_states = {state.value for state in CloudFrontState}
        assert actual_states == expected_states


# ========== CloudFrontStateTransition Tests ==========


class TestCloudFrontStateTransition:
    """Tests for CloudFrontStateTransition model."""

    def test_create_state_transition(self) -> None:
        """Test creating a state transition."""
        timestamp = datetime(2024, 1, 15, 10, 0, 0)
        transition = CloudFrontStateTransition(
            state=CloudFrontState.DEPLOYING,
            timestamp=timestamp,
        )
        assert transition.state == CloudFrontState.DEPLOYING
        assert transition.timestamp == timestamp

    def test_transition_to_deployed(self) -> None:
        """Test transition to DEPLOYED state."""
        timestamp = datetime(2024, 1, 15, 10, 5, 0)
        transition = CloudFrontStateTransition(
            state=CloudFrontState.DEPLOYED,
            timestamp=timestamp,
        )
        assert transition.state == CloudFrontState.DEPLOYED

    def test_transition_to_disabled(self) -> None:
        """Test transition to DISABLED state."""
        timestamp = datetime(2024, 1, 15, 11, 0, 0)
        transition = CloudFrontStateTransition(
            state=CloudFrontState.DISABLED,
            timestamp=timestamp,
        )
        assert transition.state == CloudFrontState.DISABLED

    def test_transition_to_deleted(self) -> None:
        """Test transition to DELETED state."""
        timestamp = datetime(2024, 1, 15, 12, 0, 0)
        transition = CloudFrontStateTransition(
            state=CloudFrontState.DELETED,
            timestamp=timestamp,
        )
        assert transition.state == CloudFrontState.DELETED


# ========== CloudFrontDistributionResource Model Tests ==========


class TestCloudFrontDistributionResource:
    """Tests for CloudFrontDistributionResource model."""

    def test_create_basic_distribution(self) -> None:
        """Test creating a basic CloudFront distribution."""
        distribution = CloudFrontDistributionResource(
            id="arn:aws:cloudfront::123456789012:distribution/E1234567890ABC",
            resource_type="cloudfront",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.PENDING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            distribution_id="E1234567890ABC",
            distribution_arn="arn:aws:cloudfront::123456789012:distribution/E1234567890ABC",
            domain_name="e1234567890abc.cloudfront.net",
            origin_domain="origin.example.com",
        )
        assert distribution.distribution_id == "E1234567890ABC"
        assert distribution.domain_name == "e1234567890abc.cloudfront.net"
        assert distribution.origin_domain == "origin.example.com"
        assert distribution.cloudfront_state == CloudFrontState.DEPLOYING
        assert distribution.enabled is True
        assert distribution.price_class == "PriceClass_All"

    def test_create_distribution_with_custom_price_class(self) -> None:
        """Test creating a distribution with custom price class."""
        distribution = CloudFrontDistributionResource(
            id="arn:aws:cloudfront::123456789012:distribution/E2222222222BBB",
            resource_type="cloudfront",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.PENDING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            distribution_id="E2222222222BBB",
            distribution_arn="arn:aws:cloudfront::123456789012:distribution/E2222222222BBB",
            domain_name="e2222222222bbb.cloudfront.net",
            origin_domain="origin.example.com",
            price_class="PriceClass_100",
        )
        assert distribution.price_class == "PriceClass_100"

    def test_create_distribution_with_custom_http_version(self) -> None:
        """Test creating a distribution with custom HTTP version."""
        distribution = CloudFrontDistributionResource(
            id="arn:aws:cloudfront::123456789012:distribution/E3333333333CCC",
            resource_type="cloudfront",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.PENDING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            distribution_id="E3333333333CCC",
            distribution_arn="arn:aws:cloudfront::123456789012:distribution/E3333333333CCC",
            domain_name="e3333333333ccc.cloudfront.net",
            origin_domain="origin.example.com",
            http_version="http3",
        )
        assert distribution.http_version == "http3"

    def test_create_disabled_distribution(self) -> None:
        """Test creating a disabled distribution."""
        distribution = CloudFrontDistributionResource(
            id="arn:aws:cloudfront::123456789012:distribution/E4444444444DDD",
            resource_type="cloudfront",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.PENDING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            distribution_id="E4444444444DDD",
            distribution_arn="arn:aws:cloudfront::123456789012:distribution/E4444444444DDD",
            domain_name="e4444444444ddd.cloudfront.net",
            origin_domain="origin.example.com",
            enabled=False,
        )
        assert distribution.enabled is False

    def test_create_distribution_with_custom_usage_metrics(self) -> None:
        """Test creating a distribution with custom usage metrics."""
        distribution = CloudFrontDistributionResource(
            id="arn:aws:cloudfront::123456789012:distribution/E5555555555EEE",
            resource_type="cloudfront",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.PENDING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            distribution_id="E5555555555EEE",
            distribution_arn="arn:aws:cloudfront::123456789012:distribution/E5555555555EEE",
            domain_name="e5555555555eee.cloudfront.net",
            origin_domain="origin.example.com",
            monthly_requests=5000000,
            data_transfer_gb=500.0,
        )
        assert distribution.monthly_requests == 5000000
        assert distribution.data_transfer_gb == 500.0

    def test_distribution_with_tags(self) -> None:
        """Test creating a distribution with tags."""
        distribution = CloudFrontDistributionResource(
            id="arn:aws:cloudfront::123456789012:distribution/E6666666666FFF",
            resource_type="cloudfront",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.PENDING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            distribution_id="E6666666666FFF",
            distribution_arn="arn:aws:cloudfront::123456789012:distribution/E6666666666FFF",
            domain_name="e6666666666fff.cloudfront.net",
            origin_domain="origin.example.com",
            tags={"Environment": "production", "Team": "frontend"},
        )
        assert distribution.tags["Environment"] == "production"
        assert distribution.tags["Team"] == "frontend"

    def test_state_transitions_list(self) -> None:
        """Test adding state transitions to a distribution."""
        distribution = CloudFrontDistributionResource(
            id="arn:aws:cloudfront::123456789012:distribution/E7777777777GGG",
            resource_type="cloudfront",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.PENDING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            distribution_id="E7777777777GGG",
            distribution_arn="arn:aws:cloudfront::123456789012:distribution/E7777777777GGG",
            domain_name="e7777777777ggg.cloudfront.net",
            origin_domain="origin.example.com",
        )

        # Add initial transition
        distribution.state_transitions.append(
            CloudFrontStateTransition(
                state=CloudFrontState.DEPLOYING,
                timestamp=datetime(2024, 1, 15, 10, 0, 0),
            )
        )

        # Add deployed transition
        distribution.state_transitions.append(
            CloudFrontStateTransition(
                state=CloudFrontState.DEPLOYED,
                timestamp=datetime(2024, 1, 15, 10, 10, 0),
            )
        )

        assert len(distribution.state_transitions) == 2
        assert distribution.state_transitions[0].state == CloudFrontState.DEPLOYING
        assert distribution.state_transitions[1].state == CloudFrontState.DEPLOYED

    def test_resource_type_default(self) -> None:
        """Test that resource_type defaults to 'cloudfront'."""
        distribution = CloudFrontDistributionResource(
            id="arn:aws:cloudfront::123456789012:distribution/ETEST",
            resource_type="cloudfront",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.PENDING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            distribution_id="ETEST",
            distribution_arn="arn:aws:cloudfront::123456789012:distribution/ETEST",
            domain_name="etest.cloudfront.net",
            origin_domain="origin.example.com",
        )
        assert distribution.resource_type == "cloudfront"


# ========== CloudFront Pricing Tests ==========


class TestCloudFrontPricing:
    """Tests for CloudFront pricing calculations."""

    def test_basic_cloudfront_pricing(self) -> None:
        """Test basic CloudFront pricing calculation."""
        loader = PricingLoader()
        price = loader.get_cloudfront_hourly_price(
            monthly_requests=1000000,
            data_transfer_gb=100.0,
            region="us-east-1",
        )
        # Price should be positive
        assert price > 0

    def test_higher_requests_higher_price(self) -> None:
        """Test that more requests results in higher price."""
        loader = PricingLoader()
        low_request_price = loader.get_cloudfront_hourly_price(
            monthly_requests=100000,
            data_transfer_gb=10.0,
            region="us-east-1",
        )
        high_request_price = loader.get_cloudfront_hourly_price(
            monthly_requests=10000000,
            data_transfer_gb=10.0,
            region="us-east-1",
        )
        assert high_request_price > low_request_price

    def test_higher_data_transfer_higher_price(self) -> None:
        """Test that more data transfer results in higher price."""
        loader = PricingLoader()
        low_transfer_price = loader.get_cloudfront_hourly_price(
            monthly_requests=1000000,
            data_transfer_gb=10.0,
            region="us-east-1",
        )
        high_transfer_price = loader.get_cloudfront_hourly_price(
            monthly_requests=1000000,
            data_transfer_gb=1000.0,
            region="us-east-1",
        )
        assert high_transfer_price > low_transfer_price

    def test_tiered_data_transfer_pricing(self) -> None:
        """Test tiered data transfer pricing - lower per-GB rate at higher volumes."""
        loader = PricingLoader()
        # Calculate effective per-GB rates at different volume tiers

        # At 5 TB (5120 GB) - first tier only
        small_price = loader.get_cloudfront_hourly_price(
            monthly_requests=0,
            data_transfer_gb=5120.0,
            region="us-east-1",
        )
        small_per_gb = small_price / (5120.0 / 730.0)  # Hourly cost per hourly GB

        # At 100 TB (102400 GB) - multiple tiers
        large_price = loader.get_cloudfront_hourly_price(
            monthly_requests=0,
            data_transfer_gb=102400.0,
            region="us-east-1",
        )
        large_per_gb = large_price / (102400.0 / 730.0)

        # Effective per-GB rate should be lower at higher volumes
        assert large_per_gb < small_per_gb

    def test_zero_usage_zero_cost(self) -> None:
        """Test that zero usage results in zero cost."""
        loader = PricingLoader()
        price = loader.get_cloudfront_hourly_price(
            monthly_requests=0,
            data_transfer_gb=0.0,
            region="us-east-1",
        )
        assert price == pytest.approx(0.0, abs=0.0001)

    def test_pricing_in_different_regions(self) -> None:
        """Test pricing in different regions (may vary)."""
        loader = PricingLoader()
        us_east_price = loader.get_cloudfront_hourly_price(
            monthly_requests=1000000,
            data_transfer_gb=100.0,
            region="us-east-1",
        )
        eu_west_price = loader.get_cloudfront_hourly_price(
            monthly_requests=1000000,
            data_transfer_gb=100.0,
            region="eu-west-1",
        )
        # Both should be positive
        assert us_east_price > 0
        assert eu_west_price > 0

    def test_pricing_with_large_request_volume(self) -> None:
        """Test pricing calculation with very large request volumes."""
        loader = PricingLoader()
        price = loader.get_cloudfront_hourly_price(
            monthly_requests=1000000000,  # 1 billion requests/month
            data_transfer_gb=10000.0,
            region="us-east-1",
        )
        assert price > 0

    def test_pricing_consistency(self) -> None:
        """Test that pricing is consistent across multiple calls."""
        loader = PricingLoader()
        price1 = loader.get_cloudfront_hourly_price(
            monthly_requests=1000000,
            data_transfer_gb=100.0,
            region="us-east-1",
        )
        price2 = loader.get_cloudfront_hourly_price(
            monthly_requests=1000000,
            data_transfer_gb=100.0,
            region="us-east-1",
        )
        assert price1 == price2


# ========== CloudFront ARN Format Tests ==========


class TestCloudFrontARN:
    """Tests for CloudFront ARN format."""

    def test_arn_format(self) -> None:
        """Test correct ARN format for CloudFront distributions."""
        distribution = CloudFrontDistributionResource(
            id="arn:aws:cloudfront::123456789012:distribution/E1234567890ABC",
            resource_type="cloudfront",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.PENDING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            distribution_id="E1234567890ABC",
            distribution_arn="arn:aws:cloudfront::123456789012:distribution/E1234567890ABC",
            domain_name="e1234567890abc.cloudfront.net",
            origin_domain="origin.example.com",
        )

        # Verify ARN format - CloudFront ARNs have no region
        arn_parts = distribution.distribution_arn.split(":")
        assert arn_parts[0] == "arn"
        assert arn_parts[1] == "aws"
        assert arn_parts[2] == "cloudfront"
        assert arn_parts[3] == ""  # No region for CloudFront
        assert arn_parts[4] == distribution.account_id
        assert "distribution/" in arn_parts[5]

    def test_distribution_id_in_arn(self) -> None:
        """Test that distribution ID is present in ARN."""
        distribution = CloudFrontDistributionResource(
            id="arn:aws:cloudfront::123456789012:distribution/EXAMPLEID123",
            resource_type="cloudfront",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.PENDING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            distribution_id="EXAMPLEID123",
            distribution_arn="arn:aws:cloudfront::123456789012:distribution/EXAMPLEID123",
            domain_name="exampleid123.cloudfront.net",
            origin_domain="origin.example.com",
        )
        assert distribution.distribution_id in distribution.distribution_arn


# ========== CloudFront Price Class Tests ==========


class TestCloudFrontPriceClass:
    """Tests for CloudFront price class validation."""

    def test_price_class_all(self) -> None:
        """Test PriceClass_All is valid."""
        distribution = CloudFrontDistributionResource(
            id="arn:aws:cloudfront::123456789012:distribution/E1",
            resource_type="cloudfront",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.PENDING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            distribution_id="E1",
            distribution_arn="arn:aws:cloudfront::123456789012:distribution/E1",
            domain_name="e1.cloudfront.net",
            origin_domain="origin.example.com",
            price_class="PriceClass_All",
        )
        assert distribution.price_class == "PriceClass_All"

    def test_price_class_200(self) -> None:
        """Test PriceClass_200 is valid."""
        distribution = CloudFrontDistributionResource(
            id="arn:aws:cloudfront::123456789012:distribution/E2",
            resource_type="cloudfront",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.PENDING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            distribution_id="E2",
            distribution_arn="arn:aws:cloudfront::123456789012:distribution/E2",
            domain_name="e2.cloudfront.net",
            origin_domain="origin.example.com",
            price_class="PriceClass_200",
        )
        assert distribution.price_class == "PriceClass_200"

    def test_price_class_100(self) -> None:
        """Test PriceClass_100 is valid."""
        distribution = CloudFrontDistributionResource(
            id="arn:aws:cloudfront::123456789012:distribution/E3",
            resource_type="cloudfront",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.PENDING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            distribution_id="E3",
            distribution_arn="arn:aws:cloudfront::123456789012:distribution/E3",
            domain_name="e3.cloudfront.net",
            origin_domain="origin.example.com",
            price_class="PriceClass_100",
        )
        assert distribution.price_class == "PriceClass_100"


# ========== CloudFront Domain Name Tests ==========


class TestCloudFrontDomainName:
    """Tests for CloudFront domain name format."""

    def test_domain_name_format(self) -> None:
        """Test CloudFront domain name format."""
        distribution = CloudFrontDistributionResource(
            id="arn:aws:cloudfront::123456789012:distribution/E1234567890ABC",
            resource_type="cloudfront",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.PENDING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            distribution_id="E1234567890ABC",
            distribution_arn="arn:aws:cloudfront::123456789012:distribution/E1234567890ABC",
            domain_name="d1234567890abc.cloudfront.net",
            origin_domain="origin.example.com",
        )
        assert distribution.domain_name.endswith(".cloudfront.net")

    def test_custom_default_root_object(self) -> None:
        """Test custom default root object."""
        distribution = CloudFrontDistributionResource(
            id="arn:aws:cloudfront::123456789012:distribution/E1",
            resource_type="cloudfront",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.PENDING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            distribution_id="E1",
            distribution_arn="arn:aws:cloudfront::123456789012:distribution/E1",
            domain_name="e1.cloudfront.net",
            origin_domain="origin.example.com",
            default_root_object="home.html",
        )
        assert distribution.default_root_object == "home.html"

    def test_default_root_object_default(self) -> None:
        """Test default value for default root object."""
        distribution = CloudFrontDistributionResource(
            id="arn:aws:cloudfront::123456789012:distribution/E1",
            resource_type="cloudfront",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.PENDING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            distribution_id="E1",
            distribution_arn="arn:aws:cloudfront::123456789012:distribution/E1",
            domain_name="e1.cloudfront.net",
            origin_domain="origin.example.com",
        )
        assert distribution.default_root_object == "index.html"


# ========== CloudFront Usage Metrics Tests ==========


class TestCloudFrontUsageMetrics:
    """Tests for CloudFront usage metrics."""

    def test_default_monthly_requests(self) -> None:
        """Test default monthly requests value."""
        distribution = CloudFrontDistributionResource(
            id="arn:aws:cloudfront::123456789012:distribution/E1",
            resource_type="cloudfront",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.PENDING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            distribution_id="E1",
            distribution_arn="arn:aws:cloudfront::123456789012:distribution/E1",
            domain_name="e1.cloudfront.net",
            origin_domain="origin.example.com",
        )
        assert distribution.monthly_requests == 1000000

    def test_default_data_transfer(self) -> None:
        """Test default data transfer value."""
        distribution = CloudFrontDistributionResource(
            id="arn:aws:cloudfront::123456789012:distribution/E1",
            resource_type="cloudfront",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.PENDING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            distribution_id="E1",
            distribution_arn="arn:aws:cloudfront::123456789012:distribution/E1",
            domain_name="e1.cloudfront.net",
            origin_domain="origin.example.com",
        )
        assert distribution.data_transfer_gb == 100.0

    def test_zero_monthly_requests(self) -> None:
        """Test zero monthly requests."""
        distribution = CloudFrontDistributionResource(
            id="arn:aws:cloudfront::123456789012:distribution/E1",
            resource_type="cloudfront",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.PENDING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            distribution_id="E1",
            distribution_arn="arn:aws:cloudfront::123456789012:distribution/E1",
            domain_name="e1.cloudfront.net",
            origin_domain="origin.example.com",
            monthly_requests=0,
        )
        assert distribution.monthly_requests == 0

    def test_zero_data_transfer(self) -> None:
        """Test zero data transfer."""
        distribution = CloudFrontDistributionResource(
            id="arn:aws:cloudfront::123456789012:distribution/E1",
            resource_type="cloudfront",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.PENDING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            distribution_id="E1",
            distribution_arn="arn:aws:cloudfront::123456789012:distribution/E1",
            domain_name="e1.cloudfront.net",
            origin_domain="origin.example.com",
            data_transfer_gb=0.0,
        )
        assert distribution.data_transfer_gb == 0.0

    def test_large_usage_metrics(self) -> None:
        """Test large usage metrics values."""
        distribution = CloudFrontDistributionResource(
            id="arn:aws:cloudfront::123456789012:distribution/E1",
            resource_type="cloudfront",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.PENDING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            distribution_id="E1",
            distribution_arn="arn:aws:cloudfront::123456789012:distribution/E1",
            domain_name="e1.cloudfront.net",
            origin_domain="origin.example.com",
            monthly_requests=10000000000,  # 10 billion
            data_transfer_gb=100000.0,  # 100 TB
        )
        assert distribution.monthly_requests == 10000000000
        assert distribution.data_transfer_gb == 100000.0


# ========== Director CloudFront Methods Tests ==========


class TestDirectorCloudFrontMethods:
    """Tests for FluxDirector CloudFront methods."""

    def test_create_distribution(self, director: FluxDirector) -> None:
        """Test creating a CloudFront distribution."""
        resource_id = director.create_cloudfront_distribution(
            account_id="123456789012",
            region="us-east-1",
            origin_domain="origin.example.com",
            tags={"Environment": "test"},
        )

        assert resource_id.startswith("arn:aws:cloudfront:")
        assert "distribution/" in resource_id

        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, CloudFrontDistributionResource)
        assert resource.origin_domain == "origin.example.com"
        assert resource.cloudfront_state == CloudFrontState.DEPLOYING

    def test_create_distribution_with_price_class(self, director: FluxDirector) -> None:
        """Test creating a distribution with custom price class."""
        resource_id = director.create_cloudfront_distribution(
            account_id="123456789012",
            region="us-east-1",
            origin_domain="cdn.example.com",
            price_class="PriceClass_100",
        )

        resource = director.world.get_resource(resource_id)
        assert isinstance(resource, CloudFrontDistributionResource)
        assert resource.price_class == "PriceClass_100"

    def test_create_distribution_with_usage_metrics(self, director: FluxDirector) -> None:
        """Test creating a distribution with custom usage metrics."""
        resource_id = director.create_cloudfront_distribution(
            account_id="123456789012",
            region="us-east-1",
            origin_domain="static.example.com",
            monthly_requests=5000000,
            data_transfer_gb=500.0,
        )

        resource = director.world.get_resource(resource_id)
        assert isinstance(resource, CloudFrontDistributionResource)
        assert resource.monthly_requests == 5000000
        assert resource.data_transfer_gb == 500.0

    def test_disable_distribution(self, director: FluxDirector) -> None:
        """Test disabling a CloudFront distribution."""
        # Create distribution first
        resource_id = director.create_cloudfront_distribution(
            account_id="123456789012",
            region="us-east-1",
            origin_domain="origin.example.com",
        )

        # Manually set to DEPLOYED state (simulate transition)
        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, CloudFrontDistributionResource)
        resource.cloudfront_state = CloudFrontState.DEPLOYED
        resource.state = ResourceState.ACTIVE

        # Disable should succeed
        result = director.disable_cloudfront_distribution(resource_id)
        assert result is True

        # Verify state changed to DISABLING
        resource = director.world.get_resource(resource_id)
        assert isinstance(resource, CloudFrontDistributionResource)
        assert resource.cloudfront_state == CloudFrontState.DISABLING

    def test_disable_non_deployed_distribution(self, director: FluxDirector) -> None:
        """Test that disabling a non-DEPLOYED distribution fails."""
        resource_id = director.create_cloudfront_distribution(
            account_id="123456789012",
            region="us-east-1",
            origin_domain="origin.example.com",
        )

        # Distribution is in DEPLOYING state, disable should fail
        result = director.disable_cloudfront_distribution(resource_id)
        assert result is False

    def test_disable_non_existent_distribution(self, director: FluxDirector) -> None:
        """Test disabling a non-existent distribution returns False."""
        result = director.disable_cloudfront_distribution(
            "arn:aws:cloudfront::123:distribution/ENOTEXIST"
        )
        assert result is False

    def test_delete_distribution(self, director: FluxDirector) -> None:
        """Test deleting a CloudFront distribution."""
        # Create distribution
        resource_id = director.create_cloudfront_distribution(
            account_id="123456789012",
            region="us-east-1",
            origin_domain="origin.example.com",
        )

        # Set to DISABLED state (required for deletion)
        resource = director.world.get_resource(resource_id)
        assert isinstance(resource, CloudFrontDistributionResource)
        resource.cloudfront_state = CloudFrontState.DISABLED
        resource.enabled = False

        # Delete should succeed
        result = director.delete_cloudfront_distribution(resource_id)
        assert result is True

        # Verify state changed to DELETING
        resource = director.world.get_resource(resource_id)
        assert isinstance(resource, CloudFrontDistributionResource)
        assert resource.cloudfront_state == CloudFrontState.DELETING

    def test_delete_non_disabled_distribution(self, director: FluxDirector) -> None:
        """Test that deleting a non-DISABLED distribution fails."""
        resource_id = director.create_cloudfront_distribution(
            account_id="123456789012",
            region="us-east-1",
            origin_domain="origin.example.com",
        )

        # Set to DEPLOYED (not DISABLED)
        resource = director.world.get_resource(resource_id)
        assert isinstance(resource, CloudFrontDistributionResource)
        resource.cloudfront_state = CloudFrontState.DEPLOYED

        # Delete should fail
        result = director.delete_cloudfront_distribution(resource_id)
        assert result is False

    def test_delete_non_existent_distribution(self, director: FluxDirector) -> None:
        """Test deleting a non-existent distribution returns False."""
        result = director.delete_cloudfront_distribution(
            "arn:aws:cloudfront::123:distribution/ENOTEXIST"
        )
        assert result is False


# ========== CloudFront Full Lifecycle Tests ==========


class TestCloudFrontLifecycle:
    """Tests for CloudFront full lifecycle operations."""

    def test_create_to_deployed(self, director: FluxDirector) -> None:
        """Test distribution creation leads to DEPLOYING state."""
        resource_id = director.create_cloudfront_distribution(
            account_id="123456789012",
            region="us-east-1",
            origin_domain="origin.example.com",
        )

        resource = director.world.get_resource(resource_id)
        assert isinstance(resource, CloudFrontDistributionResource)
        assert resource.cloudfront_state == CloudFrontState.DEPLOYING
        assert len(resource.state_transitions) >= 1
        assert resource.state_transitions[0].state == CloudFrontState.DEPLOYING

    def test_state_transition_history(self, director: FluxDirector) -> None:
        """Test that state transitions are recorded."""
        resource_id = director.create_cloudfront_distribution(
            account_id="123456789012",
            region="us-east-1",
            origin_domain="origin.example.com",
        )

        resource = director.world.get_resource(resource_id)
        assert isinstance(resource, CloudFrontDistributionResource)

        # Should have at least one transition
        assert len(resource.state_transitions) >= 1

        # First transition should be to DEPLOYING
        first_transition = resource.state_transitions[0]
        assert first_transition.state == CloudFrontState.DEPLOYING
        assert first_transition.timestamp is not None


# ========== CloudFront Selector Tests ==========


class TestCloudFrontSelector:
    """Tests for CloudFront resource selection."""

    def test_select_by_distribution_id(self, world_state: WorldState) -> None:
        """Test selecting CloudFront distributions by distribution ID."""
        dist1 = CloudFrontDistributionResource(
            id="arn:aws:cloudfront::123456789012:distribution/E1111",
            resource_type="cloudfront",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            distribution_id="E1111",
            distribution_arn="arn:aws:cloudfront::123456789012:distribution/E1111",
            domain_name="e1111.cloudfront.net",
            origin_domain="origin1.example.com",
            cloudfront_state=CloudFrontState.DEPLOYED,
        )

        dist2 = CloudFrontDistributionResource(
            id="arn:aws:cloudfront::123456789012:distribution/E2222",
            resource_type="cloudfront",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            distribution_id="E2222",
            distribution_arn="arn:aws:cloudfront::123456789012:distribution/E2222",
            domain_name="e2222.cloudfront.net",
            origin_domain="origin2.example.com",
            cloudfront_state=CloudFrontState.DEPLOYED,
        )

        world_state.add_resource(dist1)
        world_state.add_resource(dist2)

        selected = select_resources(world_state, "distribution_id=E1111", 10)
        assert len(selected) == 1
        assert isinstance(selected[0], CloudFrontDistributionResource)
        assert selected[0].distribution_id == "E1111"

    def test_select_by_origin_domain(self, world_state: WorldState) -> None:
        """Test selecting distributions by origin domain."""
        dist1 = CloudFrontDistributionResource(
            id="arn:aws:cloudfront::123456789012:distribution/E1",
            resource_type="cloudfront",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            distribution_id="E1",
            distribution_arn="arn:aws:cloudfront::123456789012:distribution/E1",
            domain_name="e1.cloudfront.net",
            origin_domain="s3.amazonaws.com",
            cloudfront_state=CloudFrontState.DEPLOYED,
        )

        dist2 = CloudFrontDistributionResource(
            id="arn:aws:cloudfront::123456789012:distribution/E2",
            resource_type="cloudfront",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            distribution_id="E2",
            distribution_arn="arn:aws:cloudfront::123456789012:distribution/E2",
            domain_name="e2.cloudfront.net",
            origin_domain="alb.amazonaws.com",
            cloudfront_state=CloudFrontState.DEPLOYED,
        )

        world_state.add_resource(dist1)
        world_state.add_resource(dist2)

        selected = select_resources(world_state, "origin_domain=s3.amazonaws.com", 10)
        assert len(selected) == 1
        assert isinstance(selected[0], CloudFrontDistributionResource)
        assert selected[0].origin_domain == "s3.amazonaws.com"

    def test_select_by_price_class(self, world_state: WorldState) -> None:
        """Test selecting distributions by price class."""
        dist1 = CloudFrontDistributionResource(
            id="arn:aws:cloudfront::123456789012:distribution/E1",
            resource_type="cloudfront",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            distribution_id="E1",
            distribution_arn="arn:aws:cloudfront::123456789012:distribution/E1",
            domain_name="e1.cloudfront.net",
            origin_domain="origin.example.com",
            price_class="PriceClass_All",
            cloudfront_state=CloudFrontState.DEPLOYED,
        )

        dist2 = CloudFrontDistributionResource(
            id="arn:aws:cloudfront::123456789012:distribution/E2",
            resource_type="cloudfront",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            distribution_id="E2",
            distribution_arn="arn:aws:cloudfront::123456789012:distribution/E2",
            domain_name="e2.cloudfront.net",
            origin_domain="origin.example.com",
            price_class="PriceClass_100",
            cloudfront_state=CloudFrontState.DEPLOYED,
        )

        world_state.add_resource(dist1)
        world_state.add_resource(dist2)

        selected = select_resources(world_state, "price_class=PriceClass_100", 10)
        assert len(selected) == 1
        assert isinstance(selected[0], CloudFrontDistributionResource)
        assert selected[0].price_class == "PriceClass_100"

    def test_select_by_enabled(self, world_state: WorldState) -> None:
        """Test selecting distributions by enabled status."""
        dist1 = CloudFrontDistributionResource(
            id="arn:aws:cloudfront::123456789012:distribution/E1",
            resource_type="cloudfront",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            distribution_id="E1",
            distribution_arn="arn:aws:cloudfront::123456789012:distribution/E1",
            domain_name="e1.cloudfront.net",
            origin_domain="origin.example.com",
            enabled=True,
            cloudfront_state=CloudFrontState.DEPLOYED,
        )

        dist2 = CloudFrontDistributionResource(
            id="arn:aws:cloudfront::123456789012:distribution/E2",
            resource_type="cloudfront",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            distribution_id="E2",
            distribution_arn="arn:aws:cloudfront::123456789012:distribution/E2",
            domain_name="e2.cloudfront.net",
            origin_domain="origin.example.com",
            enabled=False,
            cloudfront_state=CloudFrontState.DISABLED,
        )

        world_state.add_resource(dist1)
        world_state.add_resource(dist2)

        selected = select_resources(world_state, "enabled=false", 10)
        assert len(selected) == 1
        assert isinstance(selected[0], CloudFrontDistributionResource)
        assert selected[0].enabled is False

    def test_select_by_cloudfront_state(self, world_state: WorldState) -> None:
        """Test selecting distributions by CloudFront state."""
        dist1 = CloudFrontDistributionResource(
            id="arn:aws:cloudfront::123456789012:distribution/E1",
            resource_type="cloudfront",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            distribution_id="E1",
            distribution_arn="arn:aws:cloudfront::123456789012:distribution/E1",
            domain_name="e1.cloudfront.net",
            origin_domain="origin.example.com",
            cloudfront_state=CloudFrontState.DEPLOYED,
        )

        dist2 = CloudFrontDistributionResource(
            id="arn:aws:cloudfront::123456789012:distribution/E2",
            resource_type="cloudfront",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.PENDING,
            created_at=datetime.now(),
            distribution_id="E2",
            distribution_arn="arn:aws:cloudfront::123456789012:distribution/E2",
            domain_name="e2.cloudfront.net",
            origin_domain="origin.example.com",
            cloudfront_state=CloudFrontState.DEPLOYING,
        )

        world_state.add_resource(dist1)
        world_state.add_resource(dist2)

        selected = select_resources(world_state, "cloudfront_state=Deployed", 10)
        assert len(selected) == 1
        assert isinstance(selected[0], CloudFrontDistributionResource)
        assert selected[0].cloudfront_state == CloudFrontState.DEPLOYED

    def test_select_by_resource_type(self, world_state: WorldState) -> None:
        """Test selecting resources by type (cloudfront)."""
        dist = CloudFrontDistributionResource(
            id="arn:aws:cloudfront::123456789012:distribution/E1",
            resource_type="cloudfront",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            distribution_id="E1",
            distribution_arn="arn:aws:cloudfront::123456789012:distribution/E1",
            domain_name="e1.cloudfront.net",
            origin_domain="origin.example.com",
            cloudfront_state=CloudFrontState.DEPLOYED,
        )
        world_state.add_resource(dist)

        selected = select_resources(world_state, "resource_type=cloudfront", 10)
        assert len(selected) == 1
        assert selected[0].resource_type == "cloudfront"

    def test_select_by_tag(self, world_state: WorldState) -> None:
        """Test selecting distributions by tag."""
        dist1 = CloudFrontDistributionResource(
            id="arn:aws:cloudfront::123456789012:distribution/E1",
            resource_type="cloudfront",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            distribution_id="E1",
            distribution_arn="arn:aws:cloudfront::123456789012:distribution/E1",
            domain_name="e1.cloudfront.net",
            origin_domain="origin.example.com",
            cloudfront_state=CloudFrontState.DEPLOYED,
            tags={"Environment": "production"},
        )

        dist2 = CloudFrontDistributionResource(
            id="arn:aws:cloudfront::123456789012:distribution/E2",
            resource_type="cloudfront",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            distribution_id="E2",
            distribution_arn="arn:aws:cloudfront::123456789012:distribution/E2",
            domain_name="e2.cloudfront.net",
            origin_domain="origin.example.com",
            cloudfront_state=CloudFrontState.DEPLOYED,
            tags={"Environment": "staging"},
        )

        world_state.add_resource(dist1)
        world_state.add_resource(dist2)

        selected = select_resources(world_state, "tag:Environment=production", 10)
        assert len(selected) == 1
        assert selected[0].tags["Environment"] == "production"


# ========== CloudFront Observer Tests ==========


class TestCloudFrontObservers:
    """Tests for CloudFront support in observers."""

    def test_cur_cloudfront_row(
        self,
        tmp_path: Path,
        world_state: WorldState,
        pricing_loader: PricingLoader,
        sample_scenario: ScenarioConfig,
    ) -> None:
        """Test CUR2 observer generates CloudFront line items."""
        dist = CloudFrontDistributionResource(
            id="arn:aws:cloudfront::123456789012:distribution/E1234",
            resource_type="cloudfront",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 0, 0, 0),
            distribution_id="E1234",
            distribution_arn="arn:aws:cloudfront::123456789012:distribution/E1234",
            domain_name="e1234.cloudfront.net",
            origin_domain="origin.example.com",
            cloudfront_state=CloudFrontState.DEPLOYED,
            enabled=True,
        )

        world_state.add_resource(dist)

        timestamp = datetime(2024, 1, 15, 1, 0, 0)
        ledger = IntervalLedger()
        ledger.record_change(dist, timestamp)
        ledger.close_all(timestamp + timedelta(hours=1))

        observer = CUR2Observer(
            output_dir=tmp_path,
            world_state=world_state,
            pricing_loader=pricing_loader,
            interval_ledger=ledger,
            scenario=sample_scenario,
        )
        observer.finalize()

        table = read_cur2_table(tmp_path)
        # CloudFront decomposes into 2 line items (Requests + DataTransfer-Out, P4-B).
        assert table.num_rows == 2
        resource_ids = table.column("line_item_resource_id").to_pylist()
        assert resource_ids == [dist.id, dist.id]
        costs = table.column("line_item_unblended_cost").to_pylist()
        assert sum(costs) > 0
        usage = dict(
            zip(
                table.column("line_item_usage_type").to_pylist(),
                table.column("line_item_usage_amount").to_pylist(),
                strict=True,
            )
        )
        # Data transfer is an hourly-equivalent quantity, not the monthly total
        # repeated on every row.
        assert usage["US-DataTransfer-Out-Bytes"] == pytest.approx(100.0 / 730.0)

    def test_cur_disabled_distribution_not_billed(
        self,
        tmp_path: Path,
        world_state: WorldState,
        pricing_loader: PricingLoader,
        sample_scenario: ScenarioConfig,
    ) -> None:
        """Test that disabled CloudFront distributions are not billed."""
        dist = CloudFrontDistributionResource(
            id="arn:aws:cloudfront::123456789012:distribution/E1234",
            resource_type="cloudfront",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 0, 0, 0),
            distribution_id="E1234",
            distribution_arn="arn:aws:cloudfront::123456789012:distribution/E1234",
            domain_name="e1234.cloudfront.net",
            origin_domain="origin.example.com",
            cloudfront_state=CloudFrontState.DISABLED,  # Not billable
            enabled=False,
        )

        world_state.add_resource(dist)

        timestamp = datetime(2024, 1, 15, 1, 0, 0)
        ledger = IntervalLedger()
        ledger.record_change(dist, timestamp)
        ledger.close_all(timestamp + timedelta(hours=1))

        observer = CUR2Observer(
            output_dir=tmp_path,
            world_state=world_state,
            pricing_loader=pricing_loader,
            interval_ledger=ledger,
            scenario=sample_scenario,
        )
        observer.finalize()

        # Disabled distributions are not billable, so no CUR rows are emitted.
        table = read_cur2_table(tmp_path)
        assert table.num_rows == 0

    def test_ground_truth_cloudfront_cost(
        self, tmp_path: Path, world_state: WorldState, pricing_loader: PricingLoader
    ) -> None:
        """Test GroundTruth observer tracks CloudFront cost changes."""
        observer = GroundTruthObserver(
            output_dir=tmp_path, world_state=world_state, pricing_loader=pricing_loader
        )

        dist = CloudFrontDistributionResource(
            id="arn:aws:cloudfront::123456789012:distribution/E1234",
            resource_type="cloudfront",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            distribution_id="E1234",
            distribution_arn="arn:aws:cloudfront::123456789012:distribution/E1234",
            domain_name="e1234.cloudfront.net",
            origin_domain="origin.example.com",
            cloudfront_state=CloudFrontState.DEPLOYED,
        )

        world_state.add_resource(dist)

        # Trigger state change
        timestamp = datetime(2024, 1, 15, 12, 0, 0)
        observer.on_state_change(dist, ResourceState.PENDING, ResourceState.ACTIVE, timestamp)
        observer.finalize()

        # Check ground truth file
        gt_dir = tmp_path / "ground_truth"
        assert gt_dir.exists()
        gt_files = list(gt_dir.glob("*.jsonl"))
        assert len(gt_files) == 1


# ========== CloudFront Scripted Event Tests ==========


class TestCloudFrontScriptedEvents:
    """Tests for CloudFront scripted events in scenarios."""

    def test_create_distributions_event(self, tmp_path: Path) -> None:
        """Test create_cloudfront_distributions scripted event."""
        scenario_data = {
            "seed": 42,
            "company": "test-company",
            "simulation": {
                "start_date": "2024-01-15T00:00:00Z",
                "duration_hours": 2,
                "accounts": [
                    {"id": "123456789012", "name": "test-account", "regions": ["us-east-1"]}
                ],
            },
            "scripted_events": [
                {
                    "hour": 0,
                    "action": "create_cloudfront_distributions",
                    "count": 3,
                    "origin_domain": "s3.amazonaws.com",
                    "price_class": "PriceClass_100",
                    "tags": {"Environment": "test"},
                }
            ],
        }
        scenario = ScenarioConfig.model_validate(scenario_data)
        director = FluxDirector(scenario=scenario, output_dir=tmp_path)

        # Run simulation
        director.run()

        # Check that 3 CloudFront distributions were created
        cf_resources = [
            r
            for r in director.world.resources.values()
            if isinstance(r, CloudFrontDistributionResource)
        ]
        assert len(cf_resources) == 3

        # Verify all have the correct price class
        for dist in cf_resources:
            assert dist.price_class == "PriceClass_100"
            assert dist.origin_domain == "s3.amazonaws.com"

    def test_disable_distributions_event(self, tmp_path: Path) -> None:
        """Test disable_cloudfront_distributions scripted event."""
        scenario_data = {
            "seed": 42,
            "company": "test-company",
            "simulation": {
                "start_date": "2024-01-15T00:00:00Z",
                "duration_hours": 5,
                "accounts": [
                    {"id": "123456789012", "name": "test-account", "regions": ["us-east-1"]}
                ],
            },
            "scripted_events": [
                {
                    "hour": 0,
                    "action": "create_cloudfront_distributions",
                    "count": 2,
                    "origin_domain": "origin.example.com",
                },
                {
                    "hour": 4,
                    "action": "disable_cloudfront_distributions",
                    "count": 1,
                    "selector": "resource_type=cloudfront",
                },
            ],
        }
        scenario = ScenarioConfig.model_validate(scenario_data)
        director = FluxDirector(scenario=scenario, output_dir=tmp_path)

        director.run()

        # Check that distributions exist
        cf_resources = [
            r
            for r in director.world.resources.values()
            if isinstance(r, CloudFrontDistributionResource)
        ]
        assert len(cf_resources) == 2

    def test_delete_distributions_event(self, tmp_path: Path) -> None:
        """Test delete_cloudfront_distributions scripted event."""
        scenario_data = {
            "seed": 42,
            "company": "test-company",
            "simulation": {
                "start_date": "2024-01-15T00:00:00Z",
                "duration_hours": 6,
                "accounts": [
                    {"id": "123456789012", "name": "test-account", "regions": ["us-east-1"]}
                ],
            },
            "scripted_events": [
                {
                    "hour": 0,
                    "action": "create_cloudfront_distributions",
                    "count": 2,
                    "origin_domain": "cdn.example.com",
                },
                {
                    "hour": 5,
                    "action": "delete_cloudfront_distributions",
                    "count": 1,
                    "selector": "resource_type=cloudfront",
                },
            ],
        }
        scenario = ScenarioConfig.model_validate(scenario_data)
        director = FluxDirector(scenario=scenario, output_dir=tmp_path)

        director.run()

        # Check that distributions exist
        cf_resources = [
            r
            for r in director.world.resources.values()
            if isinstance(r, CloudFrontDistributionResource)
        ]
        assert len(cf_resources) == 2


# ========== CloudFront HTTP Version Tests ==========


class TestCloudFrontHttpVersion:
    """Tests for CloudFront HTTP version settings."""

    def test_default_http_version(self) -> None:
        """Test default HTTP version is http2."""
        dist = CloudFrontDistributionResource(
            id="arn:aws:cloudfront::123456789012:distribution/E1",
            resource_type="cloudfront",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.PENDING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            distribution_id="E1",
            distribution_arn="arn:aws:cloudfront::123456789012:distribution/E1",
            domain_name="e1.cloudfront.net",
            origin_domain="origin.example.com",
        )
        assert dist.http_version == "http2"

    def test_http1_1_version(self) -> None:
        """Test HTTP 1.1 version."""
        dist = CloudFrontDistributionResource(
            id="arn:aws:cloudfront::123456789012:distribution/E1",
            resource_type="cloudfront",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.PENDING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            distribution_id="E1",
            distribution_arn="arn:aws:cloudfront::123456789012:distribution/E1",
            domain_name="e1.cloudfront.net",
            origin_domain="origin.example.com",
            http_version="http1.1",
        )
        assert dist.http_version == "http1.1"

    def test_http2and3_version(self) -> None:
        """Test HTTP/2 and HTTP/3 version."""
        dist = CloudFrontDistributionResource(
            id="arn:aws:cloudfront::123456789012:distribution/E1",
            resource_type="cloudfront",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.PENDING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            distribution_id="E1",
            distribution_arn="arn:aws:cloudfront::123456789012:distribution/E1",
            domain_name="e1.cloudfront.net",
            origin_domain="origin.example.com",
            http_version="http2and3",
        )
        assert dist.http_version == "http2and3"

    def test_http3_version(self) -> None:
        """Test HTTP/3 only version."""
        dist = CloudFrontDistributionResource(
            id="arn:aws:cloudfront::123456789012:distribution/E1",
            resource_type="cloudfront",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.PENDING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            distribution_id="E1",
            distribution_arn="arn:aws:cloudfront::123456789012:distribution/E1",
            domain_name="e1.cloudfront.net",
            origin_domain="origin.example.com",
            http_version="http3",
        )
        assert dist.http_version == "http3"


# ========== CloudFront Edge Case Tests ==========


class TestCloudFrontEdgeCases:
    """Tests for CloudFront edge cases."""

    def test_distribution_with_empty_tags(self) -> None:
        """Test creating a distribution with empty tags."""
        dist = CloudFrontDistributionResource(
            id="arn:aws:cloudfront::123456789012:distribution/E1",
            resource_type="cloudfront",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.PENDING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            distribution_id="E1",
            distribution_arn="arn:aws:cloudfront::123456789012:distribution/E1",
            domain_name="e1.cloudfront.net",
            origin_domain="origin.example.com",
            tags={},
        )
        assert dist.tags == {}

    def test_distribution_with_many_tags(self) -> None:
        """Test creating a distribution with many tags."""
        tags = {f"Key{i}": f"Value{i}" for i in range(50)}
        dist = CloudFrontDistributionResource(
            id="arn:aws:cloudfront::123456789012:distribution/E1",
            resource_type="cloudfront",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.PENDING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            distribution_id="E1",
            distribution_arn="arn:aws:cloudfront::123456789012:distribution/E1",
            domain_name="e1.cloudfront.net",
            origin_domain="origin.example.com",
            tags=tags,
        )
        assert len(dist.tags) == 50

    def test_distribution_with_special_characters_in_origin(self) -> None:
        """Test distribution with special characters in origin domain."""
        dist = CloudFrontDistributionResource(
            id="arn:aws:cloudfront::123456789012:distribution/E1",
            resource_type="cloudfront",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.PENDING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            distribution_id="E1",
            distribution_arn="arn:aws:cloudfront::123456789012:distribution/E1",
            domain_name="e1.cloudfront.net",
            origin_domain="my-bucket.s3.us-east-1.amazonaws.com",
        )
        assert "." in dist.origin_domain
        assert "-" in dist.origin_domain

    def test_distribution_state_after_multiple_transitions(self) -> None:
        """Test distribution state after multiple state transitions."""
        dist = CloudFrontDistributionResource(
            id="arn:aws:cloudfront::123456789012:distribution/E1",
            resource_type="cloudfront",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.PENDING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            distribution_id="E1",
            distribution_arn="arn:aws:cloudfront::123456789012:distribution/E1",
            domain_name="e1.cloudfront.net",
            origin_domain="origin.example.com",
        )

        # Simulate full lifecycle
        transitions = [
            (CloudFrontState.DEPLOYING, datetime(2024, 1, 15, 10, 0, 0)),
            (CloudFrontState.DEPLOYED, datetime(2024, 1, 15, 10, 5, 0)),
            (CloudFrontState.DISABLING, datetime(2024, 1, 15, 11, 0, 0)),
            (CloudFrontState.DISABLED, datetime(2024, 1, 15, 11, 5, 0)),
            (CloudFrontState.DELETING, datetime(2024, 1, 15, 12, 0, 0)),
            (CloudFrontState.DELETED, datetime(2024, 1, 15, 12, 5, 0)),
        ]

        for state, timestamp in transitions:
            dist.state_transitions.append(
                CloudFrontStateTransition(state=state, timestamp=timestamp)
            )
            dist.cloudfront_state = state

        assert len(dist.state_transitions) == 6
        assert dist.cloudfront_state == CloudFrontState.DELETED
        assert dist.state_transitions[-1].state == CloudFrontState.DELETED


class TestCloudFrontPriceDecomposition:
    """Tests for CloudFront price decomposition into structured LineItems."""

    def test_price_cloudfront_returns_two_line_items(self, pricing_loader: PricingLoader) -> None:
        from curgen.pricing import LineItem

        items = pricing_loader.price_cloudfront(
            monthly_requests=1_000_000, data_transfer_gb=500.0, region="us-east-1"
        )

        assert len(items) == 2
        for item in items:
            assert isinstance(item, LineItem)
            assert item.cost == item.quantity * item.rate

        requests = items[0]
        assert requests.usage_type == "US-Requests-Tier2-HTTPS"
        assert requests.operation == "GET"
        assert requests.unit == "Requests"
        assert float(requests.cost) > 0

        transfer = items[1]
        assert transfer.usage_type == "US-DataTransfer-Out-Bytes"
        assert transfer.operation == "GET"
        assert transfer.unit == "GB"
        assert float(transfer.quantity) == 500.0 / 730.0
        assert float(transfer.cost) > 0

    def test_price_cloudfront_zero_data_transfer(self, pricing_loader: PricingLoader) -> None:
        items = pricing_loader.price_cloudfront(
            monthly_requests=0, data_transfer_gb=0.0, region="us-east-1"
        )

        assert len(items) == 2
        assert float(items[0].cost) == 0.0
        assert float(items[1].quantity) == 0.0
        assert float(items[1].cost) == 0.0

    def test_price_cloudfront_matches_summing_wrapper(self, pricing_loader: PricingLoader) -> None:
        from curgen.pricing import sum_line_items

        cases = [
            (0, 0.0),
            (1_000_000, 500.0),
            (50_000_000, 15000.0),
        ]
        for monthly_requests, data_transfer_gb in cases:
            items = pricing_loader.price_cloudfront(
                monthly_requests=monthly_requests,
                data_transfer_gb=data_transfer_gb,
                region="us-east-1",
            )
            wrapper_price = pricing_loader.get_cloudfront_hourly_price(
                monthly_requests=monthly_requests,
                data_transfer_gb=data_transfer_gb,
                region="us-east-1",
            )
            assert abs(sum_line_items(items) - wrapper_price) < 1e-9
