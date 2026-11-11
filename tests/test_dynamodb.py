"""Tests for DynamoDB support in CURGen.

This module contains tests for DynamoDB table lifecycle operations including
create, update capacity, and delete, along with pricing calculations and
observer output formats.
"""

import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import pytest

from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.models import (
    DynamoDBBillingMode,
    DynamoDBResource,
    DynamoDBTableClass,
    ResourceState,
)
from curgen.observers.cur2 import CUR2Observer
from curgen.observers.ground_truth import GroundTruthObserver
from curgen.pricing import PricingLoader
from curgen.scenario import AccountConfig, ScenarioConfig, SimulationConfig
from curgen.selector import select_resources
from curgen.world import WorldState


@pytest.fixture
def pricing_loader() -> PricingLoader:
    """Create a pricing loader for tests."""
    return PricingLoader()


@pytest.fixture
def world_state() -> WorldState:
    """Create a world state for tests."""
    return WorldState(seed=42)


@pytest.fixture
def basic_scenario() -> ScenarioConfig:
    """Create a basic scenario configuration for tests."""
    return ScenarioConfig(
        scenario_name="test_dynamodb",
        company="test-company",
        seed=42,
        simulation=SimulationConfig(
            start_date=datetime(2024, 1, 15, 0, 0, 0),
            duration_hours=24,
            accounts=[
                AccountConfig(
                    id="123456789012",
                    name="test-account",
                    regions=["us-east-1"],
                )
            ],
        ),
        scripted_events=[],
    )


@pytest.fixture
def director(basic_scenario: ScenarioConfig, tmp_path: Path) -> FluxDirector:
    """Create a FluxDirector for tests."""
    return FluxDirector(
        scenario=basic_scenario,
        output_dir=tmp_path,
    )


class TestDynamoDBModel:
    """Tests for DynamoDB model."""

    def test_dynamodb_resource_creation(self) -> None:
        """Test creating a DynamoDBResource with default values."""
        resource = DynamoDBResource(
            id="test-table-id",
            resource_type="dynamodb",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.CREATING,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={"Environment": "test"},
            table_name="test-table",
            table_arn="arn:aws:dynamodb:us-east-1:123456789012:table/test-table",
        )

        assert resource.table_name == "test-table"
        assert resource.billing_mode == DynamoDBBillingMode.PROVISIONED
        assert resource.table_class == DynamoDBTableClass.STANDARD
        assert resource.read_capacity_units == 5
        assert resource.write_capacity_units == 5
        assert resource.storage_gb == 1.0

    def test_dynamodb_resource_with_on_demand(self) -> None:
        """Test creating a DynamoDBResource with on-demand billing."""
        resource = DynamoDBResource(
            id="test-table-id",
            resource_type="dynamodb",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            table_name="on-demand-table",
            table_arn="arn:aws:dynamodb:us-east-1:123456789012:table/on-demand-table",
            billing_mode=DynamoDBBillingMode.PAY_PER_REQUEST,
        )

        assert resource.billing_mode == DynamoDBBillingMode.PAY_PER_REQUEST

    def test_dynamodb_states(self) -> None:
        """Test DynamoDB-specific states in ResourceState."""
        assert ResourceState.CREATING.value == "CREATING"
        assert ResourceState.UPDATING.value == "UPDATING"
        assert ResourceState.DELETING.value == "DELETING"


