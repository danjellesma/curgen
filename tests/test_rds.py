"""Tests for RDS support in CURGen.

This module tests the RDS instance lifecycle, pricing calculations,
and observer output formats.
"""

from datetime import datetime
from decimal import Decimal
from pathlib import Path

import pytest

from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.models import (
    RDSResource,
    RDSState,
    RDSStateTransition,
    ResourceState,
)
from curgen.observers.cur2 import CUR2Observer
from curgen.pricing import LineItem, PricingLoader, sum_line_items
from curgen.scenario import ScenarioConfig, ScriptedEvent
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


class TestRDSModel:
    """Tests for the RDSResource model."""

    def test_rds_resource_creation(self) -> None:
        """Test creating an RDSResource with required fields."""
        resource = RDSResource(
            id="arn:aws:rds:us-east-1:123456789012:db:my-database",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={"Environment": "test"},
            db_instance_identifier="my-database",
            db_instance_arn="arn:aws:rds:us-east-1:123456789012:db:my-database",
            db_instance_class="db.m5.large",
            engine="mysql",
        )

        assert resource.resource_type == "rds"
        assert resource.db_instance_identifier == "my-database"
        assert resource.db_instance_class == "db.m5.large"
        assert resource.engine == "mysql"
        assert resource.rds_state == RDSState.CREATING

    def test_rds_state_enum(self) -> None:
        """Test RDSState enum values."""
        assert RDSState.CREATING.value == "creating"
        assert RDSState.AVAILABLE.value == "available"
        assert RDSState.BACKING_UP.value == "backing-up"
        assert RDSState.MODIFYING.value == "modifying"
        assert RDSState.MAINTENANCE.value == "maintenance"
        assert RDSState.REBOOTING.value == "rebooting"
        assert RDSState.STOPPING.value == "stopping"
        assert RDSState.STOPPED.value == "stopped"
        assert RDSState.STARTING.value == "starting"
        assert RDSState.DELETING.value == "deleting"
        assert RDSState.DELETED.value == "deleted"
        assert RDSState.FAILED.value == "failed"

    def test_rds_state_transition(self) -> None:
        """Test RDSStateTransition model."""
        transition = RDSStateTransition(
            state=RDSState.AVAILABLE,
            timestamp=datetime.now(),
        )

        assert transition.state == RDSState.AVAILABLE
        assert transition.timestamp is not None

    def test_rds_defaults(self) -> None:
        """Test RDSResource default values."""
        resource = RDSResource(
            id="arn:aws:rds:us-east-1:123456789012:db:test",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.CREATING,
            created_at=datetime.now(),
            db_instance_identifier="test",
            db_instance_arn="arn:aws:rds:us-east-1:123456789012:db:test",
            db_instance_class="db.t3.micro",
            engine="postgres",
        )

        assert resource.engine_version == "8.0"
        assert resource.allocated_storage == 20
        assert resource.storage_type == "gp2"
        assert resource.iops is None
        assert resource.multi_az is False
        assert resource.publicly_accessible is False
        assert resource.storage_encrypted is True

    def test_rds_with_all_options(self) -> None:
        """Test RDSResource with all optional fields set."""
        resource = RDSResource(
            id="arn:aws:rds:us-east-1:123456789012:db:production-db",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            db_instance_identifier="production-db",
            db_instance_arn="arn:aws:rds:us-east-1:123456789012:db:production-db",
            db_instance_class="db.r5.large",
            engine="postgres",
            engine_version="15.3",
            allocated_storage=500,
            storage_type="io1",
            iops=3000,
            multi_az=True,
            publicly_accessible=False,
            storage_encrypted=True,
        )

        assert resource.engine_version == "15.3"
        assert resource.allocated_storage == 500
        assert resource.storage_type == "io1"
        assert resource.iops == 3000
        assert resource.multi_az is True


