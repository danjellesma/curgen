"""Tests for S3 bucket support in CURGen.

This module contains unit and integration tests for S3 bucket creation,
deletion, storage updates, pricing, and observer output formats.
"""

from __future__ import annotations

import json
import tempfile
from collections.abc import Generator
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.models import ResourceState, S3BucketResource, S3BucketState, S3StorageClass
from curgen.observers import GroundTruthObserver
from curgen.observers.cur2 import CUR2Observer
from curgen.pricing import LineItem, PricingLoader, sum_line_items
from curgen.scenario import AccountConfig, DemandConfig, ScenarioConfig, SimulationConfig
from curgen.selector import select_resources


@pytest.fixture
def pricing_loader() -> PricingLoader:
    """Create a PricingLoader instance."""
    return PricingLoader()


@pytest.fixture
def simple_scenario() -> ScenarioConfig:
    """Create a simple scenario for testing."""
    return ScenarioConfig(
        company="TestCorp",
        simulation=SimulationConfig(
            start_date=datetime(2024, 1, 1, 0, 0, 0),
            duration_hours=24,
            accounts=[
                AccountConfig(
                    id="123456789012",
                    name="Test Account",
                    regions=["us-east-1"],
                )
            ],
        ),
        seed=42,
        # These tests pin the storage the scenario writes; the demand curve
        # would scale it away from the declared quantity.
        demand=DemandConfig(enabled=False),
        scripted_events=[],
    )


@pytest.fixture
def output_dir() -> Generator[Path]:
    """Create a temporary output directory."""
    with tempfile.TemporaryDirectory() as tmpdir:
        yield Path(tmpdir)


class TestS3Pricing:
    """Tests for S3 storage pricing calculations."""

    def test_standard_storage_price(self, pricing_loader: PricingLoader) -> None:
        """Test STANDARD storage price calculation."""
        # STANDARD: $0.023/GB-month, 100GB = $2.30/month = ~$0.00315/hour
        hourly_price = pricing_loader.get_s3_hourly_price(
            storage_class="STANDARD",
            storage_gb=100.0,
            region="us-east-1",
        )
        expected = (0.023 * 100) / 730.0
        assert abs(hourly_price - expected) < 0.0001

    def test_standard_ia_price(self, pricing_loader: PricingLoader) -> None:
        """Test STANDARD_IA storage price calculation."""
        # STANDARD_IA: $0.0125/GB-month
        hourly_price = pricing_loader.get_s3_hourly_price(
            storage_class="STANDARD_IA",
            storage_gb=100.0,
            region="us-east-1",
        )
        expected = (0.0125 * 100) / 730.0
        assert abs(hourly_price - expected) < 0.0001

    def test_onezone_ia_price(self, pricing_loader: PricingLoader) -> None:
        """Test ONEZONE_IA storage price calculation."""
        # ONEZONE_IA: $0.01/GB-month
        hourly_price = pricing_loader.get_s3_hourly_price(
            storage_class="ONEZONE_IA",
            storage_gb=100.0,
            region="us-east-1",
        )
        expected = (0.01 * 100) / 730.0
        assert abs(hourly_price - expected) < 0.0001

    def test_glacier_price(self, pricing_loader: PricingLoader) -> None:
        """Test GLACIER storage price calculation."""
        # GLACIER: $0.0036/GB-month
        hourly_price = pricing_loader.get_s3_hourly_price(
            storage_class="GLACIER",
            storage_gb=1000.0,
            region="us-east-1",
        )
        expected = (0.0036 * 1000) / 730.0
        assert abs(hourly_price - expected) < 0.0001

    def test_glacier_ir_price(self, pricing_loader: PricingLoader) -> None:
        """Test GLACIER_IR storage price calculation."""
        # GLACIER_IR: $0.004/GB-month
        hourly_price = pricing_loader.get_s3_hourly_price(
            storage_class="GLACIER_IR",
            storage_gb=100.0,
            region="us-east-1",
        )
        expected = (0.004 * 100) / 730.0
        assert abs(hourly_price - expected) < 0.0001

    def test_deep_archive_price(self, pricing_loader: PricingLoader) -> None:
        """Test DEEP_ARCHIVE storage price calculation."""
        # DEEP_ARCHIVE has no storage row in the offer, so the documented
        # fallback ($0.00099/GB-month) applies and is recorded.
        hourly_price = pricing_loader.get_s3_hourly_price(
            storage_class="DEEP_ARCHIVE",
            storage_gb=1000.0,
            region="us-east-1",
        )
        expected = (0.00099 * 1000) / 730.0
        assert abs(hourly_price - expected) < 0.0001
        assert ("s3", "us-east-1", "storage.DEEP_ARCHIVE.per_gb_month") in (
            pricing_loader.fallbacks
        )

    def test_intelligent_tiering_price(self, pricing_loader: PricingLoader) -> None:
        """Test INTELLIGENT_TIERING storage price calculation."""
        # INTELLIGENT_TIERING: $0.023/GB-month (same as STANDARD for frequent access tier)
        hourly_price = pricing_loader.get_s3_hourly_price(
            storage_class="INTELLIGENT_TIERING",
            storage_gb=100.0,
            region="us-east-1",
        )
        expected = (0.023 * 100) / 730.0
        assert abs(hourly_price - expected) < 0.0001

    def test_zero_storage_price(self, pricing_loader: PricingLoader) -> None:
        """Test that zero storage returns zero cost."""
        hourly_price = pricing_loader.get_s3_hourly_price(
            storage_class="STANDARD",
            storage_gb=0.0,
            region="us-east-1",
        )
        assert hourly_price == 0.0