class TestDynamoDBPricing:
    """Tests for DynamoDB pricing calculations."""

    def test_provisioned_pricing(self, pricing_loader: PricingLoader) -> None:
        """Test pricing for provisioned capacity mode."""
        hourly_price = pricing_loader.get_dynamodb_hourly_price(
            billing_mode="PROVISIONED",
            read_capacity_units=10,
            write_capacity_units=10,
            storage_gb=5.0,
            region="us-east-1",
        )

        # Expected: 10 * 0.00065 (WCU) + 10 * 0.00013 (RCU) + 5 * 0.000342 (storage)
        # = 0.0065 + 0.0013 + 0.00171 = 0.00951
        assert hourly_price > 0
        assert hourly_price == pytest.approx(0.00951, rel=0.01)

    def test_on_demand_pricing_reads_request_rates(self, pricing_loader: PricingLoader) -> None:
        """PAY_PER_REQUEST prices read/write request units plus storage."""
        items = pricing_loader.price_dynamodb(
            billing_mode="PAY_PER_REQUEST",
            storage_gb=10.0,
            region="us-east-1",
        )

        assert [item.usage_type for item in items] == [
            "ReadRequestUnits",
            "WriteRequestUnits",
            "TimedStorage-ByteHrs",
        ]
        # Defaults: 5 read and 5 write request units/hour.
        assert items[0].quantity == Decimal("5")
        assert items[0].rate == Decimal("0.125") / Decimal("1000000")
        assert items[1].quantity == Decimal("5")
        assert items[1].rate == Decimal("0.625") / Decimal("1000000")
        assert items[2].quantity == Decimal("10.0")
        assert items[2].rate == Decimal("0.000342")

        hourly_price = pricing_loader.get_dynamodb_hourly_price(
            billing_mode="PAY_PER_REQUEST",
            storage_gb=10.0,
            region="us-east-1",
        )
        expected = 5 / 1_000_000 * 0.125 + 5 / 1_000_000 * 0.625 + 10 * 0.000342
        assert hourly_price == pytest.approx(expected)

    def test_on_demand_pricing_converts_per_million_rates(
        self, pricing_loader: PricingLoader
    ) -> None:
        """A million request units costs the published per-million rate."""
        hourly_price = pricing_loader.get_dynamodb_hourly_price(
            billing_mode="PAY_PER_REQUEST",
            read_capacity_units=1_000_000,
            write_capacity_units=2_000_000,
            storage_gb=0.0,
            region="us-east-1",
        )
        assert hourly_price == pytest.approx(0.125 + 2 * 0.625)

    def test_default_pricing(self, pricing_loader: PricingLoader) -> None:
        """Test default pricing with minimal provisioned table."""
        hourly_price = pricing_loader.get_dynamodb_hourly_price(
            billing_mode="PROVISIONED",
            region="us-east-1",
        )

        # Default: 5 RCU + 5 WCU + 1 GB storage
        # = 5 * 0.00065 + 5 * 0.00013 + 1 * 0.000342 = 0.004242
        assert hourly_price > 0
        assert hourly_price == pytest.approx(0.004242, rel=0.01)


class TestDynamoDBDirector:
    """Tests for DynamoDB operations in FluxDirector."""

    def test_create_table(self, director: FluxDirector) -> None:
        """Test creating a DynamoDB table."""
        table_id = director.create_table(
            table_name="test-table",
            billing_mode="PROVISIONED",
            account_id="123456789012",
            region="us-east-1",
            tags={"Environment": "test"},
            rcu=10,
            wcu=10,
        )

        assert table_id is not None
        resource = director.world.get_resource(table_id)
        assert resource is not None
        assert isinstance(resource, DynamoDBResource)
        assert resource.table_name == "test-table"
        assert resource.billing_mode == DynamoDBBillingMode.PROVISIONED
        assert resource.read_capacity_units == 10
        assert resource.write_capacity_units == 10
        assert resource.state == ResourceState.CREATING

    def test_table_transitions_to_active(self, director: FluxDirector) -> None:
        """Test that a table transitions from CREATING to ACTIVE."""
        table_id = director.create_table(
            table_name="test-table",
            billing_mode="PROVISIONED",
            account_id="123456789012",
            region="us-east-1",
        )

        # Run simulation for 1 minute to allow transition
        director.env.run(until=60)

        resource = director.world.get_resource(table_id)
        assert resource is not None
        assert isinstance(resource, DynamoDBResource)
        assert resource.state == ResourceState.ACTIVE

    def test_delete_table(self, director: FluxDirector) -> None:
        """Test deleting a DynamoDB table."""
        table_id = director.create_table(
            table_name="test-table",
            billing_mode="PROVISIONED",
            account_id="123456789012",
            region="us-east-1",
        )

        # Wait for table to become ACTIVE
        director.env.run(until=60)

        # Delete the table
        result = director.delete_table(table_id)
        assert result is True

        resource = director.world.get_resource(table_id)
        assert resource is not None
        assert isinstance(resource, DynamoDBResource)
        assert resource.state == ResourceState.DELETING

        # Wait for deletion to complete
        director.env.run(until=120)
        assert resource.state == ResourceState.TERMINATED

    def test_delete_non_active_table_fails(self, director: FluxDirector) -> None:
        """Test that deleting a non-active table fails."""
        table_id = director.create_table(
            table_name="test-table",
            billing_mode="PROVISIONED",
            account_id="123456789012",
            region="us-east-1",
        )

        # Table is still CREATING
        result = director.delete_table(table_id)
        assert result is False

    def test_update_table_capacity(self, director: FluxDirector) -> None:
        """Test updating table capacity."""
        table_id = director.create_table(
            table_name="test-table",
            billing_mode="PROVISIONED",
            account_id="123456789012",
            region="us-east-1",
            rcu=5,
            wcu=5,
        )

        # Wait for table to become ACTIVE
        director.env.run(until=60)

        # Update capacity
        result = director.update_table_capacity(table_id, rcu=10, wcu=20)
        assert result is True

        resource = director.world.get_resource(table_id)
        assert resource is not None
        assert isinstance(resource, DynamoDBResource)
        assert resource.state == ResourceState.UPDATING
        assert resource.read_capacity_units == 10
        assert resource.write_capacity_units == 20

        # Wait for update to complete
        director.env.run(until=120)
        assert resource.state == ResourceState.ACTIVE

    def test_update_on_demand_table_fails(self, director: FluxDirector) -> None:
        """Test that updating capacity on on-demand table fails."""
        table_id = director.create_table(
            table_name="test-table",
            billing_mode="PAY_PER_REQUEST",
            account_id="123456789012",
            region="us-east-1",
        )

        # Wait for table to become ACTIVE
        director.env.run(until=60)

        # Try to update capacity - should fail
        result = director.update_table_capacity(table_id, rcu=10)
        assert result is False