class TestRDSDirector:
    """Tests for RDS operations in FluxDirector."""

    def test_create_rds_instance(self, director: FluxDirector) -> None:
        """Test creating an RDS instance."""
        instance_arn = director.create_rds_instance(
            db_instance_identifier="test-database",
            db_instance_class="db.m5.large",
            engine="mysql",
            account_id="123456789012",
            region="us-east-1",
            tags={"Environment": "test"},
        )

        assert instance_arn.startswith("arn:aws:rds:")
        assert "test-database" in instance_arn

        resource = director.world.get_resource(instance_arn)
        assert resource is not None
        assert isinstance(resource, RDSResource)
        assert resource.db_instance_identifier == "test-database"
        assert resource.db_instance_class == "db.m5.large"
        assert resource.engine == "mysql"
        assert resource.rds_state == RDSState.CREATING

    def test_create_rds_instance_with_options(self, director: FluxDirector) -> None:
        """Test creating an RDS instance with all options."""
        instance_arn = director.create_rds_instance(
            db_instance_identifier="production-database",
            db_instance_class="db.r5.large",
            engine="postgres",
            account_id="123456789012",
            region="us-east-1",
            tags={"Environment": "production"},
            engine_version="15.3",
            allocated_storage=500,
            storage_type="io1",
            iops=3000,
            multi_az=True,
            publicly_accessible=False,
            storage_encrypted=True,
        )

        resource = director.world.get_resource(instance_arn)
        assert resource is not None
        assert isinstance(resource, RDSResource)
        assert resource.engine_version == "15.3"
        assert resource.allocated_storage == 500
        assert resource.storage_type == "io1"
        assert resource.iops == 3000
        assert resource.multi_az is True

    def test_rds_instance_becomes_available(self, director: FluxDirector) -> None:
        """Test that a created instance transitions to AVAILABLE state."""
        instance_arn = director.create_rds_instance(
            db_instance_identifier="test-database",
            db_instance_class="db.m5.large",
            engine="mysql",
            account_id="123456789012",
            region="us-east-1",
        )

        # Run simulation to let it become AVAILABLE
        director.env.run(until=200)

        resource = director.world.get_resource(instance_arn)
        assert resource is not None
        assert isinstance(resource, RDSResource)
        assert resource.rds_state == RDSState.AVAILABLE
        assert resource.state == ResourceState.ACTIVE

    def test_delete_rds_instance(self, director: FluxDirector) -> None:
        """Test deleting an RDS instance."""
        # First create an instance
        instance_arn = director.create_rds_instance(
            db_instance_identifier="test-database",
            db_instance_class="db.m5.large",
            engine="mysql",
            account_id="123456789012",
            region="us-east-1",
        )

        # Run simulation to let it become AVAILABLE
        director.env.run(until=200)

        resource = director.world.get_resource(instance_arn)
        assert isinstance(resource, RDSResource)
        assert resource.rds_state == RDSState.AVAILABLE

        # Now delete it
        result = director.delete_rds_instance(instance_arn)
        assert result is True
        assert resource.rds_state == RDSState.DELETING

    def test_delete_rds_instance_requires_available(self, director: FluxDirector) -> None:
        """Test that only AVAILABLE or STOPPED instances can be deleted."""
        # Create an instance but don't wait for it to become AVAILABLE
        instance_arn = director.create_rds_instance(
            db_instance_identifier="test-database",
            db_instance_class="db.m5.large",
            engine="mysql",
            account_id="123456789012",
            region="us-east-1",
        )

        resource = director.world.get_resource(instance_arn)
        assert isinstance(resource, RDSResource)
        assert resource.rds_state == RDSState.CREATING

        # Try to delete while still CREATING - should fail
        result = director.delete_rds_instance(instance_arn)
        assert result is False

    def test_stop_rds_instance(self, director: FluxDirector) -> None:
        """Test stopping an RDS instance."""
        instance_arn = director.create_rds_instance(
            db_instance_identifier="test-database",
            db_instance_class="db.m5.large",
            engine="mysql",
            account_id="123456789012",
            region="us-east-1",
        )

        # Run simulation to let it become AVAILABLE
        director.env.run(until=200)

        resource = director.world.get_resource(instance_arn)
        assert isinstance(resource, RDSResource)
        assert resource.rds_state == RDSState.AVAILABLE

        # Stop the instance
        result = director.stop_rds_instance(instance_arn)
        assert result is True
        assert resource.rds_state == RDSState.STOPPING

        # Run simulation to let it become STOPPED
        director.env.run(until=400)
        assert resource.rds_state == RDSState.STOPPED
        assert resource.state == ResourceState.STOPPED

    def test_start_rds_instance(self, director: FluxDirector) -> None:
        """Test starting a stopped RDS instance."""
        instance_arn = director.create_rds_instance(
            db_instance_identifier="test-database",
            db_instance_class="db.m5.large",
            engine="mysql",
            account_id="123456789012",
            region="us-east-1",
        )

        # Run simulation to let it become AVAILABLE
        director.env.run(until=200)

        resource = director.world.get_resource(instance_arn)
        assert isinstance(resource, RDSResource)

        # Stop the instance
        director.stop_rds_instance(instance_arn)
        director.env.run(until=400)
        assert resource.rds_state == RDSState.STOPPED

        # Start the instance
        result = director.start_rds_instance(instance_arn)
        assert result is True
        assert resource.rds_state == RDSState.STARTING

        # Run simulation to let it become AVAILABLE again
        director.env.run(until=600)
        assert resource.rds_state == RDSState.AVAILABLE
        assert resource.state == ResourceState.ACTIVE

    def test_start_requires_stopped(self, director: FluxDirector) -> None:
        """Test that start only works on STOPPED instances."""
        instance_arn = director.create_rds_instance(
            db_instance_identifier="test-database",
            db_instance_class="db.m5.large",
            engine="mysql",
            account_id="123456789012",
            region="us-east-1",
        )

        # Run simulation to let it become AVAILABLE
        director.env.run(until=200)

        # Try to start an AVAILABLE instance - should fail
        result = director.start_rds_instance(instance_arn)
        assert result is False


