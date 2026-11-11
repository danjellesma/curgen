"""Tests for API Gateway support in CURGen.

This module tests the API Gateway resource lifecycle, pricing calculations,
and observer output formats.
"""

import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import pytest

from curgen.billing_interval import IntervalLedger
from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.models import (
    APIGatewayEndpointType,
    APIGatewayResource,
    APIGatewayState,
    APIGatewayStateTransition,
    APIGatewayType,
    ResourceState,
)
from curgen.observers.cur2 import CUR2Observer
from curgen.observers.ground_truth import GroundTruthObserver
from curgen.pricing import PricingLoader, sum_line_items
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


class TestAPIGatewayModel:
    """Tests for the APIGatewayResource model."""

    def test_apigateway_resource_creation(self) -> None:
        """Test creating an APIGatewayResource with required fields."""
        resource = APIGatewayResource(
            id="apigw-abc123def4",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={"Environment": "test"},
            api_id="abc123def4",
            api_arn="arn:aws:apigateway:us-east-1::/restapis/abc123def4",
            api_name="my-rest-api",
            api_type="REST",
            endpoint_type="REGIONAL",
            monthly_requests=1000000,
        )

        assert resource.resource_type == "apigateway"
        assert resource.api_id == "abc123def4"
        assert resource.api_name == "my-rest-api"
        assert resource.api_type == "REST"
        assert resource.endpoint_type == "REGIONAL"
        assert resource.monthly_requests == 1000000
        assert resource.api_state == APIGatewayState.CREATING

    def test_apigateway_state_enum(self) -> None:
        """Test APIGatewayState enum values."""
        assert APIGatewayState.CREATING.value == "CREATING"
        assert APIGatewayState.ACTIVE.value == "ACTIVE"
        assert APIGatewayState.UPDATING.value == "UPDATING"
        assert APIGatewayState.DELETING.value == "DELETING"
        assert APIGatewayState.DELETED.value == "DELETED"

    def test_apigateway_type_literal(self) -> None:
        """Test APIGatewayType literal values."""
        valid_types: list[APIGatewayType] = ["REST", "HTTP", "WEBSOCKET"]
        for api_type in valid_types:
            resource = APIGatewayResource(
                id="apigw-test",
                account_id="123456789012",
                region="us-east-1",
                state=ResourceState.ACTIVE,
                created_at=datetime.now(),
                tags={},
                api_id="test123",
                api_arn="arn:aws:apigateway:us-east-1::/apis/test123",
                api_name="test-api",
                api_type=api_type,
            )
            assert resource.api_type == api_type

    def test_apigateway_endpoint_type_literal(self) -> None:
        """Test APIGatewayEndpointType literal values."""
        valid_endpoint_types: list[APIGatewayEndpointType] = [
            "REGIONAL",
            "EDGE",
            "PRIVATE",
        ]
        for endpoint_type in valid_endpoint_types:
            resource = APIGatewayResource(
                id="apigw-test",
                account_id="123456789012",
                region="us-east-1",
                state=ResourceState.ACTIVE,
                created_at=datetime.now(),
                tags={},
                api_id="test123",
                api_arn="arn:aws:apigateway:us-east-1::/apis/test123",
                api_name="test-api",
                api_type="REST",
                endpoint_type=endpoint_type,
            )
            assert resource.endpoint_type == endpoint_type

    def test_apigateway_monthly_requests_validation(self) -> None:
        """Test monthly_requests field validation."""
        # Valid monthly requests
        resource = APIGatewayResource(
            id="apigw-test",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={},
            api_id="test123",
            api_arn="arn:aws:apigateway:us-east-1::/apis/test123",
            api_name="test-api",
            api_type="REST",
            monthly_requests=0,
        )
        assert resource.monthly_requests == 0

        # Large monthly requests
        resource = APIGatewayResource(
            id="apigw-test",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={},
            api_id="test123",
            api_arn="arn:aws:apigateway:us-east-1::/apis/test123",
            api_name="test-api",
            api_type="REST",
            monthly_requests=100000000,
        )
        assert resource.monthly_requests == 100000000

    def test_apigateway_state_transitions(self) -> None:
        """Test state transitions list in APIGatewayResource."""
        now = datetime.now()
        resource = APIGatewayResource(
            id="apigw-test",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=now,
            tags={},
            api_id="test123",
            api_arn="arn:aws:apigateway:us-east-1::/apis/test123",
            api_name="test-api",
            api_type="REST",
        )

        # Add state transitions
        resource.state_transitions.append(
            APIGatewayStateTransition(state=APIGatewayState.CREATING, timestamp=now)
        )
        resource.state_transitions.append(
            APIGatewayStateTransition(state=APIGatewayState.ACTIVE, timestamp=now)
        )

        assert len(resource.state_transitions) == 2
        assert resource.state_transitions[0].state == APIGatewayState.CREATING
        assert resource.state_transitions[1].state == APIGatewayState.ACTIVE

    def test_apigateway_default_values(self) -> None:
        """Test APIGatewayResource default values."""
        resource = APIGatewayResource(
            id="apigw-test",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={},
            api_id="test123",
            api_arn="arn:aws:apigateway:us-east-1::/apis/test123",
            api_name="test-api",
            api_type="REST",
        )

        assert resource.resource_type == "apigateway"
        assert resource.endpoint_type == "REGIONAL"
        assert resource.monthly_requests == 1000000
        assert resource.api_state == APIGatewayState.CREATING
        assert resource.state_transitions == []


