"""Tests for EBS volume support in CURGen.

This module contains unit and integration tests for EBS volume creation,
attachment, detachment, deletion, pricing, and observer output formats.
"""

from __future__ import annotations

import json
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.models import EBSResource, EBSState, ResourceState
from curgen.observers import (
    GroundTruthObserver,
)
from curgen.observers.cur2 import CUR2Observer
from curgen.pricing import PricingLoader
from curgen.scenario import AccountConfig, ScenarioConfig, SimulationConfig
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
        scripted_events=[],
    )


@pytest.fixture
def output_dir() -> Path:
    """Create a temporary output directory."""
    with tempfile.TemporaryDirectory() as tmpdir:
        yield Path(tmpdir)


class TestEBSPricing:
    """Tests for EBS volume pricing calculations."""

    def test_gp3_base_price(self, pricing_loader: PricingLoader) -> None:
        """Test gp3 base price calculation."""
        # gp3: $0.08/GB-month, 100GB = $8/month = ~$0.01096/hour
        hourly_price = pricing_loader.get_ebs_hourly_price(
            volume_type="gp3",
            size_gb=100,
            region="us-east-1",
        )
        expected = (0.08 * 100) / 730.0
        assert abs(hourly_price - expected) < 0.0001

    def test_gp3_with_extra_iops(self, pricing_loader: PricingLoader) -> None:
        """Test gp3 price with provisioned IOPS above baseline."""
        # gp3: base + 1000 extra IOPS at $0.005/IOPS-month
        hourly_price = pricing_loader.get_ebs_hourly_price(
            volume_type="gp3",
            size_gb=100,
            iops=4000,  # 1000 over baseline of 3000
            region="us-east-1",
        )
        base_storage = (0.08 * 100) / 730.0
        extra_iops_cost = (1000 * 0.005) / 730.0
        expected = base_storage + extra_iops_cost
        assert abs(hourly_price - expected) < 0.0001

    def test_gp3_with_extra_throughput(self, pricing_loader: PricingLoader) -> None:
        """Test gp3 price with provisioned throughput above baseline."""
        # gp3: base + 75 extra MB/s at $0.04/MB/s-month
        hourly_price = pricing_loader.get_ebs_hourly_price(
            volume_type="gp3",
            size_gb=100,
            throughput=200,  # 75 over baseline of 125
            region="us-east-1",
        )
        base_storage = (0.08 * 100) / 730.0
        extra_throughput_cost = (75 * 0.04) / 730.0
        expected = base_storage + extra_throughput_cost
        assert abs(hourly_price - expected) < 0.0001

    def test_gp2_price(self, pricing_loader: PricingLoader) -> None:
        """Test gp2 price calculation."""
        # gp2: $0.10/GB-month, 100GB = $10/month
        hourly_price = pricing_loader.get_ebs_hourly_price(
            volume_type="gp2",
            size_gb=100,
            region="us-east-1",
        )
        expected = (0.10 * 100) / 730.0
        assert abs(hourly_price - expected) < 0.0001

    def test_io1_price_with_iops(self, pricing_loader: PricingLoader) -> None:
        """Test io1 price with provisioned IOPS."""
        # io1: $0.125/GB-month + $0.065/IOPS-month
        hourly_price = pricing_loader.get_ebs_hourly_price(
            volume_type="io1",
            size_gb=100,
            iops=3000,
            region="us-east-1",
        )
        storage_cost = (0.125 * 100) / 730.0
        iops_cost = (3000 * 0.065) / 730.0
        expected = storage_cost + iops_cost
        assert abs(hourly_price - expected) < 0.0001

    def test_st1_price(self, pricing_loader: PricingLoader) -> None:
        """Test st1 (throughput optimized HDD) price."""
        # st1: $0.045/GB-month
        hourly_price = pricing_loader.get_ebs_hourly_price(
            volume_type="st1",
            size_gb=500,
            region="us-east-1",
        )
        expected = (0.045 * 500) / 730.0
        assert abs(hourly_price - expected) < 0.0001

    def test_sc1_price(self, pricing_loader: PricingLoader) -> None:
        """Test sc1 (cold HDD) price."""
        # sc1: $0.015/GB-month
        hourly_price = pricing_loader.get_ebs_hourly_price(
            volume_type="sc1",
            size_gb=500,
            region="us-east-1",
        )
        expected = (0.015 * 500) / 730.0
        assert abs(hourly_price - expected) < 0.0001