class TestRDSPricing:
    """Tests for RDS pricing calculations."""

    def test_rds_mysql_t3_micro_price(self, pricing_loader: PricingLoader) -> None:
        """Test RDS MySQL db.t3.micro hourly price."""
        price = pricing_loader.get_rds_hourly_price(
            engine="mysql",
            db_instance_class="db.t3.micro",
            allocated_storage=20,
            storage_type="gp2",
            region="us-east-1",
        )
        # Instance: $0.017/hr + Storage: (0.115 * 20) / 730 = ~0.00315/hr
        expected_instance = 0.017
        expected_storage = (0.115 * 20) / 730
        expected_total = expected_instance + expected_storage
        assert abs(price - expected_total) < 0.001

    def test_rds_mysql_m5_large_price(self, pricing_loader: PricingLoader) -> None:
        """Test RDS MySQL db.m5.large hourly price."""
        price = pricing_loader.get_rds_hourly_price(
            engine="mysql",
            db_instance_class="db.m5.large",
            allocated_storage=100,
            storage_type="gp2",
            region="us-east-1",
        )
        expected_instance = 0.171
        expected_storage = (0.115 * 100) / 730
        expected_total = expected_instance + expected_storage
        assert abs(price - expected_total) < 0.001

    def test_rds_postgres_m5_large_price(self, pricing_loader: PricingLoader) -> None:
        """Test RDS PostgreSQL db.m5.large hourly price."""
        price = pricing_loader.get_rds_hourly_price(
            engine="postgres",
            db_instance_class="db.m5.large",
            allocated_storage=100,
            storage_type="gp2",
            region="us-east-1",
        )
        expected_instance = 0.178
        expected_storage = (0.115 * 100) / 730
        expected_total = expected_instance + expected_storage
        assert abs(price - expected_total) < 0.001

    def test_rds_multi_az_doubles_price(self, pricing_loader: PricingLoader) -> None:
        """Test that Multi-AZ doubles the instance price."""
        single_az_price = pricing_loader.get_rds_hourly_price(
            engine="mysql",
            db_instance_class="db.m5.large",
            allocated_storage=100,
            storage_type="gp2",
            multi_az=False,
            region="us-east-1",
        )
        multi_az_price = pricing_loader.get_rds_hourly_price(
            engine="mysql",
            db_instance_class="db.m5.large",
            allocated_storage=100,
            storage_type="gp2",
            multi_az=True,
            region="us-east-1",
        )

        # Multi-AZ should roughly double the instance price portion
        storage_cost = (0.115 * 100) / 730
        single_instance_cost = single_az_price - storage_cost
        multi_instance_cost = multi_az_price - storage_cost

        assert abs(multi_instance_cost - (single_instance_cost * 2)) < 0.001

    def test_rds_gp3_storage_price(self, pricing_loader: PricingLoader) -> None:
        """Test RDS gp3 storage pricing."""
        price = pricing_loader.get_rds_hourly_price(
            engine="mysql",
            db_instance_class="db.t3.micro",
            allocated_storage=100,
            storage_type="gp3",
            region="us-east-1",
        )
        expected_instance = 0.017
        expected_storage = (0.115 * 100) / 730  # gp3 is $0.115/GB-month
        expected_total = expected_instance + expected_storage
        assert abs(price - expected_total) < 0.001

    def test_rds_io1_storage_with_iops(self, pricing_loader: PricingLoader) -> None:
        """Test RDS io1 storage pricing with provisioned IOPS."""
        price = pricing_loader.get_rds_hourly_price(
            engine="mysql",
            db_instance_class="db.m5.large",
            allocated_storage=100,
            storage_type="io1",
            iops=3000,
            region="us-east-1",
        )
        expected_instance = 0.171
        expected_storage = (0.125 * 100) / 730  # io1 is $0.125/GB-month
        expected_iops = (0.10 * 3000) / 730  # io1 IOPS is $0.10/IOPS-month
        expected_total = expected_instance + expected_storage + expected_iops
        assert abs(price - expected_total) < 0.001

    def test_rds_oracle_ee_price(self, pricing_loader: PricingLoader) -> None:
        """Test RDS Oracle EE pricing."""
        price = pricing_loader.get_rds_hourly_price(
            engine="oracle-ee",
            db_instance_class="db.m5.large",
            allocated_storage=100,
            storage_type="gp2",
            region="us-east-1",
        )
        expected_instance = 0.171
        expected_storage = (0.115 * 100) / 730
        expected_total = expected_instance + expected_storage
        assert abs(price - expected_total) < 0.001

    def test_rds_sqlserver_ee_price(self, pricing_loader: PricingLoader) -> None:
        """Test RDS SQL Server EE pricing from a licence-included class."""
        price = pricing_loader.get_rds_hourly_price(
            engine="sqlserver-ee",
            db_instance_class="db.m5.xlarge",
            allocated_storage=100,
            storage_type="gp2",
            region="us-east-1",
        )
        expected_instance = 2.336
        expected_storage = (0.115 * 100) / 730
        expected_total = expected_instance + expected_storage
        assert abs(price - expected_total) < 0.001

    def test_rds_sqlserver_ee_omitted_class_never_below_infrastructure(
        self, pricing_loader: PricingLoader
    ) -> None:
        """An omitted licence-excluded class falls back at or above EC2 cost (C5)."""
        items = pricing_loader.price_rds(
            engine="sqlserver-ee",
            db_instance_class="db.m7i.2xlarge",
            allocated_storage=0,
            storage_type="gp2",
            region="us-east-1",
        )
        instance = items[0]
        ec2_price = pricing_loader.get_hourly_price("ec2", "us-east-1", "m7i.2xlarge")
        assert float(instance.rate) >= ec2_price
        assert (
            "rds",
            "us-east-1",
            "sqlserver-ee.db.m7i.2xlarge.hourly_price",
        ) in pricing_loader.fallbacks