class TestS3BucketLifecycle:
    """Tests for S3 bucket lifecycle operations."""

    def test_create_bucket(
        self,
        simple_scenario: ScenarioConfig,
        output_dir: Path,
    ) -> None:
        """Test creating an S3 bucket."""
        director = FluxDirector(scenario=simple_scenario, output_dir=output_dir)

        bucket_arn = director.create_s3_bucket(
            bucket_name="test-bucket",
            account_id="123456789012",
            region="us-east-1",
            tags={"Name": "test-bucket", "Environment": "test"},
        )

        assert bucket_arn == "arn:aws:s3:::test-bucket"
        resource = director.world.get_resource(bucket_arn)
        assert resource is not None
        assert isinstance(resource, S3BucketResource)
        assert resource.bucket_name == "test-bucket"
        assert resource.s3_state == S3BucketState.CREATING
        assert resource.tags["Name"] == "test-bucket"
        assert resource.storage_class == S3StorageClass.STANDARD

    def test_bucket_transitions_to_active(
        self,
        simple_scenario: ScenarioConfig,
        output_dir: Path,
    ) -> None:
        """Test that bucket transitions from CREATING to ACTIVE."""
        director = FluxDirector(scenario=simple_scenario, output_dir=output_dir)

        bucket_arn = director.create_s3_bucket(
            bucket_name="test-bucket",
            account_id="123456789012",
            region="us-east-1",
        )

        # Run simulation for a short time to allow transition
        director.env.run(until=15)  # 15 seconds

        resource = director.world.get_resource(bucket_arn)
        assert resource is not None
        assert isinstance(resource, S3BucketResource)
        assert resource.s3_state == S3BucketState.ACTIVE
        assert resource.state == ResourceState.ACTIVE

    def test_create_bucket_with_storage_class(
        self,
        simple_scenario: ScenarioConfig,
        output_dir: Path,
    ) -> None:
        """Test creating an S3 bucket with a specific storage class."""
        director = FluxDirector(scenario=simple_scenario, output_dir=output_dir)

        bucket_arn = director.create_s3_bucket(
            bucket_name="archive-bucket",
            account_id="123456789012",
            region="us-east-1",
            storage_class="GLACIER",
        )

        resource = director.world.get_resource(bucket_arn)
        assert isinstance(resource, S3BucketResource)
        assert resource.storage_class == S3StorageClass.GLACIER

    def test_create_bucket_with_versioning(
        self,
        simple_scenario: ScenarioConfig,
        output_dir: Path,
    ) -> None:
        """Test creating an S3 bucket with versioning enabled."""
        director = FluxDirector(scenario=simple_scenario, output_dir=output_dir)

        bucket_arn = director.create_s3_bucket(
            bucket_name="versioned-bucket",
            account_id="123456789012",
            region="us-east-1",
            versioning_enabled=True,
        )

        resource = director.world.get_resource(bucket_arn)
        assert isinstance(resource, S3BucketResource)
        assert resource.versioning_enabled is True

    def test_delete_bucket(
        self,
        simple_scenario: ScenarioConfig,
        output_dir: Path,
    ) -> None:
        """Test deleting an S3 bucket."""
        director = FluxDirector(scenario=simple_scenario, output_dir=output_dir)

        bucket_arn = director.create_s3_bucket(
            bucket_name="delete-me-bucket",
            account_id="123456789012",
            region="us-east-1",
        )
        director.env.run(until=15)  # Wait for ACTIVE

        # Delete
        result = director.delete_s3_bucket(bucket_arn)
        assert result is True

        bucket = director.world.get_resource(bucket_arn)
        assert isinstance(bucket, S3BucketResource)
        assert bucket.s3_state == S3BucketState.DELETING

        # Run to complete deletion
        director.env.run(until=35)
        # Re-fetch as state may have changed
        bucket_after = director.world.get_resource(bucket_arn)
        assert isinstance(bucket_after, S3BucketResource)
        assert bucket_after.s3_state == S3BucketState.DELETED
        assert bucket_after.state == ResourceState.TERMINATED

    def test_cannot_delete_non_active_bucket(
        self,
        simple_scenario: ScenarioConfig,
        output_dir: Path,
    ) -> None:
        """Test that non-active buckets cannot be deleted."""
        director = FluxDirector(scenario=simple_scenario, output_dir=output_dir)

        bucket_arn = director.create_s3_bucket(
            bucket_name="creating-bucket",
            account_id="123456789012",
            region="us-east-1",
        )

        # Don't wait for ACTIVE, try to delete immediately
        result = director.delete_s3_bucket(bucket_arn)
        assert result is False  # Should fail