class TestEBSVolumeLifecycle:
    """Tests for EBS volume lifecycle operations."""

    def test_create_volume(
        self,
        simple_scenario: ScenarioConfig,
        output_dir: Path,
    ) -> None:
        """Test creating an EBS volume."""
        director = FluxDirector(scenario=simple_scenario, output_dir=output_dir)

        volume_id = director.create_volume(
            volume_type="gp3",
            size_gb=100,
            account_id="123456789012",
            region="us-east-1",
            tags={"Name": "test-volume"},
        )

        assert volume_id.startswith("vol-")
        resource = director.world.get_resource(volume_id)
        assert resource is not None
        assert isinstance(resource, EBSResource)
        assert resource.volume_type == "gp3"
        assert resource.size_gb == 100
        assert resource.ebs_state == EBSState.CREATING
        assert resource.tags["Name"] == "test-volume"

    def test_volume_transitions_to_available(
        self,
        simple_scenario: ScenarioConfig,
        output_dir: Path,
    ) -> None:
        """Test that volume transitions from CREATING to AVAILABLE."""
        director = FluxDirector(scenario=simple_scenario, output_dir=output_dir)

        volume_id = director.create_volume(
            volume_type="gp3",
            size_gb=100,
            account_id="123456789012",
            region="us-east-1",
        )

        # Run simulation for a short time to allow transition
        director.env.run(until=60)  # 60 seconds

        resource = director.world.get_resource(volume_id)
        assert resource is not None
        assert isinstance(resource, EBSResource)
        assert resource.ebs_state == EBSState.AVAILABLE

    def test_attach_volume(
        self,
        simple_scenario: ScenarioConfig,
        output_dir: Path,
    ) -> None:
        """Test attaching an EBS volume to an EC2 instance."""
        director = FluxDirector(scenario=simple_scenario, output_dir=output_dir)

        # Create an instance and a volume
        instance_id = director.launch_instance(
            instance_type="t3.micro",
            account_id="123456789012",
            region="us-east-1",
        )
        volume_id = director.create_volume(
            volume_type="gp3",
            size_gb=100,
            account_id="123456789012",
            region="us-east-1",
        )

        # Run simulation to let them become ready
        director.env.run(until=120)

        # Attach the volume
        result = director.attach_volume(volume_id, instance_id)
        assert result is True

        volume = director.world.get_resource(volume_id)
        assert isinstance(volume, EBSResource)
        assert volume.ebs_state == EBSState.IN_USE
        assert volume.attached_instance_id == instance_id

    def test_detach_volume(
        self,
        simple_scenario: ScenarioConfig,
        output_dir: Path,
    ) -> None:
        """Test detaching an EBS volume from an EC2 instance."""
        director = FluxDirector(scenario=simple_scenario, output_dir=output_dir)

        # Create and attach
        instance_id = director.launch_instance(
            instance_type="t3.micro",
            account_id="123456789012",
            region="us-east-1",
        )
        volume_id = director.create_volume(
            volume_type="gp3",
            size_gb=100,
            account_id="123456789012",
            region="us-east-1",
        )
        director.env.run(until=120)
        director.attach_volume(volume_id, instance_id)

        # Detach
        result = director.detach_volume(volume_id)
        assert result is True

        volume = director.world.get_resource(volume_id)
        assert isinstance(volume, EBSResource)
        assert volume.ebs_state == EBSState.AVAILABLE
        assert volume.attached_instance_id is None

    def test_delete_volume(
        self,
        simple_scenario: ScenarioConfig,
        output_dir: Path,
    ) -> None:
        """Test deleting an EBS volume."""
        director = FluxDirector(scenario=simple_scenario, output_dir=output_dir)

        volume_id = director.create_volume(
            volume_type="gp3",
            size_gb=100,
            account_id="123456789012",
            region="us-east-1",
        )
        director.env.run(until=60)  # Wait for AVAILABLE

        # Delete
        result = director.delete_volume(volume_id)
        assert result is True

        volume = director.world.get_resource(volume_id)
        assert isinstance(volume, EBSResource)
        assert volume.ebs_state == EBSState.DELETING

        # Run to complete deletion
        director.env.run(until=120)
        assert volume.ebs_state == EBSState.DELETED
        assert volume.state == ResourceState.TERMINATED

    def test_cannot_delete_attached_volume(
        self,
        simple_scenario: ScenarioConfig,
        output_dir: Path,
    ) -> None:
        """Test that attached volumes cannot be deleted."""
        director = FluxDirector(scenario=simple_scenario, output_dir=output_dir)

        instance_id = director.launch_instance(
            instance_type="t3.micro",
            account_id="123456789012",
            region="us-east-1",
        )
        volume_id = director.create_volume(
            volume_type="gp3",
            size_gb=100,
            account_id="123456789012",
            region="us-east-1",
        )
        director.env.run(until=120)
        director.attach_volume(volume_id, instance_id)

        # Try to delete attached volume
        result = director.delete_volume(volume_id)
        assert result is False  # Should fail


