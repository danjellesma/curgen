"""Tests for Redshift support in CURGen.

This module tests the Redshift cluster lifecycle, pricing calculations,
and observer output formats.
"""

from datetime import datetime
from decimal import Decimal
from pathlib import Path

import pytest

from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.models import (
    RedshiftResource,
    RedshiftState,
    RedshiftStateTransition,
    ResourceState,
)
from curgen.observers.cur2 import CUR2Observer
from curgen.pricing import LineItem, PricingLoader, sum_line_items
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


class TestRedshiftModel:
    """Tests for the RedshiftResource model."""

    def test_redshift_resource_creation(self) -> None:
        """Test creating a RedshiftResource with required fields."""
        resource = RedshiftResource(
            id="arn:aws:redshift:us-east-1:123456789012:cluster:my-cluster",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={"Environment": "test"},
            cluster_identifier="my-cluster",
            cluster_arn="arn:aws:redshift:us-east-1:123456789012:cluster:my-cluster",
            node_type="dc2.large",
            number_of_nodes=2,
            db_name="analytics",
            master_username="admin",
        )

        assert resource.resource_type == "redshift"
        assert resource.cluster_identifier == "my-cluster"
        assert resource.node_type == "dc2.large"
        assert resource.number_of_nodes == 2
        assert resource.db_name == "analytics"
        assert resource.redshift_state == RedshiftState.CREATING

    def test_redshift_state_enum(self) -> None:
        """Test RedshiftState enum values."""
        assert RedshiftState.CREATING.value == "creating"
        assert RedshiftState.AVAILABLE.value == "available"
        assert RedshiftState.MODIFYING.value == "modifying"
        assert RedshiftState.PAUSING.value == "pausing"
        assert RedshiftState.PAUSED.value == "paused"
        assert RedshiftState.RESUMING.value == "resuming"
        assert RedshiftState.DELETING.value == "deleting"
        assert RedshiftState.DELETED.value == "deleted"

    def test_redshift_state_transition(self) -> None:
        """Test RedshiftStateTransition model."""
        transition = RedshiftStateTransition(
            state=RedshiftState.AVAILABLE,
            timestamp=datetime.now(),
        )

        assert transition.state == RedshiftState.AVAILABLE
        assert transition.timestamp is not None

    def test_redshift_defaults(self) -> None:
        """Test RedshiftResource default values."""
        resource = RedshiftResource(
            id="arn:aws:redshift:us-east-1:123456789012:cluster:test",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.CREATING,
            created_at=datetime.now(),
            cluster_identifier="test",
            cluster_arn="arn:aws:redshift:us-east-1:123456789012:cluster:test",
            node_type="dc2.large",
        )

        assert resource.number_of_nodes == 1
        assert resource.db_name == "dev"
        assert resource.master_username == "admin"
        assert resource.encrypted is True
        assert resource.publicly_accessible is False
        assert resource.cluster_subnet_group == "default"
        assert resource.cluster_parameter_group == "default.redshift-1.0"