class TestDynamoDBSelector:
    """Tests for DynamoDB resource selection."""

    def test_select_by_billing_mode(self, world_state: WorldState) -> None:
        """Test selecting tables by billing mode."""
        # Add two tables with different billing modes
        provisioned_table = DynamoDBResource(
            id="provisioned-table",
            resource_type="dynamodb",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            table_name="provisioned-table",
            table_arn="arn:aws:dynamodb:us-east-1:123456789012:table/provisioned-table",
            billing_mode=DynamoDBBillingMode.PROVISIONED,
        )
        on_demand_table = DynamoDBResource(
            id="on-demand-table",
            resource_type="dynamodb",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            table_name="on-demand-table",
            table_arn="arn:aws:dynamodb:us-east-1:123456789012:table/on-demand-table",
            billing_mode=DynamoDBBillingMode.PAY_PER_REQUEST,
        )

        world_state.add_resource(provisioned_table)
        world_state.add_resource(on_demand_table)

        # Select provisioned tables
        selected = select_resources(world_state, "billing_mode=PROVISIONED", 10)
        assert len(selected) == 1
        assert selected[0].id == "provisioned-table"

    def test_select_by_table_class(self, world_state: WorldState) -> None:
        """Test selecting tables by table class."""
        standard_table = DynamoDBResource(
            id="standard-table",
            resource_type="dynamodb",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            table_name="standard-table",
            table_arn="arn:aws:dynamodb:us-east-1:123456789012:table/standard-table",
            table_class=DynamoDBTableClass.STANDARD,
        )
        ia_table = DynamoDBResource(
            id="ia-table",
            resource_type="dynamodb",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            table_name="ia-table",
            table_arn="arn:aws:dynamodb:us-east-1:123456789012:table/ia-table",
            table_class=DynamoDBTableClass.STANDARD_IA,
        )

        world_state.add_resource(standard_table)
        world_state.add_resource(ia_table)

        # Select standard tables
        selected = select_resources(world_state, "table_class=STANDARD", 10)
        assert len(selected) == 1
        assert selected[0].id == "standard-table"

    def test_select_by_resource_type(self, world_state: WorldState) -> None:
        """Test selecting tables by resource type."""
        table = DynamoDBResource(
            id="test-table",
            resource_type="dynamodb",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            table_name="test-table",
            table_arn="arn:aws:dynamodb:us-east-1:123456789012:table/test-table",
        )
        world_state.add_resource(table)

        selected = select_resources(world_state, "resource_type=dynamodb", 10)
        assert len(selected) == 1
        assert selected[0].resource_type == "dynamodb"


class TestDynamoDBCURObserver:
    """Tests for DynamoDB CUR 2.0 output."""

    def test_dynamodb_cur_row(
        self, director: FluxDirector, tmp_path: Path, basic_scenario: ScenarioConfig
    ) -> None:
        """Test CUR 2.0 output for DynamoDB table."""
        cur_observer = CUR2Observer(
            output_dir=tmp_path,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
            interval_ledger=director.interval_ledger,
            scenario=basic_scenario,
        )
        director.add_observer(cur_observer)

        director.create_table(
            table_name="test-table",
            billing_mode="PROVISIONED",
            account_id="123456789012",
            region="us-east-1",
        )

        # Run the full simulation to trigger hour boundaries
        director.run()

        # Check CUR 2.0 file
        table = read_cur2_table(tmp_path)
        assert table.num_rows > 0
        assert set(table.column("line_item_product_code").to_pylist()) == {"AmazonDynamoDB"}
        product_maps = table.column("product").to_pylist()
        assert any(("billingMode", "PROVISIONED") in entries for entries in product_maps)


