"""Tests for Amazon Bedrock support in CURGen.

This module tests the Bedrock endpoint resource model, lifecycle methods,
pricing calculations, selector matching, and observer rendering.
"""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from curgen.billing_interval import is_billable
from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.models import (
    BedrockResource,
    BedrockState,
    BedrockStateTransition,
    ResourceState,
)
from curgen.observers.cur2 import CUR2Observer
from curgen.observers.ground_truth import GroundTruthObserver
from curgen.pricing import PricingLoader
from curgen.scenario import ScenarioConfig
from curgen.selector import select_resources


@pytest.fixture
def pricing_loader() -> PricingLoader:
    """Create a pricing loader with default data."""
    return PricingLoader()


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


class TestBedrockModel:
    """Tests for the BedrockResource model and state transitions."""

    def test_bedrock_resource_creation(self) -> None:
        """Test creating a BedrockResource with required fields."""
        resource = BedrockResource(
            id="arn:aws:bedrock:us-east-1:123456789012:endpoint/ai-chat",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(UTC),
            tags={"Environment": "production"},
            endpoint_name="ai-chat",
            endpoint_arn="arn:aws:bedrock:us-east-1:123456789012:endpoint/ai-chat",
            provider="Amazon",
            model_id="Nova 2.0 Lite",
            tier="standard",
            hourly_input_tokens=150000,
            hourly_output_tokens=30000,
            hourly_cache_read_tokens=10000,
            hourly_cache_write_tokens=5000,
        )

        assert resource.resource_type == "bedrock"
        assert resource.endpoint_name == "ai-chat"
        assert resource.provider == "Amazon"
        assert resource.model_id == "Nova 2.0 Lite"
        assert resource.tier == "standard"
        assert resource.hourly_input_tokens == 150000
        assert resource.hourly_output_tokens == 30000
        assert resource.hourly_cache_read_tokens == 10000
        assert resource.hourly_cache_write_tokens == 5000
        assert resource.bedrock_state == BedrockState.CREATING

    def test_bedrock_state_enum(self) -> None:
        """Test BedrockState enum values."""
        assert BedrockState.CREATING.value == "creating"
        assert BedrockState.ACTIVE.value == "active"
        assert BedrockState.DELETING.value == "deleting"
        assert BedrockState.DELETED.value == "deleted"

    def test_bedrock_state_transition(self) -> None:
        """Test BedrockStateTransition model."""
        transition = BedrockStateTransition(
            state=BedrockState.ACTIVE,
            timestamp=datetime(2024, 1, 15, 12, 0, 0, tzinfo=UTC),
        )
        assert transition.state == BedrockState.ACTIVE
        assert transition.timestamp == datetime(2024, 1, 15, 12, 0, 0, tzinfo=UTC)


class TestBedrockPricing:
    """Tests for Bedrock pricing lookup in PricingLoader."""

    def test_price_bedrock_amazon_nova_lite(self, pricing_loader: PricingLoader) -> None:
        """Test pricing Amazon Nova 2.0 Lite in us-east-1."""
        items = pricing_loader.price_bedrock(
            provider="Amazon",
            model="Nova 2.0 Lite",
            tier="standard",
            input_tokens_per_hour=1_000_000,
            output_tokens_per_hour=500_000,
            region="us-east-1",
        )

        assert len(items) == 2
        # Input tokens item
        in_item = items[0]
        assert "input" in in_item.usage_type.lower()
        assert in_item.unit == "Tokens"
        assert in_item.quantity == 1_000_000
        assert in_item.cost > 0

        # Output tokens item
        out_item = items[1]
        assert "output" in out_item.usage_type.lower()
        assert out_item.unit == "Tokens"
        assert out_item.quantity == 500_000
        assert out_item.cost > 0

    def test_price_bedrock_with_cache_tokens(self, pricing_loader: PricingLoader) -> None:
        """Test pricing Bedrock with cache read and write tokens."""
        items = pricing_loader.price_bedrock(
            provider="Amazon",
            model="Nova 2.0 Lite",
            tier="standard",
            input_tokens_per_hour=500_000,
            output_tokens_per_hour=100_000,
            cache_read_tokens_per_hour=200_000,
            cache_write_tokens_per_hour=50_000,
            region="us-east-1",
        )
        # 2 base items + up to 2 cache items if available
        assert len(items) >= 2
        total_cost = sum(float(item.cost) for item in items)
        hourly_price = pricing_loader.get_bedrock_hourly_price(
            provider="Amazon",
            model="Nova 2.0 Lite",
            tier="standard",
            input_tokens_per_hour=500_000,
            output_tokens_per_hour=100_000,
            cache_read_tokens_per_hour=200_000,
            cache_write_tokens_per_hour=50_000,
            region="us-east-1",
        )
        assert pytest.approx(total_cost, rel=1e-6) == hourly_price