class TestRedshiftDirector:
    """Tests for Redshift operations in FluxDirector."""

    def test_create_redshift_cluster(self, director: FluxDirector) -> None:
        """Test creating a Redshift cluster."""
        cluster_arn = director.create_redshift_cluster(
            cluster_identifier="test-cluster",
            node_type="dc2.large",
            number_of_nodes=2,
            account_id="123456789012",
            region="us-east-1",
            tags={"Environment": "test"},
        )

        assert cluster_arn.startswith("arn:aws:redshift:")
        assert "test-cluster" in cluster_arn

        resource = director.world.get_resource(cluster_arn)
        assert resource is not None
        assert isinstance(resource, RedshiftResource)
        assert resource.cluster_identifier == "test-cluster"
        assert resource.node_type == "dc2.large"
        assert resource.number_of_nodes == 2
        assert resource.redshift_state == RedshiftState.CREATING

    def test_redshift_cluster_becomes_available(self, director: FluxDirector) -> None:
        """Test that a created cluster transitions to AVAILABLE state."""
        cluster_arn = director.create_redshift_cluster(
            cluster_identifier="test-cluster",
            node_type="dc2.large",
            number_of_nodes=2,
            account_id="123456789012",
            region="us-east-1",
        )

        # Run simulation to let it become AVAILABLE
        director.env.run(until=200)

        resource = director.world.get_resource(cluster_arn)
        assert resource is not None
        assert isinstance(resource, RedshiftResource)
        assert resource.redshift_state == RedshiftState.AVAILABLE
        assert resource.state == ResourceState.ACTIVE

    def test_delete_redshift_cluster(self, director: FluxDirector) -> None:
        """Test deleting a Redshift cluster."""
        # First create a cluster
        cluster_arn = director.create_redshift_cluster(
            cluster_identifier="test-cluster",
            node_type="dc2.large",
            number_of_nodes=2,
            account_id="123456789012",
            region="us-east-1",
        )

        # Run simulation to let it become AVAILABLE
        director.env.run(until=200)

        resource = director.world.get_resource(cluster_arn)
        assert isinstance(resource, RedshiftResource)
        assert resource.redshift_state == RedshiftState.AVAILABLE

        # Now delete it
        result = director.delete_redshift_cluster(cluster_arn)
        assert result is True
        assert resource.redshift_state == RedshiftState.DELETING

    def test_delete_redshift_cluster_requires_available(self, director: FluxDirector) -> None:
        """Test that only AVAILABLE or PAUSED clusters can be deleted."""
        # Create a cluster but don't wait for it to become AVAILABLE
        cluster_arn = director.create_redshift_cluster(
            cluster_identifier="test-cluster",
            node_type="dc2.large",
            number_of_nodes=2,
            account_id="123456789012",
            region="us-east-1",
        )

        resource = director.world.get_resource(cluster_arn)
        assert isinstance(resource, RedshiftResource)
        assert resource.redshift_state == RedshiftState.CREATING

        # Try to delete while still CREATING - should fail
        result = director.delete_redshift_cluster(cluster_arn)
        assert result is False

    def test_pause_redshift_cluster(self, director: FluxDirector) -> None:
        """Test pausing a Redshift cluster."""
        cluster_arn = director.create_redshift_cluster(
            cluster_identifier="test-cluster",
            node_type="dc2.large",
            number_of_nodes=2,
            account_id="123456789012",
            region="us-east-1",
        )

        # Run simulation to let it become AVAILABLE
        director.env.run(until=200)

        resource = director.world.get_resource(cluster_arn)
        assert isinstance(resource, RedshiftResource)
        assert resource.redshift_state == RedshiftState.AVAILABLE

        # Pause the cluster
        result = director.pause_redshift_cluster(cluster_arn)
        assert result is True
        assert resource.redshift_state == RedshiftState.PAUSING

        # Run simulation to let it become PAUSED
        director.env.run(until=400)
        assert resource.redshift_state == RedshiftState.PAUSED
        assert resource.state == ResourceState.STOPPED

    def test_resume_redshift_cluster(self, director: FluxDirector) -> None:
        """Test resuming a paused Redshift cluster."""
        cluster_arn = director.create_redshift_cluster(
            cluster_identifier="test-cluster",
            node_type="dc2.large",
            number_of_nodes=2,
            account_id="123456789012",
            region="us-east-1",
        )

        # Run simulation to let it become AVAILABLE
        director.env.run(until=200)

        resource = director.world.get_resource(cluster_arn)
        assert isinstance(resource, RedshiftResource)

        # Pause the cluster
        director.pause_redshift_cluster(cluster_arn)
        director.env.run(until=400)
        assert resource.redshift_state == RedshiftState.PAUSED

        # Resume the cluster
        result = director.resume_redshift_cluster(cluster_arn)
        assert result is True
        assert resource.redshift_state == RedshiftState.RESUMING

        # Run simulation to let it become AVAILABLE again
        director.env.run(until=600)
        assert resource.redshift_state == RedshiftState.AVAILABLE
        assert resource.state == ResourceState.ACTIVE

    def test_resume_requires_paused(self, director: FluxDirector) -> None:
        """Test that resume only works on PAUSED clusters."""
        cluster_arn = director.create_redshift_cluster(
            cluster_identifier="test-cluster",
            node_type="dc2.large",
            number_of_nodes=2,
            account_id="123456789012",
            region="us-east-1",
        )

        # Run simulation to let it become AVAILABLE
        director.env.run(until=200)

        # Try to resume an AVAILABLE cluster - should fail
        result = director.resume_redshift_cluster(cluster_arn)
        assert result is False