class TestRDSSelector:
    """Tests for RDS resource selection."""

    def test_select_rds_by_identifier(self, world_state: WorldState) -> None:
        """Test selecting RDS instances by identifier."""
        instance = RDSResource(
            id="arn:aws:rds:us-east-1:123456789012:db:my-database",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            db_instance_identifier="my-database",
            db_instance_arn="arn:aws:rds:us-east-1:123456789012:db:my-database",
            db_instance_class="db.m5.large",
            engine="mysql",
        )
        world_state.add_resource(instance)

        selected = select_resources(world_state, "db_instance_identifier=my-database", 10)
        assert len(selected) == 1
        assert selected[0].id == instance.id

    def test_select_rds_by_engine(self, world_state: WorldState) -> None:
        """Test selecting RDS instances by engine."""
        mysql_instance = RDSResource(
            id="arn:aws:rds:us-east-1:123456789012:db:mysql-db",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            db_instance_identifier="mysql-db",
            db_instance_arn="arn:aws:rds:us-east-1:123456789012:db:mysql-db",
            db_instance_class="db.m5.large",
            engine="mysql",
        )
        postgres_instance = RDSResource(
            id="arn:aws:rds:us-east-1:123456789012:db:postgres-db",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            db_instance_identifier="postgres-db",
            db_instance_arn="arn:aws:rds:us-east-1:123456789012:db:postgres-db",
            db_instance_class="db.m5.large",
            engine="postgres",
        )
        world_state.add_resource(mysql_instance)
        world_state.add_resource(postgres_instance)

        selected = select_resources(world_state, "engine=mysql", 10)
        assert len(selected) == 1
        assert selected[0].id == mysql_instance.id

    def test_select_rds_by_instance_class(self, world_state: WorldState) -> None:
        """Test selecting RDS instances by instance class."""
        instance1 = RDSResource(
            id="arn:aws:rds:us-east-1:123456789012:db:db-1",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            db_instance_identifier="db-1",
            db_instance_arn="arn:aws:rds:us-east-1:123456789012:db:db-1",
            db_instance_class="db.t3.micro",
            engine="mysql",
        )
        instance2 = RDSResource(
            id="arn:aws:rds:us-east-1:123456789012:db:db-2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            db_instance_identifier="db-2",
            db_instance_arn="arn:aws:rds:us-east-1:123456789012:db:db-2",
            db_instance_class="db.m5.large",
            engine="mysql",
        )
        world_state.add_resource(instance1)
        world_state.add_resource(instance2)

        selected = select_resources(world_state, "db_instance_class=db.m5.large", 10)
        assert len(selected) == 1
        assert selected[0].id == instance2.id

    def test_select_rds_by_resource_type(self, world_state: WorldState) -> None:
        """Test selecting RDS instances by resource type."""
        instance1 = RDSResource(
            id="arn:aws:rds:us-east-1:123456789012:db:db-1",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            db_instance_identifier="db-1",
            db_instance_arn="arn:aws:rds:us-east-1:123456789012:db:db-1",
            db_instance_class="db.m5.large",
            engine="mysql",
        )
        instance2 = RDSResource(
            id="arn:aws:rds:us-east-1:123456789012:db:db-2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            db_instance_identifier="db-2",
            db_instance_arn="arn:aws:rds:us-east-1:123456789012:db:db-2",
            db_instance_class="db.r5.large",
            engine="postgres",
        )
        world_state.add_resource(instance1)
        world_state.add_resource(instance2)

        selected = select_resources(world_state, "resource_type=rds", 10)
        assert len(selected) == 2

    def test_select_rds_by_multi_az(self, world_state: WorldState) -> None:
        """Test selecting RDS instances by Multi-AZ configuration."""
        single_az = RDSResource(
            id="arn:aws:rds:us-east-1:123456789012:db:single-az",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            db_instance_identifier="single-az",
            db_instance_arn="arn:aws:rds:us-east-1:123456789012:db:single-az",
            db_instance_class="db.m5.large",
            engine="mysql",
            multi_az=False,
        )
        multi_az = RDSResource(
            id="arn:aws:rds:us-east-1:123456789012:db:multi-az",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            db_instance_identifier="multi-az",
            db_instance_arn="arn:aws:rds:us-east-1:123456789012:db:multi-az",
            db_instance_class="db.m5.large",
            engine="mysql",
            multi_az=True,
        )
        world_state.add_resource(single_az)
        world_state.add_resource(multi_az)

        selected = select_resources(world_state, "multi_az=true", 10)
        assert len(selected) == 1
        assert selected[0].id == multi_az.id


