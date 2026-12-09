"""Tests for CloudWatch Logs support in CURGen.

This module contains comprehensive tests for CloudWatch Logs models, director operations,
pricing calculations, and CUR row generation.
"""

from datetime import datetime
from pathlib import Path

import pytest

from curgen.billing_interval import IntervalLedger
from curgen.cur2_files import cur2_parquet_files, read_cur2_table
from curgen.director import FluxDirector
from curgen.models import (
    CloudWatchLogsResource,
    CloudWatchLogsState,
    CloudWatchLogsStateTransition,
    ResourceState,
)
from curgen.observers.cur2 import CUR2Observer
from curgen.observers.ground_truth import GroundTruthObserver
from curgen.pricing import PricingLoader
from curgen.scenario import ScenarioConfig
from curgen.selector import select_resources
from curgen.world import WorldState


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


class TestCloudWatchLogsState:
    """Tests for CloudWatchLogsState enum."""

    def test_creating_state(self) -> None:
        """Test CREATING state value."""
        assert CloudWatchLogsState.CREATING.value == "creating"

    def test_active_state(self) -> None:
        """Test ACTIVE state value."""
        assert CloudWatchLogsState.ACTIVE.value == "active"

    def test_deleting_state(self) -> None:
        """Test DELETING state value."""
        assert CloudWatchLogsState.DELETING.value == "deleting"

    def test_deleted_state(self) -> None:
        """Test DELETED state value."""
        assert CloudWatchLogsState.DELETED.value == "deleted"

    def test_all_states_present(self) -> None:
        """Test all expected states are present."""
        expected_states = {"creating", "active", "deleting", "deleted"}
        actual_states = {state.value for state in CloudWatchLogsState}
        assert actual_states == expected_states


class TestCloudWatchLogsStateTransition:
    """Tests for CloudWatchLogsStateTransition model."""

    def test_create_state_transition(self) -> None:
        """Test creating a state transition."""
        timestamp = datetime(2024, 1, 15, 10, 0, 0)
        transition = CloudWatchLogsStateTransition(
            state=CloudWatchLogsState.CREATING,
            timestamp=timestamp,
        )
        assert transition.state == CloudWatchLogsState.CREATING
        assert transition.timestamp == timestamp

    def test_transition_to_active(self) -> None:
        """Test transition to ACTIVE state."""
        timestamp = datetime(2024, 1, 15, 10, 0, 5)
        transition = CloudWatchLogsStateTransition(
            state=CloudWatchLogsState.ACTIVE,
            timestamp=timestamp,
        )
        assert transition.state == CloudWatchLogsState.ACTIVE

    def test_transition_to_deleting(self) -> None:
        """Test transition to DELETING state."""
        timestamp = datetime(2024, 1, 15, 12, 0, 0)
        transition = CloudWatchLogsStateTransition(
            state=CloudWatchLogsState.DELETING,
            timestamp=timestamp,
        )
        assert transition.state == CloudWatchLogsState.DELETING
        assert transition.timestamp == timestamp

    def test_transition_to_deleted(self) -> None:
        """Test transition to DELETED state."""
        timestamp = datetime(2024, 1, 15, 12, 0, 5)
        transition = CloudWatchLogsStateTransition(
            state=CloudWatchLogsState.DELETED,
            timestamp=timestamp,
        )
        assert transition.state == CloudWatchLogsState.DELETED