class TestRedshiftPricing:
    """Tests for Redshift pricing calculations."""

    def test_redshift_dc2_large_price(self, pricing_loader: PricingLoader) -> None:
        """Test Redshift dc2.large hourly price."""
        price = pricing_loader.get_redshift_hourly_price(
            node_type="dc2.large",
            number_of_nodes=1,
            region="us-east-1",
        )
        assert price == 0.25

    def test_redshift_dc2_8xlarge_price(self, pricing_loader: PricingLoader) -> None:
        """Test Redshift dc2.8xlarge hourly price."""
        price = pricing_loader.get_redshift_hourly_price(
            node_type="dc2.8xlarge",
            number_of_nodes=1,
            region="us-east-1",
        )
        assert price == 4.80

    def test_redshift_ra3_xlplus_price(self, pricing_loader: PricingLoader) -> None:
        """Test Redshift ra3.xlplus hourly price."""
        price = pricing_loader.get_redshift_hourly_price(
            node_type="ra3.xlplus",
            number_of_nodes=1,
            region="us-east-1",
        )
        assert price == 1.086

    def test_redshift_ra3_4xlarge_price(self, pricing_loader: PricingLoader) -> None:
        """Test Redshift ra3.4xlarge hourly price."""
        price = pricing_loader.get_redshift_hourly_price(
            node_type="ra3.4xlarge",
            number_of_nodes=1,
            region="us-east-1",
        )
        assert price == 3.26

    def test_redshift_ra3_16xlarge_price(self, pricing_loader: PricingLoader) -> None:
        """Test Redshift ra3.16xlarge hourly price."""
        price = pricing_loader.get_redshift_hourly_price(
            node_type="ra3.16xlarge",
            number_of_nodes=1,
            region="us-east-1",
        )
        assert price == 13.04

    def test_redshift_multi_node_pricing(self, pricing_loader: PricingLoader) -> None:
        """Test Redshift pricing with multiple nodes."""
        price = pricing_loader.get_redshift_hourly_price(
            node_type="dc2.large",
            number_of_nodes=4,
            region="us-east-1",
        )
        # 4 nodes at $0.25/hour each = $1.00/hour
        assert price == 1.00

    def test_redshift_unknown_node_type_uses_default(self, pricing_loader: PricingLoader) -> None:
        """Test that unknown node types fall back to default pricing."""
        price = pricing_loader.get_redshift_hourly_price(
            node_type="unknown.type",
            number_of_nodes=1,
            region="us-east-1",
        )
        # Should fall back to dc2.large price
        assert price == 0.25


class TestRedshiftSelector:
    """Tests for Redshift resource selection."""

    def test_select_redshift_by_identifier(self, world_state: WorldState) -> None:
        """Test selecting Redshift clusters by identifier."""
        cluster = RedshiftResource(
            id="arn:aws:redshift:us-east-1:123456789012:cluster:my-cluster",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            cluster_identifier="my-cluster",
            cluster_arn="arn:aws:redshift:us-east-1:123456789012:cluster:my-cluster",
            node_type="dc2.large",
            number_of_nodes=2,
        )
        world_state.add_resource(cluster)

        selected = select_resources(world_state, "cluster_identifier=my-cluster", 10)
        assert len(selected) == 1
        assert selected[0].id == cluster.id

    def test_select_redshift_by_resource_type(self, world_state: WorldState) -> None:
        """Test selecting Redshift clusters by resource type."""
        cluster1 = RedshiftResource(
            id="arn:aws:redshift:us-east-1:123456789012:cluster:cluster-1",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            cluster_identifier="cluster-1",
            cluster_arn="arn:aws:redshift:us-east-1:123456789012:cluster:cluster-1",
            node_type="dc2.large",
            number_of_nodes=2,
        )
        cluster2 = RedshiftResource(
            id="arn:aws:redshift:us-east-1:123456789012:cluster:cluster-2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            cluster_identifier="cluster-2",
            cluster_arn="arn:aws:redshift:us-east-1:123456789012:cluster:cluster-2",
            node_type="ra3.xlplus",
            number_of_nodes=3,
        )
        world_state.add_resource(cluster1)
        world_state.add_resource(cluster2)

        selected = select_resources(world_state, "resource_type=redshift", 10)
        assert len(selected) == 2