class TestRDSObservers:
    """Tests for RDS observer output."""

    def test_rds_cur_records(self, tmp_path: Path, pricing_loader: PricingLoader) -> None:
        """Test that RDS resources generate CUR records."""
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

        # Create an instance
        director.create_rds_instance(
            db_instance_identifier="test-database",
            db_instance_class="db.m5.large",
            engine="mysql",
            account_id="123456789012",
            region="us-east-1",
        )

        # Run full simulation
        director.run()
        cur_observer.finalize()

        # Check that CUR2 file was created with an RDS line item
        table = read_cur2_table(tmp_path)
        assert table.num_rows > 0
        resource_ids = table.column("line_item_resource_id").to_pylist()
        assert any("test-database" in rid for rid in resource_ids)


class TestRDSStopCost:
    """Tests for RDS stop/start cost behavior."""

    def test_stopped_instance_not_billed(self, director: FluxDirector) -> None:
        """Test that stopped instances are not billed via CUR.

        This test verifies that when an RDS instance is stopped,
        it is not included in CUR billing records.
        """
        # Create an instance
        instance_arn = director.create_rds_instance(
            db_instance_identifier="test-database",
            db_instance_class="db.m5.large",
            engine="mysql",
            account_id="123456789012",
            region="us-east-1",
        )

        # Run to make instance available
        director.env.run(until=200)

        resource = director.world.get_resource(instance_arn)
        assert isinstance(resource, RDSResource)
        assert resource.rds_state == RDSState.AVAILABLE

        # Stop the instance
        director.stop_rds_instance(instance_arn)

        # Run to complete stop
        director.env.run(until=400)
        assert resource.rds_state == RDSState.STOPPED

        # Verify the stopped instance is not in ACTIVE state (which is what CUR checks)
        assert resource.state == ResourceState.STOPPED

        # Verify that get_resources_by_state won't include the stopped instance
        # when looking for ACTIVE resources (used by CUR billing)
        active_resources = director.world.get_resources_by_state(ResourceState.ACTIVE)
        assert instance_arn not in [r.id for r in active_resources]