class TestCloudWatchLogsResource:
    """Tests for CloudWatchLogsResource model."""

    def test_create_basic_log_group(self) -> None:
        """Test creating a basic CloudWatch Logs log group."""
        log_group = CloudWatchLogsResource(
            id="arn:aws:logs:us-east-1:123456789012:log-group:/curgen/test-group",
            resource_type="cloudwatchlogs",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.CREATING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            log_group_name="/curgen/test-group",
            log_group_arn="arn:aws:logs:us-east-1:123456789012:log-group:/curgen/test-group",
        )
        assert log_group.log_group_name == "/curgen/test-group"
        assert log_group.logs_state == CloudWatchLogsState.CREATING
        assert log_group.retention_days is None
        assert log_group.kms_key_id is None
        assert log_group.stored_bytes == 0
        assert log_group.ingested_bytes_per_month == 0

    def test_create_log_group_with_retention(self) -> None:
        """Test creating a log group with retention policy."""
        log_group = CloudWatchLogsResource(
            id="arn:aws:logs:us-east-1:123456789012:log-group:/curgen/retention-test",
            resource_type="cloudwatchlogs",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.CREATING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            log_group_name="/curgen/retention-test",
            log_group_arn="arn:aws:logs:us-east-1:123456789012:log-group:/curgen/retention-test",
            retention_days=30,
        )
        assert log_group.retention_days == 30

    def test_create_log_group_with_kms(self) -> None:
        """Test creating a log group with KMS encryption."""
        log_group = CloudWatchLogsResource(
            id="arn:aws:logs:us-east-1:123456789012:log-group:/curgen/kms-test",
            resource_type="cloudwatchlogs",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.CREATING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            log_group_name="/curgen/kms-test",
            log_group_arn="arn:aws:logs:us-east-1:123456789012:log-group:/curgen/kms-test",
            kms_key_id="arn:aws:kms:us-east-1:123456789012:key/12345678-1234-1234-1234-123456789012",
        )
        assert log_group.kms_key_id is not None
        assert "kms" in log_group.kms_key_id

    def test_create_log_group_with_storage(self) -> None:
        """Test creating a log group with storage metrics."""
        log_group = CloudWatchLogsResource(
            id="arn:aws:logs:us-east-1:123456789012:log-group:/curgen/storage-test",
            resource_type="cloudwatchlogs",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.CREATING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            log_group_name="/curgen/storage-test",
            log_group_arn="arn:aws:logs:us-east-1:123456789012:log-group:/curgen/storage-test",
            stored_bytes=1024 * 1024 * 1024,  # 1 GB
            ingested_bytes_per_month=1024 * 1024 * 100,  # 100 MB/month
        )
        assert log_group.stored_bytes == 1024 * 1024 * 1024
        assert log_group.ingested_bytes_per_month == 1024 * 1024 * 100

    def test_log_group_with_tags(self) -> None:
        """Test creating a log group with tags."""
        log_group = CloudWatchLogsResource(
            id="arn:aws:logs:us-east-1:123456789012:log-group:/curgen/tagged",
            resource_type="cloudwatchlogs",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.CREATING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            log_group_name="/curgen/tagged",
            log_group_arn="arn:aws:logs:us-east-1:123456789012:log-group:/curgen/tagged",
            tags={"Environment": "production", "Application": "web-server"},
        )
        assert log_group.tags["Environment"] == "production"
        assert log_group.tags["Application"] == "web-server"

    def test_state_transitions_list(self) -> None:
        """Test adding state transitions to a log group."""
        log_group = CloudWatchLogsResource(
            id="arn:aws:logs:us-east-1:123456789012:log-group:/curgen/transitions",
            resource_type="cloudwatchlogs",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.CREATING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            log_group_name="/curgen/transitions",
            log_group_arn="arn:aws:logs:us-east-1:123456789012:log-group:/curgen/transitions",
        )

        # Add initial transition
        log_group.state_transitions.append(
            CloudWatchLogsStateTransition(
                state=CloudWatchLogsState.CREATING,
                timestamp=datetime(2024, 1, 15, 10, 0, 0),
            )
        )

        # Add active transition
        log_group.state_transitions.append(
            CloudWatchLogsStateTransition(
                state=CloudWatchLogsState.ACTIVE,
                timestamp=datetime(2024, 1, 15, 10, 0, 3),
            )
        )

        assert len(log_group.state_transitions) == 2
        assert log_group.state_transitions[0].state == CloudWatchLogsState.CREATING
        assert log_group.state_transitions[1].state == CloudWatchLogsState.ACTIVE

    def test_valid_retention_days(self) -> None:
        """Test various valid retention day values."""
        valid_retention_values = [
            1,
            3,
            5,
            7,
            14,
            30,
            60,
            90,
            120,
            150,
            180,
            365,
            400,
            545,
            731,
            1827,
            3653,
        ]

        for retention in valid_retention_values:
            log_group = CloudWatchLogsResource(
                id=f"arn:aws:logs:us-east-1:123456789012:log-group:/test/{retention}",
                resource_type="cloudwatchlogs",
                account_id="123456789012",
                region="us-east-1",
                state=ResourceState.ACTIVE,
                created_at=datetime(2024, 1, 15, 10, 0, 0),
                log_group_name=f"/test/{retention}",
                log_group_arn=f"arn:aws:logs:us-east-1:123456789012:log-group:/test/{retention}",
                retention_days=retention,
            )
            assert log_group.retention_days == retention

    def test_default_resource_type(self) -> None:
        """Test default resource type is cloudwatchlogs."""
        log_group = CloudWatchLogsResource(
            id="arn:aws:logs:us-east-1:123456789012:log-group:/test",
            resource_type="cloudwatchlogs",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            log_group_name="/test",
            log_group_arn="arn:aws:logs:us-east-1:123456789012:log-group:/test",
        )
        assert log_group.resource_type == "cloudwatchlogs"

    def test_log_group_with_all_fields(self) -> None:
        """Test creating a log group with all optional fields populated."""
        log_group = CloudWatchLogsResource(
            id="arn:aws:logs:us-east-1:123456789012:log-group:/curgen/full",
            resource_type="cloudwatchlogs",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            log_group_name="/curgen/full",
            log_group_arn="arn:aws:logs:us-east-1:123456789012:log-group:/curgen/full",
            retention_days=90,
            kms_key_id="arn:aws:kms:us-east-1:123456789012:key/test-key",
            stored_bytes=5 * 1024**3,  # 5 GB
            ingested_bytes_per_month=500 * 1024**2,  # 500 MB/month
            logs_state=CloudWatchLogsState.ACTIVE,
            tags={"Team": "platform", "Cost-Center": "engineering"},
        )
        assert log_group.retention_days == 90
        assert log_group.kms_key_id is not None
        assert log_group.stored_bytes == 5 * 1024**3
        assert log_group.ingested_bytes_per_month == 500 * 1024**2
        assert log_group.logs_state == CloudWatchLogsState.ACTIVE
        assert len(log_group.tags) == 2