class TestRedshiftObservers:
    """Tests for Redshift observer output."""

    def test_redshift_cur_records(self, tmp_path: Path, pricing_loader: PricingLoader) -> None:
        """Test that Redshift resources generate CUR records."""
        scenario_data = {
            "seed": 42,
            "company": "test-company",
            "simulation": {
                "start_date": "2024-01-15T00:00:00Z",
                "duration_hours": 3,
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
        scenario = ScenarioConfig.model_validate(scenario_data)
        director = FluxDirector(scenario=scenario, output_dir=tmp_path)

        cur_observer = CUR2Observer(
            tmp_path,
            director.world,
            pricing_loader,
            interval_ledger=director.interval_ledger,
            scenario=scenario,
        )
        director.add_observer(cur_observer)

        # Create a cluster
        director.create_redshift_cluster(
            cluster_identifier="test-cluster",
            node_type="dc2.large",
            number_of_nodes=2,
            account_id="123456789012",
            region="us-east-1",
        )

        # Run full simulation
        director.run()
        cur_observer.finalize()

        # Check that CUR2 file was created with a Redshift line item
        table = read_cur2_table(tmp_path)
        assert table.num_rows > 0
        resource_ids = table.column("line_item_resource_id").to_pylist()
        assert any("test-cluster" in rid for rid in resource_ids)


class TestRedshiftPauseCost:
    """Tests for Redshift pause/resume cost behavior."""

    def test_paused_cluster_not_billed(self, director: FluxDirector) -> None:
        """Test that paused clusters are not billed via CUR.

        This test verifies that when a Redshift cluster is paused,
        it is not included in CUR billing records.
        """
        # Create a cluster
        cluster_arn = director.create_redshift_cluster(
            cluster_identifier="test-cluster",
            node_type="dc2.large",
            number_of_nodes=2,
            account_id="123456789012",
            region="us-east-1",
        )

        # Run to make cluster available
        director.env.run(until=200)

        resource = director.world.get_resource(cluster_arn)
        assert isinstance(resource, RedshiftResource)
        assert resource.redshift_state == RedshiftState.AVAILABLE

        # Pause the cluster
        director.pause_redshift_cluster(cluster_arn)

        # Run to complete pause
        director.env.run(until=400)
        assert resource.redshift_state == RedshiftState.PAUSED

        # Verify the paused cluster is not in ACTIVE state (which is what CUR checks)
        assert resource.state == ResourceState.STOPPED

        # Verify that get_resources_by_state won't include the paused cluster
        # when looking for ACTIVE resources (used by CUR billing)
        active_resources = director.world.get_resources_by_state(ResourceState.ACTIVE)
        assert cluster_arn not in [r.id for r in active_resources]


class TestRedshiftDeleteFromPaused:
    """Tests for deleting from paused state."""

    def test_delete_paused_cluster(self, director: FluxDirector) -> None:
        """Test that paused clusters can be deleted."""
        cluster_arn = director.create_redshift_cluster(
            cluster_identifier="test-cluster",
            node_type="dc2.large",
            number_of_nodes=2,
            account_id="123456789012",
            region="us-east-1",
        )

        # Run simulation to let it become AVAILABLE
        director.env.run(until=200)

        resource = director.world.get_resource(cluster_arn)
        assert isinstance(resource, RedshiftResource)

        # Pause the cluster
        director.pause_redshift_cluster(cluster_arn)
        director.env.run(until=400)
        assert resource.redshift_state == RedshiftState.PAUSED

        # Delete the paused cluster
        result = director.delete_redshift_cluster(cluster_arn)
        assert result is True
        assert resource.redshift_state == RedshiftState.DELETING

        # Run to complete deletion
        director.env.run(until=600)
        assert resource.redshift_state == RedshiftState.DELETED
        assert resource.state == ResourceState.TERMINATED


class TestRedshiftDecomposition:
    """Tests for Redshift price decomposition into a real per-node LineItem."""

    @pytest.mark.parametrize("number_of_nodes", [1, 3, 8])
    def test_price_redshift_quantity_equals_node_count(
        self, pricing_loader: PricingLoader, number_of_nodes: int
    ) -> None:
        """quantity should be number_of_nodes; rate should be the real per-node rate."""
        items = pricing_loader.price_redshift(
            node_type="dc2.large",
            number_of_nodes=number_of_nodes,
            region="us-east-1",
        )
        assert len(items) == 1
        item = items[0]
        assert isinstance(item, LineItem)
        assert item.usage_type == "Node:dc2.large"
        assert item.unit == "Hrs"
        assert item.quantity == Decimal(number_of_nodes)
        assert item.rate == Decimal("0.25")
        assert item.cost == Decimal(number_of_nodes) * Decimal("0.25")

    def test_price_redshift_unknown_node_type_fallback_decomposed(
        self, pricing_loader: PricingLoader
    ) -> None:
        """Fallback path should still decompose quantity/rate, not pre-multiply."""
        items = pricing_loader.price_redshift(
            node_type="totally.unknown",
            number_of_nodes=4,
            region="us-east-1",
        )
        assert len(items) == 1
        item = items[0]
        assert item.quantity == Decimal(4)
        assert item.rate == Decimal("0.25")

    def test_price_redshift_matches_summing_wrapper(self, pricing_loader: PricingLoader) -> None:
        """get_redshift_hourly_price should equal sum_line_items(price_redshift(...))."""
        for node_type, number_of_nodes in [
            ("dc2.large", 2),
            ("dc2.8xlarge", 1),
            ("ra3.xlplus", 5),
        ]:
            items = pricing_loader.price_redshift(
                node_type=node_type,
                number_of_nodes=number_of_nodes,
                region="us-east-1",
            )
            wrapper_price = pricing_loader.get_redshift_hourly_price(
                node_type=node_type,
                number_of_nodes=number_of_nodes,
                region="us-east-1",
            )
            assert abs(sum_line_items(items) - wrapper_price) < 1e-9