class TestRDSDeleteFromStopped:
    """Tests for deleting from stopped state."""

    def test_delete_stopped_instance(self, director: FluxDirector) -> None:
        """Test that stopped instances can be deleted."""
        instance_arn = director.create_rds_instance(
            db_instance_identifier="test-database",
            db_instance_class="db.m5.large",
            engine="mysql",
            account_id="123456789012",
            region="us-east-1",
        )

        # Run simulation to let it become AVAILABLE
        director.env.run(until=200)

        resource = director.world.get_resource(instance_arn)
        assert isinstance(resource, RDSResource)

        # Stop the instance
        director.stop_rds_instance(instance_arn)
        director.env.run(until=400)
        assert resource.rds_state == RDSState.STOPPED

        # Delete the stopped instance
        result = director.delete_rds_instance(instance_arn)
        assert result is True
        assert resource.rds_state == RDSState.DELETING

        # Run to complete deletion
        director.env.run(until=600)
        assert resource.rds_state == RDSState.DELETED
        assert resource.state == ResourceState.TERMINATED


class TestRDSStateTransitions:
    """Tests for RDS state transition tracking."""

    def test_state_transitions_tracked(self, director: FluxDirector) -> None:
        """Test that state transitions are properly tracked."""
        instance_arn = director.create_rds_instance(
            db_instance_identifier="test-database",
            db_instance_class="db.m5.large",
            engine="mysql",
            account_id="123456789012",
            region="us-east-1",
        )

        resource = director.world.get_resource(instance_arn)
        assert isinstance(resource, RDSResource)

        # Initial state
        assert len(resource.state_transitions) == 1
        assert resource.state_transitions[0].state == RDSState.CREATING

        # Run to AVAILABLE
        director.env.run(until=200)
        assert len(resource.state_transitions) == 2
        assert resource.state_transitions[1].state == RDSState.AVAILABLE

        # Stop
        director.stop_rds_instance(instance_arn)
        assert len(resource.state_transitions) == 3
        assert resource.state_transitions[2].state == RDSState.STOPPING

        # Run to STOPPED
        director.env.run(until=400)
        assert len(resource.state_transitions) == 4
        assert resource.state_transitions[3].state == RDSState.STOPPED

        # Start
        director.start_rds_instance(instance_arn)
        assert len(resource.state_transitions) == 5
        assert resource.state_transitions[4].state == RDSState.STARTING

        # Run to AVAILABLE again
        director.env.run(until=600)
        assert len(resource.state_transitions) == 6
        assert resource.state_transitions[5].state == RDSState.AVAILABLE