class TestCloudWatchLogsPricing:
    """Tests for CloudWatch Logs pricing calculations."""

    def test_storage_only_pricing(self) -> None:
        """Test pricing with only storage (no ingestion)."""
        loader = PricingLoader()
        price = loader.get_cloudwatchlogs_hourly_price(
            stored_gb=10.0,  # 10 GB stored
            ingested_gb_per_month=0.0,  # No ingestion
            region="us-east-1",
        )
        # 10 GB * $0.03/GB-month / 730 hours = ~$0.00041
        assert price > 0
        assert price < 0.001

    def test_ingestion_only_pricing(self) -> None:
        """Test pricing with only ingestion (no storage)."""
        loader = PricingLoader()
        price = loader.get_cloudwatchlogs_hourly_price(
            stored_gb=0.0,  # No storage
            ingested_gb_per_month=10.0,  # 10 GB/month ingested
            region="us-east-1",
        )
        # 10 GB * $0.50/GB / 730 hours = ~$0.00685
        assert price > 0
        assert price < 0.01

    def test_combined_pricing(self) -> None:
        """Test pricing with both storage and ingestion."""
        loader = PricingLoader()
        price = loader.get_cloudwatchlogs_hourly_price(
            stored_gb=100.0,  # 100 GB stored
            ingested_gb_per_month=50.0,  # 50 GB/month ingested
            region="us-east-1",
        )
        # Storage: 100 * $0.03 / 730 = $0.00411
        # Ingestion: 50 * $0.50 / 730 = $0.03425
        # Total: ~$0.0384
        assert price > 0.03
        assert price < 0.05

    def test_zero_usage_pricing(self) -> None:
        """Test pricing with zero usage."""
        loader = PricingLoader()
        price = loader.get_cloudwatchlogs_hourly_price(
            stored_gb=0.0,
            ingested_gb_per_month=0.0,
            region="us-east-1",
        )
        assert price == 0.0

    def test_region_pricing_variation(self) -> None:
        """Test pricing varies by region."""
        loader = PricingLoader()
        us_east_price = loader.get_cloudwatchlogs_hourly_price(
            stored_gb=10.0,
            ingested_gb_per_month=10.0,
            region="us-east-1",
        )
        eu_west_price = loader.get_cloudwatchlogs_hourly_price(
            stored_gb=10.0,
            ingested_gb_per_month=10.0,
            region="eu-west-1",
        )
        # EU pricing is typically higher
        assert eu_west_price > us_east_price

    def test_large_scale_pricing(self) -> None:
        """Test pricing for large-scale log groups."""
        loader = PricingLoader()
        price = loader.get_cloudwatchlogs_hourly_price(
            stored_gb=1000.0,  # 1 TB stored
            ingested_gb_per_month=500.0,  # 500 GB/month ingested
            region="us-east-1",
        )
        # Should be significant cost
        assert price > 0.3

    def test_unknown_region_fallback(self) -> None:
        """Test fallback pricing for unknown region."""
        loader = PricingLoader()
        price = loader.get_cloudwatchlogs_hourly_price(
            stored_gb=10.0,
            ingested_gb_per_month=10.0,
            region="ap-northeast-999",  # Invalid region
        )
        # Should fall back to default pricing
        assert price > 0

    def test_pricing_scales_with_storage(self) -> None:
        """Test that pricing increases with storage."""
        loader = PricingLoader()
        price_10gb = loader.get_cloudwatchlogs_hourly_price(
            stored_gb=10.0,
            ingested_gb_per_month=0.0,
            region="us-east-1",
        )
        price_100gb = loader.get_cloudwatchlogs_hourly_price(
            stored_gb=100.0,
            ingested_gb_per_month=0.0,
            region="us-east-1",
        )
        assert price_100gb > price_10gb
        # Should be roughly 10x
        assert 9 < price_100gb / price_10gb < 11

    def test_pricing_scales_with_ingestion(self) -> None:
        """Test that pricing increases with ingestion rate."""
        loader = PricingLoader()
        price_10gb = loader.get_cloudwatchlogs_hourly_price(
            stored_gb=0.0,
            ingested_gb_per_month=10.0,
            region="us-east-1",
        )
        price_100gb = loader.get_cloudwatchlogs_hourly_price(
            stored_gb=0.0,
            ingested_gb_per_month=100.0,
            region="us-east-1",
        )
        assert price_100gb > price_10gb
        # Should be roughly 10x
        assert 9 < price_100gb / price_10gb < 11


class TestCloudWatchLogsARN:
    """Tests for CloudWatch Logs ARN format."""

    def test_arn_format(self) -> None:
        """Test correct ARN format for CloudWatch Logs log groups."""
        log_group = CloudWatchLogsResource(
            id="arn:aws:logs:us-east-1:123456789012:log-group:/curgen/test",
            resource_type="cloudwatchlogs",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.CREATING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            log_group_name="/curgen/test",
            log_group_arn="arn:aws:logs:us-east-1:123456789012:log-group:/curgen/test",
        )

        # Verify ARN format
        arn_parts = log_group.log_group_arn.split(":")
        assert arn_parts[0] == "arn"
        assert arn_parts[1] == "aws"
        assert arn_parts[2] == "logs"
        assert arn_parts[3] == log_group.region
        assert arn_parts[4] == log_group.account_id
        assert arn_parts[5].startswith("log-group")

    def test_arn_with_slashes(self) -> None:
        """Test ARN with log group name containing slashes."""
        log_group = CloudWatchLogsResource(
            id="arn:aws:logs:us-east-1:123456789012:log-group:/aws/lambda/my-function",
            resource_type="cloudwatchlogs",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            log_group_name="/aws/lambda/my-function",
            log_group_arn="arn:aws:logs:us-east-1:123456789012:log-group:/aws/lambda/my-function",
        )
        assert "/aws/lambda/my-function" in log_group.log_group_arn

    def test_arn_different_regions(self) -> None:
        """Test ARN format across different regions."""
        regions = ["us-east-1", "us-west-2", "eu-west-1", "ap-northeast-1"]
        for region in regions:
            log_group = CloudWatchLogsResource(
                id=f"arn:aws:logs:{region}:123456789012:log-group:/test",
                resource_type="cloudwatchlogs",
                account_id="123456789012",
                region=region,
                state=ResourceState.ACTIVE,
                created_at=datetime(2024, 1, 15, 10, 0, 0),
                log_group_name="/test",
                log_group_arn=f"arn:aws:logs:{region}:123456789012:log-group:/test",
            )
            assert region in log_group.log_group_arn


