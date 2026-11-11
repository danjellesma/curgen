"""Tests for OpenSearch support in CURGen.

This module tests the OpenSearch domain lifecycle, pricing calculations,
and observer output formats.
"""

from datetime import datetime
from decimal import Decimal
from pathlib import Path

import pytest

from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.models import (
    OpenSearchResource,
    OpenSearchState,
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


class TestOpenSearchModel:
    """Tests for the OpenSearchResource model."""

    def test_opensearch_resource_creation(self) -> None:
        """Test creating an OpenSearchResource with required fields."""
        resource = OpenSearchResource(
            id="arn:aws:es:us-east-1:123456789012:domain/my-domain",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={"Environment": "test"},
            domain_name="my-domain",
            domain_arn="arn:aws:es:us-east-1:123456789012:domain/my-domain",
            engine_version="OpenSearch_2.11",
            instance_type="m5.large.search",
            instance_count=2,
        )

        assert resource.resource_type == "opensearch"
        assert resource.domain_name == "my-domain"
        assert resource.engine_version == "OpenSearch_2.11"
        assert resource.instance_type == "m5.large.search"
        assert resource.instance_count == 2
        assert resource.opensearch_state == OpenSearchState.CREATING

    def test_opensearch_state_enum(self) -> None:
        """Test OpenSearchState enum values."""
        assert OpenSearchState.CREATING.value == "CREATING"
        assert OpenSearchState.ACTIVE.value == "ACTIVE"
        assert OpenSearchState.PROCESSING.value == "PROCESSING"
        assert OpenSearchState.DELETING.value == "DELETING"
        assert OpenSearchState.DELETED.value == "DELETED"

    def test_opensearch_with_dedicated_masters(self) -> None:
        """Test creating OpenSearch with dedicated master nodes."""
        resource = OpenSearchResource(
            id="arn:aws:es:us-east-1:123456789012:domain/prod-domain",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            domain_name="prod-domain",
            domain_arn="arn:aws:es:us-east-1:123456789012:domain/prod-domain",
            instance_type="r5.large.search",
            instance_count=3,
            dedicated_master_enabled=True,
            dedicated_master_type="m5.large.search",
            dedicated_master_count=3,
            ebs_volume_size=200,
        )

        assert resource.dedicated_master_enabled is True
        assert resource.dedicated_master_type == "m5.large.search"
        assert resource.dedicated_master_count == 3
        assert resource.ebs_volume_size == 200


class TestOpenSearchDirector:
    """Tests for OpenSearch operations in FluxDirector."""

    def test_create_opensearch_domain(self, director: FluxDirector) -> None:
        """Test creating an OpenSearch domain."""
        domain_arn = director.create_opensearch_domain(
            domain_name="test-domain",
            engine_version="OpenSearch_2.11",
            instance_type="m5.large.search",
            instance_count=2,
            account_id="123456789012",
            region="us-east-1",
            tags={"Environment": "test"},
        )

        assert domain_arn.startswith("arn:aws:es:")
        assert "test-domain" in domain_arn

        resource = director.world.get_resource(domain_arn)
        assert resource is not None
        assert isinstance(resource, OpenSearchResource)
        assert resource.domain_name == "test-domain"
        assert resource.engine_version == "OpenSearch_2.11"
        assert resource.opensearch_state == OpenSearchState.CREATING

    def test_delete_opensearch_domain(self, director: FluxDirector) -> None:
        """Test deleting an OpenSearch domain."""
        # First create a domain
        domain_arn = director.create_opensearch_domain(
            domain_name="test-domain",
            engine_version="OpenSearch_2.11",
            instance_type="m5.large.search",
            instance_count=2,
            account_id="123456789012",
            region="us-east-1",
        )

        # Run simulation to let it become ACTIVE
        director.env.run(until=200)

        resource = director.world.get_resource(domain_arn)
        assert resource is not None
        assert isinstance(resource, OpenSearchResource)
        assert resource.opensearch_state == OpenSearchState.ACTIVE

        # Now delete it
        result = director.delete_opensearch_domain(domain_arn)
        assert result is True
        assert resource.opensearch_state == OpenSearchState.DELETING

    def test_update_opensearch_domain(self, director: FluxDirector) -> None:
        """Test updating an OpenSearch domain."""
        # Create a domain
        domain_arn = director.create_opensearch_domain(
            domain_name="test-domain",
            engine_version="OpenSearch_2.11",
            instance_type="m5.large.search",
            instance_count=2,
            account_id="123456789012",
            region="us-east-1",
        )

        # Run simulation to let it become ACTIVE
        director.env.run(until=200)

        resource = director.world.get_resource(domain_arn)
        assert isinstance(resource, OpenSearchResource)
        assert resource.opensearch_state == OpenSearchState.ACTIVE

        # Update it
        result = director.update_opensearch_domain(
            domain_arn,
            instance_type="r5.large.search",
            instance_count=3,
            ebs_volume_size=200,
        )
        assert result is True
        assert resource.instance_type == "r5.large.search"
        assert resource.instance_count == 3
        assert resource.ebs_volume_size == 200
        assert resource.opensearch_state == OpenSearchState.PROCESSING


class TestOpenSearchPricing:
    """Tests for OpenSearch pricing calculations."""

    def test_opensearch_hourly_price_basic(self, pricing_loader: PricingLoader) -> None:
        """Test OpenSearch hourly price retrieval for basic configuration."""
        price = pricing_loader.get_opensearch_hourly_price(
            instance_type="m5.large.search",
            instance_count=2,
            ebs_volume_size=100,
            region="us-east-1",
        )
        # 2 x m5.large.search at $0.142/hour = $0.284 + storage cost
        assert price > 0.28
        assert price < 0.32

    def test_opensearch_hourly_price_with_masters(self, pricing_loader: PricingLoader) -> None:
        """Test OpenSearch hourly price with dedicated master nodes."""
        price = pricing_loader.get_opensearch_hourly_price(
            instance_type="r5.large.search",
            instance_count=3,
            ebs_volume_size=200,
            region="us-east-1",
            dedicated_master_enabled=True,
            dedicated_master_type="m5.large.search",
            dedicated_master_count=3,
        )
        # 3 x r5.large.search at $0.186/hour = $0.558
        # + 3 x m5.large.search masters at $0.142/hour = $0.426
        # + storage cost
        # Total should be around $1.0
        assert price > 0.9
        assert price < 1.2

    def test_opensearch_storage_pricing(self, pricing_loader: PricingLoader) -> None:
        """Test that storage is included in OpenSearch pricing."""
        # Small instance, large storage
        price = pricing_loader.get_opensearch_hourly_price(
            instance_type="t3.small.search",
            instance_count=1,
            ebs_volume_size=500,
            region="us-east-1",
        )
        # t3.small.search at $0.036/hour + ~500GB storage
        assert price > 0.036  # Should include storage cost


class TestOpenSearchSelector:
    """Tests for OpenSearch resource selection."""

    def test_select_opensearch_by_domain_name(self, world_state: WorldState) -> None:
        """Test selecting OpenSearch domains by name."""
        # Add a domain
        domain = OpenSearchResource(
            id="arn:aws:es:us-east-1:123456789012:domain/my-domain",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            domain_name="my-domain",
            domain_arn="arn:aws:es:us-east-1:123456789012:domain/my-domain",
        )
        world_state.add_resource(domain)

        # Select by domain_name
        selected = select_resources(world_state, "domain_name=my-domain", 10)
        assert len(selected) == 1
        assert selected[0].id == domain.id

    def test_select_opensearch_by_resource_type(self, world_state: WorldState) -> None:
        """Test selecting OpenSearch domains by resource type."""
        # Add multiple domains
        domain1 = OpenSearchResource(
            id="arn:aws:es:us-east-1:123456789012:domain/domain-1",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            domain_name="domain-1",
            domain_arn="arn:aws:es:us-east-1:123456789012:domain/domain-1",
        )
        domain2 = OpenSearchResource(
            id="arn:aws:es:us-east-1:123456789012:domain/domain-2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            domain_name="domain-2",
            domain_arn="arn:aws:es:us-east-1:123456789012:domain/domain-2",
        )
        world_state.add_resource(domain1)
        world_state.add_resource(domain2)

        # Select by resource_type
        selected = select_resources(world_state, "resource_type=opensearch", 10)
        assert len(selected) == 2


class TestOpenSearchObservers:
    """Tests for OpenSearch observer output."""

    def test_opensearch_cur_records(self, tmp_path: Path, pricing_loader: PricingLoader) -> None:
        """Test that OpenSearch resources generate CUR records."""
        # Create scenario with OpenSearch events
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
            "scripted_events": [
                {
                    "hour": 0,
                    "action": "create_opensearch_domains",
                    "count": 1,
                    "domain_name": "test-domain",
                    "instance_type": "m5.large.search",
                    "instance_count": 2,
                },
            ],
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

        # Run full simulation
        director.run()
        cur_observer.finalize()

        # Check that CUR2 file was created with an OpenSearch line item
        table = read_cur2_table(tmp_path)
        assert table.num_rows > 0
        resource_ids = table.column("line_item_resource_id").to_pylist()
        assert any("test-domain" in rid for rid in resource_ids)


class TestOpenSearchScenarioExecution:
    """Tests for OpenSearch scenario execution."""

    def test_opensearch_scripted_events(self, tmp_path: Path) -> None:
        """Test executing OpenSearch scripted events."""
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
            "scripted_events": [
                {
                    "hour": 0,
                    "action": "create_opensearch_domains",
                    "count": 2,
                    # Note: No domain_name specified, so each gets a unique generated name
                    "engine_version": "OpenSearch_2.11",
                    "instance_type": "m5.large.search",
                    "instance_count": 3,
                    "ebs_volume_size": 200,
                },
                {
                    "hour": 24,
                    "action": "update_opensearch_domains",
                    "count": 1,
                    "instance_count": 5,
                    "selector": "resource_type=opensearch",
                },
            ],
        }
        scenario = ScenarioConfig.model_validate(scenario_data)
        director = FluxDirector(scenario=scenario, output_dir=tmp_path)

        # Run simulation
        director.run()

        # Verify resources were created
        domains = [
            r for r in director.world.resources.values() if isinstance(r, OpenSearchResource)
        ]

        assert len(domains) == 2
        assert director.total_events_executed == 2

    def test_opensearch_delete_scripted_events(self, tmp_path: Path) -> None:
        """Test deleting OpenSearch domains via scripted events."""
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
            "scripted_events": [
                {
                    "hour": 0,
                    "action": "create_opensearch_domains",
                    "count": 1,
                    "domain_name": "temp-domain",
                },
                {
                    "hour": 24,
                    "action": "delete_opensearch_domains",
                    "count": 1,
                    "selector": "resource_type=opensearch",
                },
            ],
        }
        scenario = ScenarioConfig.model_validate(scenario_data)
        director = FluxDirector(scenario=scenario, output_dir=tmp_path)

        # Run simulation
        director.run()

        # Verify resources were created and deleted
        domains = [
            r for r in director.world.resources.values() if isinstance(r, OpenSearchResource)
        ]

        assert len(domains) == 1
        # Domain should be in DELETED state after simulation
        domain = domains[0]
        assert domain.opensearch_state in (
            OpenSearchState.DELETING,
            OpenSearchState.DELETED,
        )