class TestRDSDecomposition:
    """Tests for RDS price decomposition into >= 4 structured LineItems."""

    def test_price_rds_returns_at_least_four_line_items(
        self, pricing_loader: PricingLoader
    ) -> None:
        """Test that price_rds returns >= 4 line items with multi-component decomposition."""
        items = pricing_loader.price_rds(
            engine="mysql",
            db_instance_class="db.m5.large",
            allocated_storage=100,
            storage_type="gp3",
            iops=4000,
            region="us-east-1",
            backup_storage_gb=50.0,
        )

        assert len(items) >= 4, f"Expected >= 4 line items, got {len(items)}"
        for item in items:
            assert isinstance(item, LineItem)
            assert isinstance(item.quantity, Decimal)
            assert isinstance(item.rate, Decimal)
            assert item.cost == item.quantity * item.rate

        # 1. Compute instance
        compute = items[0]
        assert compute.usage_type == "InstanceUsage:db.m5.large"
        assert compute.operation == "CreateDBInstance"
        assert compute.unit == "Hrs"
        assert compute.quantity == Decimal("1")
        assert compute.rate == Decimal("0.171")
        assert compute.cost == Decimal("0.171")
        assert compute.product_attributes["instanceType"] == "db.m5.large"
        assert compute.product_attributes["engine"] == "mysql"

        # 2. Storage
        storage = items[1]
        assert storage.usage_type == "RDS:GP3-Storage"
        assert storage.operation == "CreateDBInstance"
        assert storage.unit == "GB-Mo"
        assert storage.quantity == Decimal("100") / Decimal("730")
        assert storage.rate == Decimal("0.115")
        assert storage.cost == storage.quantity * storage.rate
        assert storage.cost != storage.rate
        assert storage.product_attributes["volumeType"] == "gp3"

        # 3. IOPS (gp3 custom IOPS: 4000 - 3000 baseline = 1000 provisioned)
        iops = items[2]
        assert iops.usage_type == "RDS:GP3-PIOPS"
        assert iops.operation == "CreateDBInstance"
        assert iops.unit == "IOPS-Mo"
        assert iops.quantity == Decimal("1000") / Decimal("730")
        assert iops.rate == Decimal("0.02")
        assert iops.cost == iops.quantity * iops.rate
        assert iops.cost > Decimal("0")

        # 4. Backup storage
        backup = items[3]
        assert backup.usage_type == "RDS:ChargedBackupUsage"
        assert backup.operation == "CreateDBInstance"
        assert backup.unit == "GB-Mo"
        assert backup.quantity == Decimal("50.0") / Decimal("730")
        assert backup.rate == Decimal("0.095")
        assert backup.cost == backup.quantity * backup.rate
        assert backup.cost > Decimal("0")

    def test_price_rds_matches_summing_wrapper(self, pricing_loader: PricingLoader) -> None:
        """Test that summing wrapper get_rds_hourly_price returns the sum of price_rds items."""
        items = pricing_loader.price_rds(
            engine="mysql",
            db_instance_class="db.t3.micro",
            allocated_storage=20,
            storage_type="gp2",
            region="us-east-1",
        )
        # gp2 includes its IOPS in the per-GB rate, so no IOPS line is emitted.
        assert len(items) == 3
        wrapper_price = pricing_loader.get_rds_hourly_price(
            engine="mysql",
            db_instance_class="db.t3.micro",
            allocated_storage=20,
            storage_type="gp2",
            region="us-east-1",
        )
        assert abs(sum_line_items(items) - wrapper_price) < 1e-9

    def test_price_rds_io1_decomposition(self, pricing_loader: PricingLoader) -> None:
        """Test that io1 decomposition includes provisioned IOPS line item."""
        items = pricing_loader.price_rds(
            engine="postgres",
            db_instance_class="db.r5.large",
            allocated_storage=500,
            storage_type="io1",
            iops=3000,
            region="us-east-1",
        )
        assert len(items) >= 4
        iops_item = items[2]
        assert iops_item.usage_type == "RDS:PIOPS"
        assert iops_item.quantity == Decimal("3000") / Decimal("730")
        assert iops_item.rate == Decimal("0.10")
        assert iops_item.cost > Decimal("0")

    def test_price_rds_multi_az_decomposition(self, pricing_loader: PricingLoader) -> None:
        """Multi-AZ uses AWS's distinct spellings and only doubles the instance rate."""
        single = pricing_loader.price_rds(
            engine="postgres",
            db_instance_class="db.r5.large",
            allocated_storage=100,
            storage_type="gp3",
            iops=4000,
            region="us-east-1",
            backup_storage_gb=50.0,
        )
        multi = pricing_loader.price_rds(
            engine="postgres",
            db_instance_class="db.r5.large",
            allocated_storage=100,
            storage_type="gp3",
            iops=4000,
            multi_az=True,
            region="us-east-1",
            backup_storage_gb=50.0,
        )

        assert [item.usage_type for item in multi] == [
            "Multi-AZUsage:db.r5.large",
            "RDS:Multi-AZ-GP3-Storage",
            "RDS:Multi-AZ-GP3-PIOPS",
            "RDS:ChargedBackupUsage",
        ]
        assert multi[0].rate == single[0].rate * 2
        # Only the spelling changes: every other line keeps its rate and quantity.
        assert [(item.quantity, item.rate) for item in multi[1:]] == [
            (item.quantity, item.rate) for item in single[1:]
        ]

    def test_price_rds_fallback_decomposition(self, pricing_loader: PricingLoader) -> None:
        """Test that fallback RDS pricing decomposes into >= 4 line items."""
        items = pricing_loader.price_rds(
            engine="mysql",
            db_instance_class="db.unknown.class",
            allocated_storage=50,
            storage_type="gp2",
            region="us-east-1",
        )
        # gp2 includes its IOPS in the per-GB rate, so no IOPS line is emitted.
        assert len(items) == 3
        wrapper_price = pricing_loader.get_rds_hourly_price(
            engine="mysql",
            db_instance_class="db.unknown.class",
            allocated_storage=50,
            storage_type="gp2",
            region="us-east-1",
        )
        assert abs(sum_line_items(items) - wrapper_price) < 1e-9