class TestEBSSelector:
    """Tests for EBS resource selection."""

    def test_select_by_volume_type(
        self,
        simple_scenario: ScenarioConfig,
        output_dir: Path,
    ) -> None:
        """Test selecting volumes by volume type."""
        director = FluxDirector(scenario=simple_scenario, output_dir=output_dir)

        # Create volumes of different types
        director.create_volume(
            volume_type="gp3",
            size_gb=100,
            account_id="123456789012",
            region="us-east-1",
        )
        director.create_volume(
            volume_type="gp2",
            size_gb=100,
            account_id="123456789012",
            region="us-east-1",
        )
        director.create_volume(
            volume_type="gp3",
            size_gb=200,
            account_id="123456789012",
            region="us-east-1",
        )

        director.env.run(until=60)

        # Select only gp3 volumes
        selected = select_resources(director.world, "volume_type=gp3", 10)
        assert len(selected) == 2
        for resource in selected:
            assert isinstance(resource, EBSResource)
            assert resource.volume_type == "gp3"

    def test_select_by_resource_type(
        self,
        simple_scenario: ScenarioConfig,
        output_dir: Path,
    ) -> None:
        """Test selecting all EBS resources by resource type."""
        director = FluxDirector(scenario=simple_scenario, output_dir=output_dir)

        # Create an instance and volumes
        director.launch_instance(
            instance_type="t3.micro",
            account_id="123456789012",
            region="us-east-1",
        )
        director.create_volume(
            volume_type="gp3",
            size_gb=100,
            account_id="123456789012",
            region="us-east-1",
        )
        director.create_volume(
            volume_type="gp2",
            size_gb=100,
            account_id="123456789012",
            region="us-east-1",
        )

        director.env.run(until=60)

        # Select only EBS resources
        selected = select_resources(director.world, "resource_type=ebs", 10)
        assert len(selected) == 2
        for resource in selected:
            assert isinstance(resource, EBSResource)