class TestCloudWatchLogsResourceType:
    """Tests for CloudWatch Logs resource type."""

    def test_default_resource_type(self) -> None:
        """Test default resource type is cloudwatchlogs."""
        log_group = CloudWatchLogsResource(
            id="arn:aws:logs:us-east-1:123456789012:log-group:/test",
            resource_type="cloudwatchlogs",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            log_group_name="/test",
            log_group_arn="arn:aws:logs:us-east-1:123456789012:log-group:/test",
        )
        assert log_group.resource_type == "cloudwatchlogs"


class TestCloudWatchLogsSelectors:
    """Tests for CloudWatch Logs selector functionality."""

    def test_selector_by_log_group_name(self) -> None:
        """Test selector matches log group by name."""
        from curgen.selector import _matches_selector

        log_group = CloudWatchLogsResource(
            id="arn:aws:logs:us-east-1:123456789012:log-group:/curgen/test",
            resource_type="cloudwatchlogs",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            log_group_name="/curgen/test",
            log_group_arn="arn:aws:logs:us-east-1:123456789012:log-group:/curgen/test",
        )

        assert _matches_selector(log_group, "log_group_name", "/curgen/test")
        assert not _matches_selector(log_group, "log_group_name", "/other/group")

    def test_selector_by_retention_days(self) -> None:
        """Test selector matches log group by retention days."""
        from curgen.selector import _matches_selector

        log_group = CloudWatchLogsResource(
            id="arn:aws:logs:us-east-1:123456789012:log-group:/test",
            resource_type="cloudwatchlogs",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            log_group_name="/test",
            log_group_arn="arn:aws:logs:us-east-1:123456789012:log-group:/test",
            retention_days=30,
        )

        assert _matches_selector(log_group, "retention_days", "30")
        assert not _matches_selector(log_group, "retention_days", "60")

    def test_selector_by_retention_days_none(self) -> None:
        """Test selector matches log group with no retention (never expire)."""
        from curgen.selector import _matches_selector

        log_group = CloudWatchLogsResource(
            id="arn:aws:logs:us-east-1:123456789012:log-group:/test",
            resource_type="cloudwatchlogs",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            log_group_name="/test",
            log_group_arn="arn:aws:logs:us-east-1:123456789012:log-group:/test",
            retention_days=None,
        )

        assert _matches_selector(log_group, "retention_days", "none")
        assert _matches_selector(log_group, "retention_days", "None")

    def test_selector_by_logs_state(self) -> None:
        """Test selector matches log group by state."""
        from curgen.selector import _matches_selector

        log_group = CloudWatchLogsResource(
            id="arn:aws:logs:us-east-1:123456789012:log-group:/test",
            resource_type="cloudwatchlogs",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            log_group_name="/test",
            log_group_arn="arn:aws:logs:us-east-1:123456789012:log-group:/test",
            logs_state=CloudWatchLogsState.ACTIVE,
        )

        assert _matches_selector(log_group, "logs_state", "active")
        assert not _matches_selector(log_group, "logs_state", "creating")

    def test_selector_by_resource_type(self) -> None:
        """Test selector matches log group by resource type."""
        from curgen.selector import _matches_selector

        log_group = CloudWatchLogsResource(
            id="arn:aws:logs:us-east-1:123456789012:log-group:/test",
            resource_type="cloudwatchlogs",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            log_group_name="/test",
            log_group_arn="arn:aws:logs:us-east-1:123456789012:log-group:/test",
        )

        assert _matches_selector(log_group, "resource_type", "cloudwatchlogs")
        assert not _matches_selector(log_group, "resource_type", "s3")

    def test_selector_by_tag(self) -> None:
        """Test selector matches log group by tag."""
        from curgen.selector import _matches_selector

        log_group = CloudWatchLogsResource(
            id="arn:aws:logs:us-east-1:123456789012:log-group:/test",
            resource_type="cloudwatchlogs",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            log_group_name="/test",
            log_group_arn="arn:aws:logs:us-east-1:123456789012:log-group:/test",
            tags={"Environment": "production", "Team": "platform"},
        )

        assert _matches_selector(log_group, "tag:Environment", "production")
        assert _matches_selector(log_group, "tag:Team", "platform")
        assert not _matches_selector(log_group, "tag:Environment", "development")
        assert not _matches_selector(log_group, "tag:Missing", "value")

    def test_select_resources_from_world_state(self, world_state: WorldState) -> None:
        """Test selecting CloudWatch Logs resources from world state."""
        # Add log groups with different retention days
        lg1 = CloudWatchLogsResource(
            id="arn:aws:logs:us-east-1:123456789012:log-group:/app/prod",
            resource_type="cloudwatchlogs",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            log_group_name="/app/prod",
            log_group_arn="arn:aws:logs:us-east-1:123456789012:log-group:/app/prod",
            retention_days=30,
            logs_state=CloudWatchLogsState.ACTIVE,
        )

        lg2 = CloudWatchLogsResource(
            id="arn:aws:logs:us-east-1:123456789012:log-group:/app/dev",
            resource_type="cloudwatchlogs",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            log_group_name="/app/dev",
            log_group_arn="arn:aws:logs:us-east-1:123456789012:log-group:/app/dev",
            retention_days=7,
            logs_state=CloudWatchLogsState.ACTIVE,
        )

        world_state.add_resource(lg1)
        world_state.add_resource(lg2)

        # Select by retention
        selected = select_resources(world_state, "retention_days=30", 10)
        assert len(selected) == 1
        assert isinstance(selected[0], CloudWatchLogsResource)
        assert selected[0].retention_days == 30

        # Select all by resource type
        selected = select_resources(world_state, "resource_type=cloudwatchlogs", 10)
        assert len(selected) == 2