class TestRDSStopStartScriptedEvents:
    """Scenario-level tests for the stop_rds_instances/start_rds_instances actions.

    These exercise the scripted-event dispatch path (scenario.py validation +
    director._execute_scripted_event), not just the underlying
    stop_rds_instance/start_rds_instance director methods (which already have
    direct unit coverage above).
    """

    def test_stop_and_start_actions_pass_scripted_event_validation(self) -> None:
        """stop_rds_instances/start_rds_instances must be accepted by ScriptedEvent."""
        stop_event = ScriptedEvent(
            hour=1,
            action="stop_rds_instances",
            selector="resource_type=rds",
        )
        start_event = ScriptedEvent(
            hour=2,
            action="start_rds_instances",
            selector="resource_type=rds",
        )
        assert stop_event.action == "stop_rds_instances"
        assert start_event.action == "start_rds_instances"

    def test_stop_rds_instances_scripted_event_transitions_state(
        self, director: FluxDirector
    ) -> None:
        """stop_rds_instances scripted event stops an AVAILABLE instance."""
        create_event = ScriptedEvent(
            hour=0,
            action="create_rds_instances",
            count=1,
            db_instance_class="db.t3.medium",
            engine="mysql",
        )
        director._execute_scripted_event(create_event)

        # Let the instance finish creating (become AVAILABLE).
        director.env.run(until=200)

        resources = director.world.get_all_resources()
        rds_resources = [r for r in resources if isinstance(r, RDSResource)]
        assert len(rds_resources) == 1
        resource = rds_resources[0]
        assert resource.rds_state == RDSState.AVAILABLE

        stop_event = ScriptedEvent(
            hour=1,
            action="stop_rds_instances",
            count=1,
            selector="resource_type=rds",
        )
        director._execute_scripted_event(stop_event)
        assert resource.rds_state == RDSState.STOPPING

        director.env.run(until=400)
        assert resource.rds_state == RDSState.STOPPED
        assert resource.state == ResourceState.STOPPED

    def test_start_rds_instances_scripted_event_transitions_state(
        self, director: FluxDirector
    ) -> None:
        """start_rds_instances scripted event restarts a STOPPED instance."""
        create_event = ScriptedEvent(
            hour=0,
            action="create_rds_instances",
            count=1,
            db_instance_class="db.t3.medium",
            engine="mysql",
        )
        director._execute_scripted_event(create_event)
        director.env.run(until=200)

        resources = director.world.get_all_resources()
        rds_resources = [r for r in resources if isinstance(r, RDSResource)]
        assert len(rds_resources) == 1
        resource = rds_resources[0]

        stop_event = ScriptedEvent(
            hour=1,
            action="stop_rds_instances",
            count=1,
            selector="resource_type=rds",
        )
        director._execute_scripted_event(stop_event)
        director.env.run(until=400)
        assert resource.rds_state == RDSState.STOPPED

        start_event = ScriptedEvent(
            hour=2,
            action="start_rds_instances",
            count=1,
            selector="resource_type=rds",
        )
        director._execute_scripted_event(start_event)
        assert resource.rds_state == RDSState.STARTING

        director.env.run(until=600)
        assert resource.rds_state == RDSState.AVAILABLE
        assert resource.state == ResourceState.ACTIVE