class TestAPIGatewayPricing:
    """Tests for API Gateway pricing calculations."""

    def test_get_apigateway_hourly_price_rest(self, pricing_loader: PricingLoader) -> None:
        """Test API Gateway REST API hourly price calculation."""
        price = pricing_loader.get_apigateway_hourly_price(
            api_type="REST",
            monthly_requests=1000000,
        )
        assert price >= 0.0

    def test_get_apigateway_hourly_price_http(self, pricing_loader: PricingLoader) -> None:
        """Test API Gateway HTTP API hourly price calculation."""
        price = pricing_loader.get_apigateway_hourly_price(
            api_type="HTTP",
            monthly_requests=1000000,
        )
        assert price >= 0.0

    def test_get_apigateway_hourly_price_websocket(self, pricing_loader: PricingLoader) -> None:
        """Test API Gateway WebSocket API hourly price calculation."""
        price = pricing_loader.get_apigateway_hourly_price(
            api_type="WEBSOCKET",
            monthly_requests=1000000,
        )
        assert price >= 0.0

    def test_apigateway_price_scales_with_requests(self, pricing_loader: PricingLoader) -> None:
        """Test that API Gateway price increases with monthly requests."""
        price_low = pricing_loader.get_apigateway_hourly_price(
            api_type="REST",
            monthly_requests=100000,
        )
        price_high = pricing_loader.get_apigateway_hourly_price(
            api_type="REST",
            monthly_requests=10000000,
        )

        assert price_high > price_low


class TestAPIGatewayDecomposition:
    """Tests for API Gateway price decomposition into real-unit LineItems."""

    @pytest.mark.parametrize("api_type", ["REST", "HTTP"])
    def test_price_apigateway_single_line_item_real_units(
        self, pricing_loader: PricingLoader, api_type: str
    ) -> None:
        items = pricing_loader.price_apigateway(api_type=api_type, monthly_requests=2_000_000)
        assert len(items) == 1
        item = items[0]
        assert (
            item.usage_type
            == {
                "REST": "USE1-ApiGatewayRequest",
                "HTTP": "USE1-ApiGatewayHttpRequest",
            }[api_type]
        )
        assert item.unit == "Requests"
        assert item.quantity == Decimal(2_000_000) / Decimal("730")
        assert item.cost == item.quantity * item.rate

    def test_price_apigateway_websocket_two_line_items(self, pricing_loader: PricingLoader) -> None:
        items = pricing_loader.price_apigateway(api_type="WEBSOCKET", monthly_requests=2_000_000)
        assert len(items) == 2

        messages = next(i for i in items if i.usage_type == "USE1-ApiGatewayMessage")
        assert messages.unit == "Requests"
        assert messages.quantity == Decimal(2_000_000) / Decimal("730")

        connection_minutes = next(i for i in items if i.usage_type == "USE1-ApiGatewayMinute")
        assert connection_minutes.unit == "Minutes"
        assert connection_minutes.quantity == (Decimal(2_000_000) * Decimal("0.1") / Decimal("730"))

    @pytest.mark.parametrize("api_type", ["REST", "HTTP", "WEBSOCKET"])
    def test_price_apigateway_matches_summing_wrapper(
        self, pricing_loader: PricingLoader, api_type: str
    ) -> None:
        for monthly_requests in (1_000_000, 5_000_000):
            items = pricing_loader.price_apigateway(
                api_type=api_type, monthly_requests=monthly_requests
            )
            wrapper_price = pricing_loader.get_apigateway_hourly_price(
                api_type=api_type, monthly_requests=monthly_requests
            )
            assert abs(sum_line_items(items) - wrapper_price) < 1e-9