class TestS3StorageUpdates:
    """Tests for S3 bucket storage updates."""

    def test_update_storage_bytes(
        self,
        simple_scenario: ScenarioConfig,
        output_dir: Path,
    ) -> None:
        """Test updating storage bytes on an S3 bucket."""
        director = FluxDirector(scenario=simple_scenario, output_dir=output_dir)

        bucket_arn = director.create_s3_bucket(
            bucket_name="growing-bucket",
            account_id="123456789012",
            region="us-east-1",
        )
        director.env.run(until=15)  # Wait for ACTIVE

        # Update storage
        result = director.update_s3_bucket_storage(
            bucket_arn,
            storage_bytes=1024 * 1024 * 1024 * 100,  # 100 GB
            object_count=1000,
        )
        assert result is True

        bucket = director.world.get_resource(bucket_arn)
        assert isinstance(bucket, S3BucketResource)
        assert bucket.storage_bytes == 1024 * 1024 * 1024 * 100
        assert bucket.object_count == 1000

    def test_update_storage_class(
        self,
        simple_scenario: ScenarioConfig,
        output_dir: Path,
    ) -> None:
        """Test updating storage class on an S3 bucket."""
        director = FluxDirector(scenario=simple_scenario, output_dir=output_dir)

        bucket_arn = director.create_s3_bucket(
            bucket_name="transition-bucket",
            account_id="123456789012",
            region="us-east-1",
            storage_class="STANDARD",
        )
        director.env.run(until=15)  # Wait for ACTIVE

        # Transition to STANDARD_IA
        result = director.update_s3_bucket_storage(
            bucket_arn,
            storage_class="STANDARD_IA",
        )
        assert result is True

        bucket = director.world.get_resource(bucket_arn)
        assert isinstance(bucket, S3BucketResource)
        assert bucket.storage_class == S3StorageClass.STANDARD_IA

    def test_cannot_update_non_active_bucket(
        self,
        simple_scenario: ScenarioConfig,
        output_dir: Path,
    ) -> None:
        """Test that non-active buckets cannot be updated."""
        director = FluxDirector(scenario=simple_scenario, output_dir=output_dir)

        bucket_arn = director.create_s3_bucket(
            bucket_name="creating-bucket",
            account_id="123456789012",
            region="us-east-1",
        )

        # Don't wait for ACTIVE, try to update immediately
        result = director.update_s3_bucket_storage(
            bucket_arn,
            storage_bytes=1000,
        )
        assert result is False  # Should fail