class TestBedrockDirectorLifecycle:
    """Tests for Bedrock director mixin lifecycle methods."""

    def test_create_bedrock_endpoint(self, director: FluxDirector) -> None:
        """Test creating a Bedrock endpoint in the director."""
        arn = director.create_bedrock_endpoint(
            endpoint_name="test-endpoint",
            account_id="123456789012",
            region="us-east-1",
            provider="Amazon",
            model_id="Nova 2.0 Lite",
            tier="standard",
            hourly_input_tokens=100_000,
            hourly_output_tokens=20_000,
        )

        assert arn == "arn:aws:bedrock:us-east-1:123456789012:endpoint/test-endpoint"
        resource = director.world.get_resource(arn)
        assert resource is not None
        assert isinstance(resource, BedrockResource)
        assert resource.state == ResourceState.CREATING
        assert resource.bedrock_state == BedrockState.CREATING

        # Advance simulation to let it transition to ACTIVE
        director.env.run(until=15)
        assert resource.state == ResourceState.ACTIVE
        assert resource.bedrock_state == BedrockState.ACTIVE
        assert is_billable(resource=resource) is True

    def test_update_bedrock_endpoint_model_swap(self, director: FluxDirector) -> None:
        """Test updating a Bedrock endpoint with a model swap anomaly."""
        arn = director.create_bedrock_endpoint(
            endpoint_name="swap-endpoint",
            account_id="123456789012",
            region="us-east-1",
            provider="Amazon",
            model_id="Nova 2.0 Lite",
        )
        director.env.run(until=15)

        resource = director.world.get_resource(arn)
        assert isinstance(resource, BedrockResource)
        assert resource.model_id == "Nova 2.0 Lite"

        # Model swap to Nova 2.0 Pro with higher throughput
        success = director.update_bedrock_endpoint(
            arn,
            provider="Amazon",
            model_id="Nova 2.0 Pro",
            hourly_input_tokens=500_000,
            hourly_output_tokens=100_000,
        )
        assert success is True
        assert resource.model_id == "Nova 2.0 Pro"
        assert resource.hourly_input_tokens == 500_000
        assert resource.hourly_output_tokens == 100_000

    def test_delete_bedrock_endpoint(self, director: FluxDirector) -> None:
        """Test deleting a Bedrock endpoint."""
        arn = director.create_bedrock_endpoint(
            endpoint_name="del-endpoint",
            account_id="123456789012",
            region="us-east-1",
        )
        director.env.run(until=15)

        resource = director.world.get_resource(arn)
        assert isinstance(resource, BedrockResource)
        assert resource.bedrock_state == BedrockState.ACTIVE

        deleted = director.delete_bedrock_endpoint(arn)
        assert deleted is True
        assert resource.bedrock_state == BedrockState.DELETING

        director.env.run(until=25)
        assert resource.bedrock_state == BedrockState.DELETED
        assert resource.state == ResourceState.TERMINATED
        assert is_billable(resource=resource) is False