class TestOpenSearchARN:
    """Tests for OpenSearch ARN format."""

    def test_opensearch_arn_format(self, director: FluxDirector) -> None:
        """Test that OpenSearch ARNs follow the correct format."""
        domain_arn = director.create_opensearch_domain(
            domain_name="my-test-domain",
            engine_version="OpenSearch_2.11",
            instance_type="m5.large.search",
            instance_count=2,
            account_id="123456789012",
            region="us-east-1",
        )

        # ARN format: arn:aws:es:{region}:{account}:domain/{domain_name}
        assert domain_arn == "arn:aws:es:us-east-1:123456789012:domain/my-test-domain"


class TestOpenSearchDecomposition:
    """Tests for OpenSearch price decomposition into real LineItems."""

    def test_price_opensearch_without_masters_returns_node_and_storage(
        self, pricing_loader: PricingLoader
    ) -> None:
        """Without dedicated masters, price_opensearch emits data-node and storage items."""
        items = pricing_loader.price_opensearch(
            instance_type="m5.large.search",
            instance_count=2,
            ebs_volume_size=100,
            region="us-east-1",
        )
        assert len(items) == 2
        for item in items:
            assert isinstance(item, LineItem)
            assert isinstance(item.quantity, Decimal)
            assert isinstance(item.rate, Decimal)
            assert item.cost == item.quantity * item.rate

        data_node, storage = items
        assert data_node.usage_type == "ESInstance:m5.large.search"
        assert data_node.unit == "Hrs"
        assert data_node.quantity == Decimal(2)
        assert data_node.rate == Decimal("0.142")

        assert storage.usage_type == "ES:GP3-Storage"
        assert storage.unit == "GB-Mo"
        assert storage.quantity == Decimal(200) / Decimal("730")
        assert storage.rate == Decimal(str(0.122))

    def test_price_opensearch_no_dedicated_master_has_no_master_item(
        self, pricing_loader: PricingLoader
    ) -> None:
        """Without dedicated masters there is no master line item at all."""
        items = pricing_loader.price_opensearch(
            instance_type="m5.large.search",
            instance_count=2,
            ebs_volume_size=100,
            region="us-east-1",
            dedicated_master_enabled=False,
        )
        assert [item.usage_type for item in items] == [
            "ESInstance:m5.large.search",
            "ES:GP3-Storage",
        ]

    def test_price_opensearch_dedicated_master_nonzero(self, pricing_loader: PricingLoader) -> None:
        """With dedicated masters enabled, the master line item bills real quantity/rate."""
        items = pricing_loader.price_opensearch(
            instance_type="r5.large.search",
            instance_count=3,
            ebs_volume_size=200,
            region="us-east-1",
            dedicated_master_enabled=True,
            dedicated_master_type="m5.large.search",
            dedicated_master_count=3,
        )
        master = items[2]
        # Masters bill under the plain instance usage type of their node type.
        assert master.usage_type == "ESInstance:m5.large.search"
        assert master.quantity == Decimal(3)
        assert master.rate == Decimal("0.142")
        assert master.cost == Decimal(3) * Decimal("0.142")

    def test_price_opensearch_matches_summing_wrapper(self, pricing_loader: PricingLoader) -> None:
        """get_opensearch_hourly_price should equal sum_line_items(price_opensearch(...))."""
        cases = [
            {
                "instance_type": "m5.large.search",
                "instance_count": 2,
                "ebs_volume_size": 100,
            },
            {
                "instance_type": "t3.small.search",
                "instance_count": 1,
                "ebs_volume_size": 500,
            },
            {
                "instance_type": "r5.large.search",
                "instance_count": 3,
                "ebs_volume_size": 200,
                "dedicated_master_enabled": True,
                "dedicated_master_type": "m5.large.search",
                "dedicated_master_count": 3,
            },
        ]
        for kwargs in cases:
            items = pricing_loader.price_opensearch(region="us-east-1", **kwargs)
            wrapper_price = pricing_loader.get_opensearch_hourly_price(region="us-east-1", **kwargs)
            assert abs(sum_line_items(items) - wrapper_price) < 1e-9