class TestEBSObservers:
    """Tests for EBS observer output formats."""

    def test_cur_ebs_line_items(
        self,
        simple_scenario: ScenarioConfig,
        output_dir: Path,
    ) -> None:
        """Test CUR2 generates EBS line items."""
        director = FluxDirector(scenario=simple_scenario, output_dir=output_dir)
        cur_observer = CUR2Observer(
            output_dir=output_dir,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
            interval_ledger=director.interval_ledger,
            scenario=simple_scenario,
        )
        director.add_observer(cur_observer)

        director.create_volume(
            volume_type="gp3",
            size_gb=100,
            account_id="123456789012",
            region="us-east-1",
        )

        # Run for 2 hours to generate CUR entries
        director.env.process(director._hour_tick_process())
        director.env.run(until=2 * 3600)
        director.close_billing_intervals(simple_scenario.simulation.start_date + timedelta(hours=2))
        cur_observer.finalize()

        # Check CUR2 output
        table = read_cur2_table(output_dir)
        assert table.num_rows > 0
        assert set(table.column("line_item_product_code").to_pylist()) == {"AmazonEC2"}
        product_maps = table.column("product").to_pylist()
        assert any(dict(m).get("volumeType") == "gp3" for m in product_maps)

    def test_ebs_rows_bill_under_amazon_ec2(
        self,
        simple_scenario: ScenarioConfig,
        output_dir: Path,
    ) -> None:
        """EBS bills under AmazonEC2 with product family Storage, as in AWS (#53a)."""
        director = FluxDirector(scenario=simple_scenario, output_dir=output_dir)
        cur_observer = CUR2Observer(
            output_dir=output_dir,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
            interval_ledger=director.interval_ledger,
            scenario=simple_scenario,
        )
        director.add_observer(cur_observer)

        director.create_volume(
            volume_type="gp3",
            size_gb=100,
            account_id="123456789012",
            region="us-east-1",
        )

        director.env.process(director._hour_tick_process())
        director.env.run(until=2 * 3600)
        director.close_billing_intervals(simple_scenario.simulation.start_date + timedelta(hours=2))
        cur_observer.finalize()

        table = read_cur2_table(output_dir)
        ebs_rows = [row for row in table.to_pylist() if "EBS:" in row["line_item_usage_type"]]
        assert ebs_rows
        for row in ebs_rows:
            assert row["line_item_product_code"] == "AmazonEC2"
            assert row["product_servicecode"] == "AmazonEC2"
            assert row["product_product_family"] == "Storage"
            product_map = dict(row["product"])
            assert product_map["servicecode"] == "AmazonEC2"
            assert product_map["productFamily"] == "Storage"

    def test_ground_truth_ebs_cost_tracking(
        self,
        simple_scenario: ScenarioConfig,
        output_dir: Path,
    ) -> None:
        """Test ground truth tracks EBS costs."""
        director = FluxDirector(scenario=simple_scenario, output_dir=output_dir)
        ground_truth_observer = GroundTruthObserver(
            output_dir=output_dir,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
        )
        director.add_observer(ground_truth_observer)

        director.create_volume(
            volume_type="gp3",
            size_gb=100,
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

        # Should have state change records for EBS
        ebs_records = [r for r in records if r.get("resource_type") == "ebs"]
        assert len(ebs_records) >= 1


class TestEBSWithIOPSAndThroughput:
    """Tests for EBS volumes with provisioned IOPS and throughput."""

    def test_create_gp3_with_custom_iops(
        self,
        simple_scenario: ScenarioConfig,
        output_dir: Path,
    ) -> None:
        """Test creating gp3 with custom IOPS."""
        director = FluxDirector(scenario=simple_scenario, output_dir=output_dir)

        volume_id = director.create_volume(
            volume_type="gp3",
            size_gb=100,
            account_id="123456789012",
            region="us-east-1",
            iops=5000,
            throughput=250,
        )

        resource = director.world.get_resource(volume_id)
        assert isinstance(resource, EBSResource)
        assert resource.iops == 5000
        assert resource.throughput == 250

    def test_create_io1_with_high_iops(
        self,
        simple_scenario: ScenarioConfig,
        output_dir: Path,
    ) -> None:
        """Test creating io1 with high IOPS."""
        director = FluxDirector(scenario=simple_scenario, output_dir=output_dir)

        volume_id = director.create_volume(
            volume_type="io1",
            size_gb=500,
            account_id="123456789012",
            region="us-east-1",
            iops=10000,
        )

        resource = director.world.get_resource(volume_id)
        assert isinstance(resource, EBSResource)
        assert resource.volume_type == "io1"
        assert resource.iops == 10000


class TestEBSDecomposition:
    """Tests for EBS price decomposition into structured LineItems."""

    def test_price_ebs_gp3_returns_three_line_items(self, pricing_loader: PricingLoader) -> None:
        """Test that price_ebs returns 3 line items: storage, IOPS, throughput."""
        from decimal import Decimal

        from curgen.pricing import LineItem

        items = pricing_loader.price_ebs(
            volume_type="gp3",
            size_gb=100,
            iops=4000,
            throughput=200,
            region="us-east-1",
        )

        assert len(items) == 3
        for item in items:
            assert isinstance(item, LineItem)
            assert isinstance(item.quantity, Decimal)
            assert isinstance(item.rate, Decimal)
            assert item.cost == item.quantity * item.rate

        storage = items[0]
        assert storage.usage_type == "EBS:VolumeUsage.gp3"
        assert storage.quantity == Decimal("100") / Decimal("730")
        assert storage.cost > Decimal("0")

        iops_item = items[1]
        assert iops_item.usage_type == "EBS:VolumeP-IOPS.gp3"
        # 4000 - 3000 baseline = 1000 extra IOPS
        assert iops_item.quantity == Decimal("1000") / Decimal("730")
        assert iops_item.cost > Decimal("0")

        throughput_item = items[2]
        assert throughput_item.usage_type == "EBS:VolumeP-Throughput.gp3"
        # 200 - 125 baseline = 75 extra MB/s
        assert throughput_item.quantity == Decimal("75") / Decimal("730")
        assert throughput_item.cost > Decimal("0")

    def test_price_ebs_gp2_no_iops_returns_zero_iops_and_throughput(
        self, pricing_loader: PricingLoader
    ) -> None:
        """gp2 bills no IOPS or throughput, so only the storage item is emitted."""
        from decimal import Decimal

        items = pricing_loader.price_ebs(
            volume_type="gp2",
            size_gb=100,
            region="us-east-1",
        )

        assert len(items) == 1
        assert items[0].usage_type == "EBS:VolumeUsage.gp2"
        assert items[0].cost > Decimal("0")

    def test_price_ebs_matches_summing_wrapper(self, pricing_loader: PricingLoader) -> None:
        """Test that get_ebs_hourly_price equals sum of price_ebs items."""
        from curgen.pricing import sum_line_items

        items = pricing_loader.price_ebs(
            volume_type="io1",
            size_gb=500,
            iops=10000,
            region="us-east-1",
        )
        wrapper_price = pricing_loader.get_ebs_hourly_price(
            volume_type="io1",
            size_gb=500,
            iops=10000,
            region="us-east-1",
        )
        assert abs(sum_line_items(items) - wrapper_price) < 1e-9