class TestDirectorAPIGatewayMethods:
    """Tests for FluxDirector API Gateway methods."""

    def test_create_api_gateway_rest(self, director: FluxDirector) -> None:
        """Test creating a REST API Gateway."""
        resource_id = director.create_api_gateway(
            api_type="REST",
            account_id="123456789012",
            region="us-east-1",
            tags={"Environment": "test"},
            name="test-rest-api",
            endpoint_type="REGIONAL",
            monthly_requests=500000,
        )

        assert resource_id.startswith("apigw-")

        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, APIGatewayResource)
        assert resource.api_type == "REST"
        assert resource.endpoint_type == "REGIONAL"
        assert resource.monthly_requests == 500000
        assert resource.api_state == APIGatewayState.CREATING

    def test_create_api_gateway_http(self, director: FluxDirector) -> None:
        """Test creating an HTTP API Gateway."""
        resource_id = director.create_api_gateway(
            api_type="HTTP",
            account_id="123456789012",
            region="us-east-1",
            name="test-http-api",
        )

        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, APIGatewayResource)
        assert resource.api_type == "HTTP"

    def test_create_api_gateway_websocket(self, director: FluxDirector) -> None:
        """Test creating a WebSocket API Gateway."""
        resource_id = director.create_api_gateway(
            api_type="WEBSOCKET",
            account_id="123456789012",
            region="us-east-1",
            name="test-ws-api",
        )

        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, APIGatewayResource)
        assert resource.api_type == "WEBSOCKET"

    def test_delete_api_gateway(self, director: FluxDirector) -> None:
        """Test deleting an API Gateway."""
        # Create API Gateway first
        resource_id = director.create_api_gateway(
            api_type="REST",
            account_id="123456789012",
            region="us-east-1",
        )

        # Manually set to ACTIVE state (simulate transition)
        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, APIGatewayResource)
        resource.api_state = APIGatewayState.ACTIVE

        # Delete should succeed
        result = director.delete_api_gateway(resource_id)
        assert result is True

        # Verify state changed to DELETING
        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, APIGatewayResource)
        assert resource.api_state == APIGatewayState.DELETING

    def test_delete_api_gateway_non_existent(self, director: FluxDirector) -> None:
        """Test deleting a non-existent API Gateway returns False."""
        result = director.delete_api_gateway("apigw-nonexistent")
        assert result is False

    def test_delete_api_gateway_not_active(self, director: FluxDirector) -> None:
        """Test deleting an API Gateway that is not in ACTIVE state returns False."""
        resource_id = director.create_api_gateway(
            api_type="REST",
            account_id="123456789012",
            region="us-east-1",
        )

        # Resource is in CREATING state by default
        result = director.delete_api_gateway(resource_id)
        assert result is False

    def test_update_api_gateway(self, director: FluxDirector) -> None:
        """Test updating an API Gateway configuration."""
        # Create API Gateway first
        resource_id = director.create_api_gateway(
            api_type="REST",
            account_id="123456789012",
            region="us-east-1",
            monthly_requests=100000,
        )

        # Set to ACTIVE state
        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, APIGatewayResource)
        resource.api_state = APIGatewayState.ACTIVE

        # Update should succeed
        result = director.update_api_gateway(
            resource_id=resource_id,
            monthly_requests=500000,
        )
        assert result is True

        # Verify state changed to UPDATING
        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, APIGatewayResource)
        assert resource.api_state == APIGatewayState.UPDATING

    def test_update_api_gateway_non_active(self, director: FluxDirector) -> None:
        """Test updating an API Gateway not in ACTIVE state returns False."""
        resource_id = director.create_api_gateway(
            api_type="REST",
            account_id="123456789012",
            region="us-east-1",
        )

        # Resource is in CREATING state by default
        result = director.update_api_gateway(
            resource_id=resource_id,
            monthly_requests=500000,
        )
        assert result is False