class TestS3Selector:
    """Tests for S3 resource selection."""

    def test_select_by_bucket_name(
        self,
        simple_scenario: ScenarioConfig,
        output_dir: Path,
    ) -> None:
        """Test selecting buckets by bucket name."""
        director = FluxDirector(scenario=simple_scenario, output_dir=output_dir)

        # Create buckets
        director.create_s3_bucket(
            bucket_name="web-assets",
            account_id="123456789012",
            region="us-east-1",
        )
        director.create_s3_bucket(
            bucket_name="logs-bucket",
            account_id="123456789012",
            region="us-east-1",
        )

        director.env.run(until=15)

        # Select by bucket name
        selected = select_resources(director.world, "bucket_name=web-assets", 10)
        assert len(selected) == 1
        assert isinstance(selected[0], S3BucketResource)
        assert selected[0].bucket_name == "web-assets"

    def test_select_by_storage_class(
        self,
        simple_scenario: ScenarioConfig,
        output_dir: Path,
    ) -> None:
        """Test selecting buckets by storage class."""
        director = FluxDirector(scenario=simple_scenario, output_dir=output_dir)

        # Create buckets with different storage classes
        director.create_s3_bucket(
            bucket_name="standard-bucket",
            account_id="123456789012",
            region="us-east-1",
            storage_class="STANDARD",
        )
        director.create_s3_bucket(
            bucket_name="glacier-bucket",
            account_id="123456789012",
            region="us-east-1",
            storage_class="GLACIER",
        )
        director.create_s3_bucket(
            bucket_name="another-standard",
            account_id="123456789012",
            region="us-east-1",
            storage_class="STANDARD",
        )

        director.env.run(until=15)

        # Select only STANDARD buckets
        selected = select_resources(director.world, "storage_class=STANDARD", 10)
        assert len(selected) == 2
        for resource in selected:
            assert isinstance(resource, S3BucketResource)
            assert resource.storage_class == S3StorageClass.STANDARD

    def test_select_by_resource_type(
        self,
        simple_scenario: ScenarioConfig,
        output_dir: Path,
    ) -> None:
        """Test selecting all S3 resources by resource type."""
        director = FluxDirector(scenario=simple_scenario, output_dir=output_dir)

        # Create an instance and buckets
        director.launch_instance(
            instance_type="t3.micro",
            account_id="123456789012",
            region="us-east-1",
        )
        director.create_s3_bucket(
            bucket_name="bucket-1",
            account_id="123456789012",
            region="us-east-1",
        )
        director.create_s3_bucket(
            bucket_name="bucket-2",
            account_id="123456789012",
            region="us-east-1",
        )

        director.env.run(until=15)

        # Select only S3 resources
        selected = select_resources(director.world, "resource_type=s3", 10)
        assert len(selected) == 2
        for resource in selected:
            assert isinstance(resource, S3BucketResource)

    def test_select_by_versioning_enabled(
        self,
        simple_scenario: ScenarioConfig,
        output_dir: Path,
    ) -> None:
        """Test selecting buckets by versioning status."""
        director = FluxDirector(scenario=simple_scenario, output_dir=output_dir)

        # Create buckets with different versioning settings
        director.create_s3_bucket(
            bucket_name="versioned-bucket",
            account_id="123456789012",
            region="us-east-1",
            versioning_enabled=True,
        )
        director.create_s3_bucket(
            bucket_name="non-versioned-bucket",
            account_id="123456789012",
            region="us-east-1",
            versioning_enabled=False,
        )

        director.env.run(until=15)

        # Select only versioned buckets
        selected = select_resources(director.world, "versioning_enabled=true", 10)
        assert len(selected) == 1
        assert isinstance(selected[0], S3BucketResource)
        assert selected[0].versioning_enabled is True