class TestBedrockSelector:
    """Tests for selector matching with Bedrock resources."""

    def test_bedrock_selectors(self, director: FluxDirector) -> None:
        """Test selecting Bedrock resources by various keys."""
        arn1 = director.create_bedrock_endpoint(
            endpoint_name="llm-app-1",
            account_id="123456789012",
            region="us-east-1",
            provider="Amazon",
            model_id="Nova 2.0 Lite",
            tags={"Env": "prod"},
        )
        arn2 = director.create_bedrock_endpoint(
            endpoint_name="llm-app-2",
            account_id="123456789012",
            region="us-east-1",
            provider="Anthropic",
            model_id="Claude 3 Haiku",
            tags={"Env": "staging"},
        )
        director.env.run(until=15)

        # Select by resource_type
        res = select_resources(director.world, "resource_type=bedrock", count=10)
        assert len(res) == 2

        # Select by provider
        res_anthropic = select_resources(director.world, "provider=Anthropic", count=10)
        assert len(res_anthropic) == 1
        assert res_anthropic[0].id == arn2

        # Select by model_id
        res_nova = select_resources(director.world, "model_id=Nova 2.0 Lite", count=10)
        assert len(res_nova) == 1
        assert res_nova[0].id == arn1

        # Select by endpoint_name
        res_ep = select_resources(director.world, "endpoint_name=llm-app-1", count=10)
        assert len(res_ep) == 1
        assert res_ep[0].id == arn1

        # Select by bedrock_state
        res_active = select_resources(director.world, "bedrock_state=active", count=10)
        assert len(res_active) == 2


class TestBedrockSimulationAndCUR:
    """Test full scenario execution with Bedrock generating CUR and ground truth."""

    def test_bedrock_cur2_rendering(self, tmp_path: Path) -> None:
        """Test that Bedrock generates valid CUR 2.0 line items."""
        scenario_data = {
            "seed": 42,
            "company": "ai-corp",
            "simulation": {
                "start_date": "2024-01-15T00:00:00Z",
                "duration_hours": 5,
                "accounts": [
                    {
                        "id": "123456789012",
                        "name": "ai-account",
                        "regions": ["us-east-1"],
                    }
                ],
            },
            "scripted_events": [
                {
                    "hour": 0,
                    "action": "create_bedrock_endpoints",
                    "endpoint_name": "rag-pipeline",
                    "provider": "Amazon",
                    "model_id": "Nova 2.0 Lite",
                    "hourly_input_tokens": 200_000,
                    "hourly_output_tokens": 50_000,
                    "tags": {"Workload": "RAG"},
                },
                {
                    "hour": 2,
                    "action": "update_bedrock_endpoints",
                    "selector": "endpoint_name=rag-pipeline",
                    "hourly_input_tokens": 400_000,
                    "hourly_output_tokens": 100_000,
                },
                {
                    "hour": 4,
                    "action": "delete_bedrock_endpoints",
                    "selector": "endpoint_name=rag-pipeline",
                },
            ],
        }
        scenario = ScenarioConfig.model_validate(scenario_data)
        director = FluxDirector(scenario=scenario, output_dir=tmp_path)

        cur_obs = CUR2Observer(
            output_dir=tmp_path,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
            interval_ledger=director.interval_ledger,
            scenario=scenario,
        )
        gt_obs = GroundTruthObserver(
            output_dir=tmp_path,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
        )
        director.add_observer(cur_obs)
        director.add_observer(gt_obs)

        director.run()

        # Check CUR output
        table = read_cur2_table(tmp_path)
        bedrock_rows = [
            row for row in table.to_pylist() if row["line_item_product_code"] == "AmazonBedrock"
        ]
        assert len(bedrock_rows) > 0

        # Check operations and types
        operations = {r["line_item_operation"] for r in bedrock_rows}
        assert "InvokeModel" in operations
        assert all(r["line_item_line_item_type"] == "Usage" for r in bedrock_rows)
        assert all(r["line_item_unblended_cost"] > 0 for r in bedrock_rows)