class TestAPIGatewaySelector:
    """Tests for API Gateway resource selection."""

    def test_select_by_api_type(self, world_state: WorldState) -> None:
        """Test selecting API Gateway resources by API type."""
        api1 = APIGatewayResource(
            id="apigw-rest",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={},
            api_id="rest123",
            api_arn="arn:aws:apigateway:us-east-1::/restapis/rest123",
            api_name="rest-api",
            api_type="REST",
        )
        api1.api_state = APIGatewayState.ACTIVE

        api2 = APIGatewayResource(
            id="apigw-http",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={},
            api_id="http123",
            api_arn="arn:aws:apigateway:us-east-1::/apis/http123",
            api_name="http-api",
            api_type="HTTP",
        )
        api2.api_state = APIGatewayState.ACTIVE

        world_state.add_resource(api1)
        world_state.add_resource(api2)

        # Select REST APIs
        selected = select_resources(world_state, "resource_type=apigateway", 10)
        assert len(selected) == 2

    def test_select_by_resource_type(self, world_state: WorldState) -> None:
        """Test selecting resources by type (apigateway)."""
        api = APIGatewayResource(
            id="apigw-test",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={},
            api_id="test123",
            api_arn="arn:aws:apigateway:us-east-1::/restapis/test123",
            api_name="test-api",
            api_type="REST",
        )
        world_state.add_resource(api)

        selected = select_resources(world_state, "resource_type=apigateway", 10)
        assert len(selected) == 1
        assert selected[0].resource_type == "apigateway"

    def test_select_by_tag(self, world_state: WorldState) -> None:
        """Test selecting API Gateway resources by tag."""
        api1 = APIGatewayResource(
            id="apigw-prod",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={"Environment": "production"},
            api_id="prod123",
            api_arn="arn:aws:apigateway:us-east-1::/restapis/prod123",
            api_name="prod-api",
            api_type="REST",
        )

        api2 = APIGatewayResource(
            id="apigw-dev",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={"Environment": "development"},
            api_id="dev123",
            api_arn="arn:aws:apigateway:us-east-1::/restapis/dev123",
            api_name="dev-api",
            api_type="REST",
        )

        world_state.add_resource(api1)
        world_state.add_resource(api2)

        selected = select_resources(world_state, "tag:Environment=production", 10)
        assert len(selected) == 1
        assert selected[0].tags["Environment"] == "production"