class TestS3Observers:
    """Tests for S3 observer output formats."""

    def test_cur_s3_line_items(
        self,
        simple_scenario: ScenarioConfig,
        output_dir: Path,
    ) -> None:
        """Test CUR generates S3 line items."""
        director = FluxDirector(scenario=simple_scenario, output_dir=output_dir)
        cur2_observer = CUR2Observer(
            output_dir=output_dir,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
            interval_ledger=director.interval_ledger,
            scenario=simple_scenario,
        )
        director.add_observer(cur2_observer)

        bucket_arn = director.create_s3_bucket(
            bucket_name="cur-test-bucket",
            account_id="123456789012",
            region="us-east-1",
        )
        director.env.run(until=15)  # Wait for ACTIVE

        storage_bytes = 1024 * 1024 * 1024 * 100  # 100 GB
        # Update storage to generate billable usage
        director.update_s3_bucket_storage(
            bucket_arn,
            storage_bytes=storage_bytes,
        )

        # Run for 2 hours to generate CUR entries
        director.env.process(director._hour_tick_process())
        director.env.run(until=2 * 3600)
        end_time = simple_scenario.simulation.start_date + timedelta(hours=2)
        director.close_billing_intervals(end_time)
        cur2_observer.finalize()

        # Check CUR 2.0 output
        table = read_cur2_table(output_dir)
        product_codes = table.column("line_item_product_code").to_pylist()
        usage_types = table.column("line_item_usage_type").to_pylist()
        costs = table.column("line_item_unblended_cost").to_pylist()
        assert "AmazonS3" in product_codes
        # Real price_s3() usage_type (P4-A decomposition), not the old
        # simplified f"TimedStorage-{storage_class}" placeholder.
        assert "TimedStorage-ByteHrs" in usage_types

        storage_gb = storage_bytes / (1024.0**3)
        expected_rate = director.pricing_loader.get_s3_hourly_price(
            storage_class="STANDARD",
            storage_gb=storage_gb,
            region="us-east-1",
        )
        s3_costs = [
            cost for code, cost in zip(product_codes, costs, strict=True) if code == "AmazonS3"
        ]
        assert s3_costs
        for cost in s3_costs:
            assert cost == pytest.approx(expected_rate)

    def test_ground_truth_s3_cost_tracking(
        self,
        simple_scenario: ScenarioConfig,
        output_dir: Path,
    ) -> None:
        """Test ground truth tracks S3 costs."""
        director = FluxDirector(scenario=simple_scenario, output_dir=output_dir)
        ground_truth_observer = GroundTruthObserver(
            output_dir=output_dir,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
        )
        director.add_observer(ground_truth_observer)

        director.create_s3_bucket(
            bucket_name="gt-test-bucket",
            account_id="123456789012",
            region="us-east-1",
        )

        # Run for 2 hours
        director.env.process(director._hour_tick_process())
        director.env.run(until=2 * 3600)
        ground_truth_observer.finalize()

        # Check ground truth output
        gt_files = list((output_dir / "ground_truth").glob("*.jsonl"))
        assert len(gt_files) > 0

        records = []
        for line in gt_files[0].read_text().strip().split("\n"):
            if line:
                records.append(json.loads(line))

        # Should have state change records for S3
        s3_records = [r for r in records if r.get("resource_type") == "s3"]
        assert len(s3_records) >= 1