class TestDynamoDBGroundTruthObserver:
    """Tests for DynamoDB ground truth output."""

    def test_dynamodb_ground_truth_state_change(
        self, director: FluxDirector, tmp_path: Path
    ) -> None:
        """Test ground truth records for DynamoDB state changes."""
        ground_truth_observer = GroundTruthObserver(
            tmp_path, director.world, director.pricing_loader
        )
        director.add_observer(ground_truth_observer)

        director.create_table(
            table_name="test-table",
            billing_mode="PROVISIONED",
            account_id="123456789012",
            region="us-east-1",
            rcu=10,
            wcu=10,
        )

        # Run simulation to allow transitions
        director.env.run(until=60)

        ground_truth_observer.finalize()

        # Check ground truth file
        gt_files = list((tmp_path / "ground_truth").glob("*.jsonl"))
        assert len(gt_files) > 0

        with gt_files[0].open() as f:
            records = [json.loads(line) for line in f]

        # Should have state change records
        state_changes = [r for r in records if r.get("event_type") == "state_change"]
        assert len(state_changes) > 0

        # Check for DynamoDB-specific fields
        dynamodb_changes = [r for r in state_changes if r.get("resource_type") == "dynamodb"]
        assert len(dynamodb_changes) > 0
        assert "table_name" in dynamodb_changes[0]
        assert "billing_mode" in dynamodb_changes[0]


class TestDynamoDBDecomposition:
    """Tests for DynamoDB price decomposition into structured LineItems."""

    def test_price_dynamodb_provisioned_returns_three_line_items(
        self, pricing_loader: PricingLoader
    ) -> None:
        """Test that PROVISIONED mode returns 3 line items: RCU, WCU, storage."""
        from decimal import Decimal

        from curgen.pricing import LineItem

        items = pricing_loader.price_dynamodb(
            billing_mode="PROVISIONED",
            read_capacity_units=10,
            write_capacity_units=10,
            storage_gb=5.0,
            region="us-east-1",
        )

        assert len(items) == 3
        for item in items:
            assert isinstance(item, LineItem)
            assert isinstance(item.quantity, Decimal)
            assert isinstance(item.rate, Decimal)
            assert item.cost == item.quantity * item.rate

        rcu_item = items[0]
        assert rcu_item.usage_type == "ReadCapacityUnit-Hrs"
        assert rcu_item.quantity == Decimal("10")
        assert rcu_item.cost > Decimal("0")

        wcu_item = items[1]
        assert wcu_item.usage_type == "WriteCapacityUnit-Hrs"
        assert wcu_item.quantity == Decimal("10")
        assert wcu_item.cost > Decimal("0")

        storage_item = items[2]
        assert storage_item.usage_type == "TimedStorage-ByteHrs"
        assert storage_item.quantity == Decimal(str(5.0))
        assert storage_item.cost > Decimal("0")

    def test_price_dynamodb_on_demand_emits_requests_and_storage(
        self, pricing_loader: PricingLoader
    ) -> None:
        """PAY_PER_REQUEST emits read/write request units and storage."""
        items = pricing_loader.price_dynamodb(
            billing_mode="PAY_PER_REQUEST",
            storage_gb=10.0,
            region="us-east-1",
        )

        assert len(items) == 3
        assert [item.usage_type for item in items] == [
            "ReadRequestUnits",
            "WriteRequestUnits",
            "TimedStorage-ByteHrs",
        ]
        assert all(item.cost > 0 for item in items)

    def test_price_dynamodb_matches_summing_wrapper(self, pricing_loader: PricingLoader) -> None:
        """Test that get_dynamodb_hourly_price equals sum of price_dynamodb items."""
        from curgen.pricing import sum_line_items

        items = pricing_loader.price_dynamodb(
            billing_mode="PROVISIONED",
            read_capacity_units=5,
            write_capacity_units=5,
            storage_gb=1.0,
            region="us-east-1",
        )
        wrapper_price = pricing_loader.get_dynamodb_hourly_price(
            billing_mode="PROVISIONED",
            read_capacity_units=5,
            write_capacity_units=5,
            storage_gb=1.0,
            region="us-east-1",
        )
        assert abs(sum_line_items(items) - wrapper_price) < 1e-9