class TestAPIGatewayObservers:
    """Tests for API Gateway support in observers."""

    def test_cur_observer_handles_apigateway(
        self,
        tmp_path: Path,
        world_state: WorldState,
        pricing_loader: PricingLoader,
        sample_scenario: ScenarioConfig,
    ) -> None:
        """Test CUR2 observer renders API Gateway resources with a real cost."""
        api = APIGatewayResource(
            id="apigw-test",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={},
            api_id="test123",
            api_arn="arn:aws:apigateway:us-east-1::/restapis/test123",
            api_name="test-api",
            api_type="REST",
            monthly_requests=1000000,
        )
        api.api_state = APIGatewayState.ACTIVE

        world_state.add_resource(api)

        start = datetime(2024, 1, 15, 0, 0, 0)
        end = datetime(2024, 1, 15, 1, 0, 0)
        ledger = IntervalLedger()
        ledger.record_change(api, start)
        ledger.close_all(end)

        observer = CUR2Observer(
            output_dir=tmp_path,
            world_state=world_state,
            pricing_loader=pricing_loader,
            interval_ledger=ledger,
            scenario=sample_scenario,
        )
        observer.finalize()

        table = read_cur2_table(tmp_path)
        assert table.num_rows == 1
        assert table.column("line_item_resource_id").to_pylist() == ["apigw-test"]
        costs = table.column("line_item_unblended_cost").to_pylist()
        assert all(cost > 0 for cost in costs)

    def test_ground_truth_apigateway_cost(
        self, tmp_path: Path, world_state: WorldState, pricing_loader: PricingLoader
    ) -> None:
        """Test GroundTruth observer tracks API Gateway cost changes."""
        observer = GroundTruthObserver(
            output_dir=tmp_path, world_state=world_state, pricing_loader=pricing_loader
        )

        api = APIGatewayResource(
            id="apigw-test",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={},
            api_id="test123",
            api_arn="arn:aws:apigateway:us-east-1::/restapis/test123",
            api_name="cost-api",
            api_type="REST",
            monthly_requests=1000000,
            # The director sets api_state=ACTIVE before notifying, and
            # is_billable() requires it. api_state defaults to CREATING, which
            # correctly bills nothing -- this test previously passed only
            # because the observer decided billability from the base state.
            api_state=APIGatewayState.ACTIVE,
        )

        world_state.add_resource(api)

        # Trigger state change
        timestamp = datetime(2024, 1, 15, 12, 0, 0)
        observer.on_state_change(api, ResourceState.PENDING, ResourceState.ACTIVE, timestamp)
        observer.finalize()

        # Check ground truth file
        gt_dir = tmp_path / "ground_truth"
        assert gt_dir.exists()
        gt_files = list(gt_dir.glob("*.jsonl"))
        assert len(gt_files) == 1

        # Regression guard: API Gateway resources previously had no branch in
        # `_get_hourly_cost` and silently cost $0.0 in ground truth. Assert the
        # recorded cost delta is nonzero and matches the pricing wrapper.
        events = [json.loads(line) for line in gt_files[0].read_text().splitlines() if line]
        assert len(events) == 1
        expected_cost = pricing_loader.get_apigateway_hourly_price(
            api_type="REST", monthly_requests=1000000, region="us-east-1"
        )
        assert expected_cost > 0.0
        assert abs(events[0]["cost_delta"] - expected_cost) < 1e-9

    def test_get_hourly_cost_apigateway_matches_wrapper(
        self, tmp_path: Path, world_state: WorldState, pricing_loader: PricingLoader
    ) -> None:
        """_get_hourly_cost must have a real branch for APIGatewayResource, not fall through to 0.0."""
        observer = GroundTruthObserver(
            output_dir=tmp_path, world_state=world_state, pricing_loader=pricing_loader
        )
        api = APIGatewayResource(
            id="apigw-hourly-cost",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={},
            api_id="test456",
            api_arn="arn:aws:apigateway:us-east-1::/restapis/test456",
            api_name="hourly-cost-api",
            api_type="HTTP",
            monthly_requests=2000000,
        )
        hourly_cost = observer._get_hourly_cost(api)
        expected = pricing_loader.get_apigateway_hourly_price(
            api_type="HTTP", monthly_requests=2000000, region="us-east-1"
        )
        assert hourly_cost > 0.0
        assert abs(hourly_cost - expected) < 1e-9