class TestDirectorCloudWatchLogsMethods:
    """Tests for FluxDirector CloudWatch Logs methods."""

    def test_create_log_group(self, director: FluxDirector) -> None:
        """Test creating a CloudWatch Logs log group."""
        resource_id = director.create_log_group(
            log_group_name="/curgen/test-log-group",
            account_id="123456789012",
            region="us-east-1",
            tags={"Environment": "test"},
        )

        assert resource_id.startswith("arn:aws:logs:")
        assert "/curgen/test-log-group" in resource_id

        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, CloudWatchLogsResource)
        assert resource.log_group_name == "/curgen/test-log-group"
        assert resource.logs_state == CloudWatchLogsState.CREATING
        assert resource.tags["Environment"] == "test"

    def test_create_log_group_with_retention(self, director: FluxDirector) -> None:
        """Test creating a log group with retention policy."""
        resource_id = director.create_log_group(
            log_group_name="/curgen/retention-group",
            account_id="123456789012",
            region="us-east-1",
            retention_days=30,
        )

        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, CloudWatchLogsResource)
        assert resource.retention_days == 30

    def test_create_log_group_with_kms(self, director: FluxDirector) -> None:
        """Test creating a log group with KMS encryption."""
        kms_key_id = "arn:aws:kms:us-east-1:123456789012:key/test-key"
        resource_id = director.create_log_group(
            log_group_name="/curgen/encrypted-group",
            account_id="123456789012",
            region="us-east-1",
            kms_key_id=kms_key_id,
        )

        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, CloudWatchLogsResource)
        assert resource.kms_key_id == kms_key_id

    def test_create_log_group_with_storage_metrics(self, director: FluxDirector) -> None:
        """Test creating a log group with storage metrics."""
        resource_id = director.create_log_group(
            log_group_name="/curgen/storage-group",
            account_id="123456789012",
            region="us-east-1",
            stored_bytes=1024 * 1024 * 1024,  # 1 GB
            ingested_bytes_per_month=1024 * 1024 * 100,  # 100 MB/month
        )

        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, CloudWatchLogsResource)
        assert resource.stored_bytes == 1024 * 1024 * 1024
        assert resource.ingested_bytes_per_month == 1024 * 1024 * 100

    def test_delete_log_group(self, director: FluxDirector) -> None:
        """Test deleting a CloudWatch Logs log group."""
        # Create log group first
        resource_id = director.create_log_group(
            log_group_name="/curgen/to-delete",
            account_id="123456789012",
            region="us-east-1",
        )

        # Manually set to ACTIVE state (simulate transition)
        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, CloudWatchLogsResource)
        resource.logs_state = CloudWatchLogsState.ACTIVE
        resource.state = ResourceState.ACTIVE

        # Delete should succeed
        result = director.delete_log_group(resource_id)
        assert result is True

        # Verify state changed to DELETING
        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, CloudWatchLogsResource)
        assert resource.logs_state == CloudWatchLogsState.DELETING

    def test_delete_log_group_non_existent(self, director: FluxDirector) -> None:
        """Test deleting a non-existent log group returns False."""
        result = director.delete_log_group("arn:aws:logs:us-east-1:123:log-group:/nonexistent")
        assert result is False

    def test_delete_log_group_not_active(self, director: FluxDirector) -> None:
        """Test deleting a log group that is not ACTIVE returns False."""
        resource_id = director.create_log_group(
            log_group_name="/curgen/creating-group",
            account_id="123456789012",
            region="us-east-1",
        )

        # Log group is in CREATING state, delete should fail
        result = director.delete_log_group(resource_id)
        assert result is False

    def test_update_log_group_retention(self, director: FluxDirector) -> None:
        """Test updating log group retention policy."""
        resource_id = director.create_log_group(
            log_group_name="/curgen/retention-update",
            account_id="123456789012",
            region="us-east-1",
            retention_days=30,
        )

        # Set to ACTIVE state
        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, CloudWatchLogsResource)
        resource.logs_state = CloudWatchLogsState.ACTIVE
        resource.state = ResourceState.ACTIVE

        # Update retention
        result = director.update_log_group_retention(resource_id, 90)
        assert result is True

        # Verify retention was updated
        resource = director.world.get_resource(resource_id)
        assert isinstance(resource, CloudWatchLogsResource)
        assert resource.retention_days == 90

    def test_update_log_group_retention_to_never_expire(self, director: FluxDirector) -> None:
        """Test updating log group retention to never expire."""
        resource_id = director.create_log_group(
            log_group_name="/curgen/never-expire",
            account_id="123456789012",
            region="us-east-1",
            retention_days=30,
        )

        # Set to ACTIVE state
        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, CloudWatchLogsResource)
        resource.logs_state = CloudWatchLogsState.ACTIVE
        resource.state = ResourceState.ACTIVE

        # Update retention to None (never expire)
        result = director.update_log_group_retention(resource_id, None)
        assert result is True

        resource = director.world.get_resource(resource_id)
        assert isinstance(resource, CloudWatchLogsResource)
        assert resource.retention_days is None

    def test_update_log_group_retention_not_active(self, director: FluxDirector) -> None:
        """Test updating retention on non-ACTIVE log group fails."""
        resource_id = director.create_log_group(
            log_group_name="/curgen/not-active",
            account_id="123456789012",
            region="us-east-1",
        )

        # Log group is in CREATING state
        result = director.update_log_group_retention(resource_id, 60)
        assert result is False

    def test_generate_log_group_name(self, director: FluxDirector) -> None:
        """Test log group name generation."""
        name1 = director._generate_log_group_name()
        name2 = director._generate_log_group_name()
        name3 = director._generate_log_group_name("custom-base")

        assert name1.startswith("/aws/lambda/")
        assert name2.startswith("/aws/lambda/")
        assert name1 != name2  # Names should be unique
        assert name3.startswith("/aws/lambda/custom-base-")
        assert "curgen" not in name1

    def test_generate_log_group_arn(self, director: FluxDirector) -> None:
        """Test log group ARN generation."""
        arn = director._generate_log_group_arn(
            log_group_name="/my/log/group",
            account_id="123456789012",
            region="us-west-2",
        )

        assert arn == "arn:aws:logs:us-west-2:123456789012:log-group:/my/log/group"