class TestS3ArnFormat:
    """Tests for S3 ARN format."""

    def test_bucket_arn_format(
        self,
        simple_scenario: ScenarioConfig,
        output_dir: Path,
    ) -> None:
        """Test S3 bucket ARN follows correct format."""
        director = FluxDirector(scenario=simple_scenario, output_dir=output_dir)

        bucket_arn = director.create_s3_bucket(
            bucket_name="my-test-bucket",
            account_id="123456789012",
            region="us-east-1",
        )

        # S3 bucket ARN format: arn:aws:s3:::{bucket_name}
        # Note: S3 ARNs do not include region or account ID
        assert bucket_arn == "arn:aws:s3:::my-test-bucket"

        resource = director.world.get_resource(bucket_arn)
        assert resource is not None
        assert isinstance(resource, S3BucketResource)
        assert resource.bucket_arn == bucket_arn


class TestS3Decomposition:
    """Tests for S3 price decomposition into structured LineItems with non-unit quantities."""

    def test_price_s3_non_unit_quantities(self, pricing_loader: PricingLoader) -> None:
        """Test that price_s3 returns storage line item with non-unit quantity and cost != rate."""
        items = pricing_loader.price_s3(
            storage_class="STANDARD",
            storage_gb=500.0,
            region="us-east-1",
        )
        assert len(items) == 1
        storage = items[0]
        assert isinstance(storage, LineItem)
        assert storage.unit == "GB-Mo"
        assert storage.quantity == Decimal("500.0") / Decimal("730")
        assert storage.rate == Decimal("0.023")
        assert storage.cost == storage.quantity * storage.rate
        # Non-unit quantity implies cost != rate when quantity != 1
        assert storage.cost != storage.rate
        assert storage.product_attributes["storage_class"] == "STANDARD"
        assert storage.product_attributes["region"] == "us-east-1"
        assert storage.product_attributes["service"] == "s3"

    def test_price_s3_requests_and_data_transfer(self, pricing_loader: PricingLoader) -> None:
        """Test that request and data transfer parameters produce structured LineItems."""
        items = pricing_loader.price_s3(
            storage_class="STANDARD",
            storage_gb=100.0,
            region="us-east-1",
            put_requests=1000,
            get_requests=5000,
            data_transfer_gb=10.0,
        )
        assert len(items) == 4

        # 1. Storage
        assert items[0].usage_type == "TimedStorage-ByteHrs"
        assert items[0].quantity == Decimal("100.0") / Decimal("730")

        # 2. PUT requests
        put_item = items[1]
        assert put_item.usage_type == "Requests-Tier1"
        assert put_item.unit == "Requests"
        assert put_item.quantity == Decimal("1000")
        assert put_item.rate == Decimal("0.005") / Decimal("1000")
        assert put_item.cost == Decimal("0.005")

        # 3. GET requests
        get_item = items[2]
        assert get_item.usage_type == "Requests-Tier2"
        assert get_item.unit == "Requests"
        assert get_item.quantity == Decimal("5000")
        assert get_item.rate == Decimal("0.0004") / Decimal("1000")
        assert get_item.cost == Decimal("0.002")

        # 4. Data transfer
        dt_item = items[3]
        assert dt_item.usage_type == "DataTransfer-Out-Bytes"
        assert dt_item.unit == "GB"
        assert dt_item.quantity == Decimal("10.0")
        assert dt_item.rate == Decimal("0.09")
        assert dt_item.cost == Decimal("0.90")

    def test_price_s3_matches_summing_wrapper(self, pricing_loader: PricingLoader) -> None:
        """Test that summing wrapper get_s3_hourly_price matches sum_line_items."""
        items = pricing_loader.price_s3(
            storage_class="STANDARD_IA",
            storage_gb=250.0,
            region="us-east-1",
            put_requests=2000,
            get_requests=10000,
            data_transfer_gb=5.0,
        )
        wrapper_price = pricing_loader.get_s3_hourly_price(
            storage_class="STANDARD_IA",
            storage_gb=250.0,
            region="us-east-1",
            put_requests=2000,
            get_requests=10000,
            data_transfer_gb=5.0,
        )
        assert abs(sum_line_items(items) - wrapper_price) < 1e-9