class TestAPIGatewayStateTransitions:
    """Tests for API Gateway state transition logic."""

    def test_state_transition_creating_to_active(self) -> None:
        """Test API Gateway state transition from CREATING to ACTIVE."""
        now = datetime.now()
        resource = APIGatewayResource(
            id="apigw-test",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.PENDING,
            created_at=now,
            tags={},
            api_id="test123",
            api_arn="arn:aws:apigateway:us-east-1::/restapis/test123",
            api_name="test-api",
            api_type="REST",
            api_state=APIGatewayState.CREATING,
        )

        # Transition to ACTIVE
        resource.api_state = APIGatewayState.ACTIVE
        resource.state = ResourceState.ACTIVE
        resource.state_transitions.append(
            APIGatewayStateTransition(state=APIGatewayState.ACTIVE, timestamp=now)
        )

        assert resource.api_state == APIGatewayState.ACTIVE
        assert resource.state == ResourceState.ACTIVE
        assert len(resource.state_transitions) == 1

    def test_state_transition_active_to_updating(self) -> None:
        """Test API Gateway state transition from ACTIVE to UPDATING."""
        now = datetime.now()
        resource = APIGatewayResource(
            id="apigw-test",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=now,
            tags={},
            api_id="test123",
            api_arn="arn:aws:apigateway:us-east-1::/restapis/test123",
            api_name="test-api",
            api_type="REST",
            api_state=APIGatewayState.ACTIVE,
        )

        # Transition to UPDATING
        resource.api_state = APIGatewayState.UPDATING
        resource.state_transitions.append(
            APIGatewayStateTransition(state=APIGatewayState.UPDATING, timestamp=now)
        )

        assert resource.api_state == APIGatewayState.UPDATING
        assert len(resource.state_transitions) == 1

    def test_state_transition_active_to_deleting_to_deleted(self) -> None:
        """Test API Gateway state transition from ACTIVE to DELETING to DELETED."""
        now = datetime.now()
        resource = APIGatewayResource(
            id="apigw-test",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=now,
            tags={},
            api_id="test123",
            api_arn="arn:aws:apigateway:us-east-1::/restapis/test123",
            api_name="test-api",
            api_type="REST",
            api_state=APIGatewayState.ACTIVE,
        )

        # Transition to DELETING
        resource.api_state = APIGatewayState.DELETING
        resource.state = ResourceState.DELETING
        resource.state_transitions.append(
            APIGatewayStateTransition(state=APIGatewayState.DELETING, timestamp=now)
        )

        assert resource.api_state == APIGatewayState.DELETING
        assert resource.state == ResourceState.DELETING

        # Transition to DELETED
        resource.api_state = APIGatewayState.DELETED
        resource.state = ResourceState.TERMINATED
        resource.state_transitions.append(
            APIGatewayStateTransition(state=APIGatewayState.DELETED, timestamp=now)
        )

        assert resource.api_state == APIGatewayState.DELETED
        assert resource.state == ResourceState.TERMINATED
        assert len(resource.state_transitions) == 2


class TestAPIGatewayEndToEnd:
    """End-to-end tests for API Gateway lifecycle."""

    def test_full_lifecycle(self, director: FluxDirector) -> None:
        """Test complete API Gateway lifecycle: create -> update -> delete."""
        # Create API Gateway
        resource_id = director.create_api_gateway(
            api_type="REST",
            account_id="123456789012",
            region="us-east-1",
            name="lifecycle-test-api",
            monthly_requests=100000,
        )

        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, APIGatewayResource)
        assert resource.api_state == APIGatewayState.CREATING

        # Manually transition to ACTIVE (simulating async transition)
        resource.api_state = APIGatewayState.ACTIVE
        resource.state = ResourceState.ACTIVE

        # Update API Gateway
        result = director.update_api_gateway(
            resource_id=resource_id,
            monthly_requests=500000,
        )
        assert result is True
        assert resource.api_state == APIGatewayState.UPDATING

        # Manually transition back to ACTIVE after update
        resource.api_state = APIGatewayState.ACTIVE

        # Delete API Gateway
        result = director.delete_api_gateway(resource_id)
        assert result is True
        assert resource.api_state == APIGatewayState.DELETING

    def test_create_multiple_api_types(self, director: FluxDirector) -> None:
        """Test creating multiple API Gateway types in one simulation."""
        rest_id = director.create_api_gateway(
            api_type="REST",
            account_id="123456789012",
            region="us-east-1",
            name="rest-api",
        )

        http_id = director.create_api_gateway(
            api_type="HTTP",
            account_id="123456789012",
            region="us-east-1",
            name="http-api",
        )

        ws_id = director.create_api_gateway(
            api_type="WEBSOCKET",
            account_id="123456789012",
            region="us-east-1",
            name="websocket-api",
        )

        rest = director.world.get_resource(rest_id)
        http = director.world.get_resource(http_id)
        ws = director.world.get_resource(ws_id)

        assert isinstance(rest, APIGatewayResource)
        assert isinstance(http, APIGatewayResource)
        assert isinstance(ws, APIGatewayResource)

        assert rest.api_type == "REST"
        assert http.api_type == "HTTP"
        assert ws.api_type == "WEBSOCKET"