class TestCloudWatchLogsLifecycle:
    """Tests for full CloudWatch Logs lifecycle operations."""

    def test_full_lifecycle_create_to_delete(self, director: FluxDirector) -> None:
        """Test full lifecycle from creation to deletion using director methods."""
        # Create log groups
        resource_ids = []
        for i in range(2):
            resource_id = director.create_log_group(
                log_group_name=f"/curgen/lifecycle-test-{i}",
                account_id="123456789012",
                region="us-east-1",
                retention_days=30,
                tags={"Environment": "test"},
            )
            resource_ids.append(resource_id)

        # Verify creation
        log_groups = [
            r for r in director.world.resources.values() if isinstance(r, CloudWatchLogsResource)
        ]
        assert len(log_groups) == 2

        # Manually transition to ACTIVE state
        for resource_id in resource_ids:
            resource = director.world.get_resource(resource_id)
            assert resource is not None
            assert isinstance(resource, CloudWatchLogsResource)
            resource.logs_state = CloudWatchLogsState.ACTIVE
            resource.state = ResourceState.ACTIVE

        # Delete one log group
        result = director.delete_log_group(resource_ids[0])
        assert result is True

        # Verify deletion initiated
        resource = director.world.get_resource(resource_ids[0])
        assert resource is not None
        assert isinstance(resource, CloudWatchLogsResource)
        assert resource.logs_state == CloudWatchLogsState.DELETING

    def test_create_multiple_log_groups_different_regions(self, director: FluxDirector) -> None:
        """Test creating log groups in different regions."""
        regions = ["us-east-1", "us-west-2", "eu-west-1"]
        resource_ids = []

        for region in regions:
            resource_id = director.create_log_group(
                log_group_name=f"/curgen/{region}/app-logs",
                account_id="123456789012",
                region=region,
            )
            resource_ids.append(resource_id)

        assert len(resource_ids) == 3
        for i, resource_id in enumerate(resource_ids):
            resource = director.world.get_resource(resource_id)
            assert resource is not None
            assert isinstance(resource, CloudWatchLogsResource)
            assert resource.region == regions[i]


class TestCloudWatchLogsObservers:
    """Tests for CloudWatch Logs support in observers."""

    def test_cur_cloudwatchlogs_row(
        self,
        tmp_path: Path,
        world_state: WorldState,
        pricing_loader: PricingLoader,
        sample_scenario: ScenarioConfig,
    ) -> None:
        """Test CUR 2.0 observer includes storage and ingestion cost for a log group."""
        start = datetime(2024, 1, 15, 0, 0, 0)
        end = datetime(2024, 1, 15, 1, 0, 0)
        log_group = CloudWatchLogsResource(
            id="arn:aws:logs:us-east-1:123456789012:log-group:/curgen/cur-test",
            resource_type="cloudwatchlogs",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=start,
            log_group_name="/curgen/cur-test",
            log_group_arn="arn:aws:logs:us-east-1:123456789012:log-group:/curgen/cur-test",
            stored_bytes=1024 * 1024 * 1024,  # 1 GB
            ingested_bytes_per_month=1024 * 1024 * 500,  # 500 MB/month
            logs_state=CloudWatchLogsState.ACTIVE,
        )
        world_state.add_resource(log_group)

        ledger = IntervalLedger()
        ledger.record_change(log_group, start)
        ledger.close_all(end)
        CUR2Observer(
            output_dir=tmp_path,
            world_state=world_state,
            pricing_loader=pricing_loader,
            interval_ledger=ledger,
            scenario=sample_scenario,
        ).finalize()

        table = read_cur2_table(tmp_path)
        # CW Logs decomposes into 2 line items (Storage + Ingestion, P4-F).
        assert table.num_rows == 2
        expected_rate = pricing_loader.get_cloudwatchlogs_hourly_price(
            stored_gb=1.0,
            ingested_gb_per_month=500 / 1024,
            region="us-east-1",
        )
        assert expected_rate > 0.0
        assert sum(table.column("line_item_unblended_cost").to_pylist()) == pytest.approx(
            expected_rate
        )
        assert table.column("line_item_product_code").to_pylist() == [
            "AmazonCloudWatch",
            "AmazonCloudWatch",
        ]

    def test_cur_cloudwatchlogs_zero_usage(
        self,
        tmp_path: Path,
        world_state: WorldState,
        pricing_loader: PricingLoader,
        sample_scenario: ScenarioConfig,
    ) -> None:
        """Test CUR 2.0 observer bills a zero-usage log group at zero cost, not zero rows."""
        start = datetime(2024, 1, 15, 0, 0, 0)
        end = datetime(2024, 1, 15, 1, 0, 0)
        log_group = CloudWatchLogsResource(
            id="arn:aws:logs:us-east-1:123456789012:log-group:/curgen/empty",
            resource_type="cloudwatchlogs",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=start,
            log_group_name="/curgen/empty",
            log_group_arn="arn:aws:logs:us-east-1:123456789012:log-group:/curgen/empty",
            stored_bytes=0,
            ingested_bytes_per_month=0,
            logs_state=CloudWatchLogsState.ACTIVE,
        )
        world_state.add_resource(log_group)

        ledger = IntervalLedger()
        ledger.record_change(log_group, start)
        ledger.close_all(end)
        CUR2Observer(
            output_dir=tmp_path,
            world_state=world_state,
            pricing_loader=pricing_loader,
            interval_ledger=ledger,
            scenario=sample_scenario,
        ).finalize()

        table = read_cur2_table(tmp_path)
        # CW Logs decomposes into 2 line items (Storage + Ingestion, P4-F);
        # both are zero-cost when stored/ingested bytes are zero.
        assert table.num_rows == 2
        assert table.column("line_item_unblended_cost").to_pylist() == [
            pytest.approx(0.0),
            pytest.approx(0.0),
        ]

    def test_ground_truth_cloudwatchlogs_cost_change(
        self, tmp_path: Path, world_state: WorldState, pricing_loader: PricingLoader
    ) -> None:
        """Test GroundTruth observer tracks CloudWatch Logs cost changes."""
        observer = GroundTruthObserver(
            output_dir=tmp_path, world_state=world_state, pricing_loader=pricing_loader
        )

        log_group = CloudWatchLogsResource(
            id="arn:aws:logs:us-east-1:123456789012:log-group:/curgen/cost-test",
            resource_type="cloudwatchlogs",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            log_group_name="/curgen/cost-test",
            log_group_arn="arn:aws:logs:us-east-1:123456789012:log-group:/curgen/cost-test",
            stored_bytes=1024**3,  # 1 GB
            ingested_bytes_per_month=100 * 1024**2,  # 100 MB/month
        )

        world_state.add_resource(log_group)

        # Trigger state change
        timestamp = datetime(2024, 1, 15, 12, 0, 0)
        observer.on_state_change(log_group, ResourceState.CREATING, ResourceState.ACTIVE, timestamp)
        observer.finalize()

        # Check ground truth file
        gt_dir = tmp_path / "ground_truth"
        assert gt_dir.exists()
        gt_files = list(gt_dir.glob("*.jsonl"))
        assert len(gt_files) == 1


class TestCloudWatchLogsDirectorOperations:
    """Tests for CloudWatch Logs operations via director methods.

    Note: CloudWatch Logs scripted events are not yet implemented in the scenario system.
    These tests use direct director method calls to test the functionality.
    """

    def test_create_multiple_log_groups(self, director: FluxDirector) -> None:
        """Test creating multiple log groups with director."""
        # Create 3 log groups
        resource_ids = []
        for i in range(3):
            resource_id = director.create_log_group(
                log_group_name=f"/curgen/test-group-{i}",
                account_id="123456789012",
                region="us-east-1",
                retention_days=30,
                tags={"Environment": "test"},
            )
            resource_ids.append(resource_id)

        # Check that 3 log groups were created
        log_groups = [
            r for r in director.world.resources.values() if isinstance(r, CloudWatchLogsResource)
        ]
        assert len(log_groups) == 3

        # Verify retention days
        for lg in log_groups:
            assert lg.retention_days == 30

    def test_delete_log_group_via_director(self, director: FluxDirector) -> None:
        """Test deleting log groups via director."""
        # Create 2 log groups with retention of 7 days
        resource_ids = []
        for i in range(2):
            resource_id = director.create_log_group(
                log_group_name=f"/curgen/delete-test-{i}",
                account_id="123456789012",
                region="us-east-1",
                retention_days=7,
            )
            resource_ids.append(resource_id)

        # Verify creation
        log_groups = [
            r for r in director.world.resources.values() if isinstance(r, CloudWatchLogsResource)
        ]
        assert len(log_groups) == 2

        # Set log groups to ACTIVE
        for resource_id in resource_ids:
            resource = director.world.get_resource(resource_id)
            assert resource is not None
            assert isinstance(resource, CloudWatchLogsResource)
            resource.logs_state = CloudWatchLogsState.ACTIVE
            resource.state = ResourceState.ACTIVE

        # Delete one log group
        result = director.delete_log_group(resource_ids[0])
        assert result is True

        # Verify deletion was initiated
        resource = director.world.get_resource(resource_ids[0])
        assert resource is not None
        assert isinstance(resource, CloudWatchLogsResource)
        assert resource.logs_state == CloudWatchLogsState.DELETING

    def test_create_log_groups_with_storage_metrics(self, director: FluxDirector) -> None:
        """Test creating log groups with storage metrics."""
        resource_id = director.create_log_group(
            log_group_name="/curgen/storage-test",
            account_id="123456789012",
            region="us-east-1",
            stored_bytes=5368709120,  # 5 GB
            ingested_bytes_per_month=524288000,  # 500 MB
        )

        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, CloudWatchLogsResource)
        assert resource.stored_bytes == 5368709120
        assert resource.ingested_bytes_per_month == 524288000


class TestCloudWatchLogsIntegration:
    """Integration tests for CloudWatch Logs."""

    def test_full_simulation_with_observers(
        self,
        tmp_path: Path,
        world_state: WorldState,
        pricing_loader: PricingLoader,
        sample_scenario: ScenarioConfig,
    ) -> None:
        """Test full simulation with all observers enabled using direct world state."""
        # Add observers
        ledger = IntervalLedger()
        ground_truth_observer = GroundTruthObserver(
            output_dir=tmp_path,
            world_state=world_state,
            pricing_loader=pricing_loader,
        )

        # Create log groups manually
        timestamp = datetime(2024, 1, 15, 10, 0, 0)
        log_groups = []
        for i in range(2):
            log_group = CloudWatchLogsResource(
                id=f"arn:aws:logs:us-east-1:123456789012:log-group:/curgen/integration-{i}",
                resource_type="cloudwatchlogs",
                account_id="123456789012",
                region="us-east-1",
                state=ResourceState.ACTIVE,
                created_at=timestamp,
                log_group_name=f"/curgen/integration-{i}",
                log_group_arn=f"arn:aws:logs:us-east-1:123456789012:log-group:/curgen/integration-{i}",
                retention_days=30,
                stored_bytes=1073741824,  # 1 GB
                ingested_bytes_per_month=104857600,  # 100 MB
                logs_state=CloudWatchLogsState.ACTIVE,
                tags={"Service": "api", "Environment": "production"},
            )
            world_state.add_resource(log_group)
            log_groups.append(log_group)
            ledger.record_change(log_group, timestamp)

        # Trigger observer notifications
        for log_group in log_groups:
            ground_truth_observer.on_state_change(
                log_group, ResourceState.CREATING, ResourceState.CREATING, timestamp
            )

        # Trigger hour boundary
        world_state.current_time = datetime(2024, 1, 15, 11, 0, 0)
        ledger.close_all(world_state.current_time)
        cur_observer = CUR2Observer(
            output_dir=tmp_path,
            world_state=world_state,
            pricing_loader=pricing_loader,
            interval_ledger=ledger,
            scenario=sample_scenario,
        )

        # Finalize observers
        cur_observer.finalize()
        ground_truth_observer.finalize()

        # Verify outputs exist
        assert cur2_parquet_files(tmp_path)
        assert (tmp_path / "ground_truth").exists()

        cur_table = read_cur2_table(tmp_path)
        # 2 log groups x 2 line items each (Storage + Ingestion, P4-F).
        assert cur_table.num_rows == 4

        # Verify log groups in world state
        stored_log_groups = [
            r for r in world_state.resources.values() if isinstance(r, CloudWatchLogsResource)
        ]
        assert len(stored_log_groups) == 2

    def test_deterministic_output(self, tmp_path: Path) -> None:
        """Test that same seed produces identical output via director."""
        scenario_data = {
            "seed": 12345,
            "company": "determinism-test",
            "simulation": {
                "start_date": "2024-01-15T00:00:00Z",
                "duration_hours": 2,
                "accounts": [{"id": "123456789012", "name": "test", "regions": ["us-east-1"]}],
            },
            "scripted_events": [],
        }

        # Run twice with same seed using director directly
        results = []
        for _ in range(2):
            scenario = ScenarioConfig.model_validate(scenario_data)
            director = FluxDirector(scenario=scenario, output_dir=tmp_path)

            # Create log groups using director
            for i in range(3):
                director.create_log_group(
                    log_group_name=f"/curgen/determinism-{i}",
                    account_id="123456789012",
                    region="us-east-1",
                )

            log_groups = [
                r
                for r in director.world.resources.values()
                if isinstance(r, CloudWatchLogsResource)
            ]
            results.append([lg.log_group_name for lg in sorted(log_groups, key=lambda x: x.id)])

        # Results should be identical
        assert results[0] == results[1]

    def test_multiple_accounts_and_regions(self, director: FluxDirector) -> None:
        """Test log groups across multiple accounts and regions."""
        accounts_regions = [
            ("111111111111", "us-east-1"),
            ("222222222222", "us-west-2"),
            ("222222222222", "eu-west-1"),
        ]

        for account_id, region in accounts_regions:
            director.create_log_group(
                log_group_name=f"/curgen/{account_id}/{region}/app-logs",
                account_id=account_id,
                region=region,
            )

        log_groups = [
            r for r in director.world.resources.values() if isinstance(r, CloudWatchLogsResource)
        ]

        # Should have 3 log groups created
        assert len(log_groups) == 3

        # Verify different accounts/regions are represented
        accounts = {lg.account_id for lg in log_groups}
        regions = {lg.region for lg in log_groups}
        assert len(accounts) == 2  # Two accounts
        assert len(regions) == 3  # Three regions


class TestCloudWatchLogsDecomposition:
    """Tests for CloudWatch Logs price decomposition into 2 structured LineItems."""

    def test_price_cloudwatchlogs_returns_two_line_items(
        self, pricing_loader: PricingLoader
    ) -> None:
        """price_cloudwatchlogs should return 2 real line items: storage + ingestion."""
        from decimal import Decimal

        from curgen.pricing import LineItem

        items = pricing_loader.price_cloudwatchlogs(
            stored_gb=100.0,
            ingested_gb_per_month=500.0,
            region="us-east-1",
        )

        assert len(items) == 2
        for item in items:
            assert isinstance(item, LineItem)
            assert isinstance(item.quantity, Decimal)
            assert isinstance(item.rate, Decimal)
            assert item.cost == item.quantity * item.rate

        storage = items[0]
        assert storage.usage_type == "TimedStorage-ByteHrs"
        assert storage.unit == "GB-Mo"
        assert storage.quantity == Decimal("100.0") / Decimal("730")

        ingestion = items[1]
        assert ingestion.usage_type == "DataProcessing-Bytes"
        assert ingestion.unit == "GB"
        assert ingestion.quantity == Decimal("500.0") / Decimal("730")

    def test_price_cloudwatchlogs_matches_summing_wrapper(
        self, pricing_loader: PricingLoader
    ) -> None:
        """get_cloudwatchlogs_hourly_price must equal the sum of price_cloudwatchlogs items."""
        from curgen.pricing import sum_line_items

        items = pricing_loader.price_cloudwatchlogs(
            stored_gb=250.0,
            ingested_gb_per_month=1000.0,
            region="us-east-1",
        )
        wrapper_price = pricing_loader.get_cloudwatchlogs_hourly_price(
            stored_gb=250.0,
            ingested_gb_per_month=1000.0,
            region="us-east-1",
        )
        assert abs(sum_line_items(items) - wrapper_price) < 1e-9
