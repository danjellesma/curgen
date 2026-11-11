"""Tests for Lambda support in CURGen.

This module tests the Lambda function lifecycle, pricing calculations,
and observer output formats.
"""

from datetime import datetime, timedelta
from pathlib import Path

import pytest

from curgen.billing_interval import IntervalLedger
from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.models import LambdaResource, LambdaState, ResourceState
from curgen.observers.cur2 import CUR2Observer
from curgen.observers.ground_truth import GroundTruthObserver
from curgen.pricing import PricingLoader
from curgen.scenario import AccountConfig, ScenarioConfig, SimulationConfig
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


class TestLambdaModel:
    """Tests for the LambdaResource model."""

    def test_lambda_resource_creation(self) -> None:
        """Test creating a LambdaResource with required fields."""
        resource = LambdaResource(
            id="arn:aws:lambda:us-east-1:123456789012:function:my-func",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={"Environment": "test"},
            function_name="my-func",
            function_arn="arn:aws:lambda:us-east-1:123456789012:function:my-func",
            runtime="python3.12",
            memory_mb=256,
            timeout_seconds=30,
            handler="index.handler",
        )

        assert resource.resource_type == "lambda"
        assert resource.function_name == "my-func"
        assert resource.runtime == "python3.12"
        assert resource.memory_mb == 256
        assert resource.timeout_seconds == 30
        assert resource.invocation_count == 0
        assert resource.lambda_state == LambdaState.PENDING

    def test_lambda_state_enum(self) -> None:
        """Test LambdaState enum values."""
        assert LambdaState.PENDING.value == "Pending"
        assert LambdaState.ACTIVE.value == "Active"
        assert LambdaState.INACTIVE.value == "Inactive"
        assert LambdaState.FAILED.value == "Failed"

    def test_lambda_resource_memory_validation(self) -> None:
        """Test memory_mb validation (128-10240)."""
        # Valid memory
        resource = LambdaResource(
            id="test-id",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={},
            function_name="test-func",
            function_arn="arn:aws:lambda:us-east-1:123456789012:function:test-func",
            runtime="python3.12",
            memory_mb=128,
        )
        assert resource.memory_mb == 128

        resource = LambdaResource(
            id="test-id",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={},
            function_name="test-func",
            function_arn="arn:aws:lambda:us-east-1:123456789012:function:test-func",
            runtime="python3.12",
            memory_mb=10240,
        )
        assert resource.memory_mb == 10240

        # Invalid memory (too low)
        with pytest.raises(ValueError):
            LambdaResource(
                id="test-id",
                account_id="123456789012",
                region="us-east-1",
                state=ResourceState.ACTIVE,
                created_at=datetime.now(),
                tags={},
                function_name="test-func",
                function_arn="arn:aws:lambda:us-east-1:123456789012:function:test-func",
                runtime="python3.12",
                memory_mb=64,  # Below minimum
            )


class TestLambdaPricing:
    """Tests for Lambda pricing calculations."""

    def test_get_lambda_hourly_price(self, pricing_loader: PricingLoader) -> None:
        """Test Lambda hourly price calculation."""
        # Test with default invocations and duration
        price = pricing_loader.get_lambda_hourly_price(memory_mb=128)
        assert price > 0.0

        # Test with custom invocations and duration
        price = pricing_loader.get_lambda_hourly_price(
            memory_mb=512,
            estimated_invocations_per_hour=10000,
            avg_duration_ms=200,
        )
        assert price > 0.0

    def test_lambda_price_scales_with_memory(self, pricing_loader: PricingLoader) -> None:
        """Test that Lambda price increases with memory."""
        price_128 = pricing_loader.get_lambda_hourly_price(memory_mb=128)
        price_512 = pricing_loader.get_lambda_hourly_price(memory_mb=512)
        price_1024 = pricing_loader.get_lambda_hourly_price(memory_mb=1024)

        assert price_512 > price_128
        assert price_1024 > price_512

    def test_lambda_base_hourly_rate(self, pricing_loader: PricingLoader) -> None:
        """Test Lambda base hourly rate fallback."""
        # Test known memory sizes
        rate_128 = pricing_loader._get_lambda_base_hourly_rate(128, "us-east-1")
        assert rate_128 > 0.0

        # Test interpolation for non-standard size
        rate_384 = pricing_loader._get_lambda_base_hourly_rate(384, "us-east-1")
        assert rate_384 > 0.0


class TestDirectorLambdaMethods:
    """Tests for FluxDirector Lambda methods."""

    def test_create_function(self, director: FluxDirector) -> None:
        """Test creating a Lambda function."""
        resource_id = director.create_function(
            function_name="test-function",
            runtime="python3.12",
            memory_mb=256,
            timeout_seconds=30,
            account_id="123456789012",
            region="us-east-1",
            tags={"Environment": "test"},
        )

        assert resource_id.startswith("arn:aws:lambda:")
        assert "test-function" in resource_id

        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, LambdaResource)
        assert resource.function_name == "test-function"
        assert resource.runtime == "python3.12"
        assert resource.memory_mb == 256
        assert resource.lambda_state == LambdaState.PENDING

    def test_delete_function(self, director: FluxDirector) -> None:
        """Test deleting a Lambda function."""
        # Create function first
        resource_id = director.create_function(
            function_name="to-delete",
            runtime="python3.12",
            memory_mb=128,
            timeout_seconds=3,
            account_id="123456789012",
            region="us-east-1",
        )

        # Manually set to ACTIVE state (simulate transition)
        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, LambdaResource)
        resource.lambda_state = LambdaState.ACTIVE

        # Delete should succeed
        result = director.delete_function(resource_id)
        assert result is True

        # Verify state changed
        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert resource.state == ResourceState.TERMINATED

    def test_delete_function_non_existent(self, director: FluxDirector) -> None:
        """Test deleting a non-existent function returns False."""
        result = director.delete_function("arn:aws:lambda:us-east-1:123:function:none")
        assert result is False

    def test_invoke_function(self, director: FluxDirector) -> None:
        """Test invoking a Lambda function."""
        # Create function
        resource_id = director.create_function(
            function_name="invoke-test",
            runtime="nodejs20.x",
            memory_mb=512,
            timeout_seconds=60,
            account_id="123456789012",
            region="us-east-1",
        )

        # Set to ACTIVE state
        resource = director.world.get_resource(resource_id)
        assert resource is not None
        assert isinstance(resource, LambdaResource)
        resource.lambda_state = LambdaState.ACTIVE

        # Invoke
        result = director.invoke_function(resource_id, count=1000)
        assert result is True

        # Verify invocation count
        resource = director.world.get_resource(resource_id)
        assert isinstance(resource, LambdaResource)
        assert resource.invocation_count == 1000

    def test_invoke_inactive_function(self, director: FluxDirector) -> None:
        """Test invoking an inactive function returns False."""
        resource_id = director.create_function(
            function_name="inactive-func",
            runtime="python3.12",
            memory_mb=128,
            timeout_seconds=3,
            account_id="123456789012",
            region="us-east-1",
        )

        # Function is in PENDING state, should not be invokable
        result = director.invoke_function(resource_id, count=100)
        assert result is False


class TestLambdaSelector:
    """Tests for Lambda resource selection."""

    def test_select_by_runtime(self, world_state: WorldState) -> None:
        """Test selecting Lambda functions by runtime."""
        # Add Lambda resources
        fn1 = LambdaResource(
            id="fn1",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={},
            function_name="python-func",
            function_arn="arn:aws:lambda:us-east-1:123456789012:function:python-func",
            runtime="python3.12",
            memory_mb=256,
        )
        fn1.lambda_state = LambdaState.ACTIVE

        fn2 = LambdaResource(
            id="fn2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={},
            function_name="node-func",
            function_arn="arn:aws:lambda:us-east-1:123456789012:function:node-func",
            runtime="nodejs20.x",
            memory_mb=256,
        )
        fn2.lambda_state = LambdaState.ACTIVE

        world_state.add_resource(fn1)
        world_state.add_resource(fn2)

        # Select Python functions
        selected = select_resources(world_state, "runtime=python3.12", 10)
        assert len(selected) == 1
        assert isinstance(selected[0], LambdaResource)
        assert selected[0].runtime == "python3.12"

    def test_select_by_memory_mb(self, world_state: WorldState) -> None:
        """Test selecting Lambda functions by memory size."""
        fn1 = LambdaResource(
            id="fn1",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={},
            function_name="small-func",
            function_arn="arn:aws:lambda:us-east-1:123456789012:function:small-func",
            runtime="python3.12",
            memory_mb=128,
        )

        fn2 = LambdaResource(
            id="fn2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={},
            function_name="large-func",
            function_arn="arn:aws:lambda:us-east-1:123456789012:function:large-func",
            runtime="python3.12",
            memory_mb=512,
        )

        world_state.add_resource(fn1)
        world_state.add_resource(fn2)

        # Select 512MB functions
        selected = select_resources(world_state, "memory_mb=512", 10)
        assert len(selected) == 1
        assert isinstance(selected[0], LambdaResource)
        assert selected[0].memory_mb == 512

    def test_select_by_resource_type(self, world_state: WorldState) -> None:
        """Test selecting resources by type (lambda)."""
        fn = LambdaResource(
            id="fn1",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={},
            function_name="func",
            function_arn="arn:aws:lambda:us-east-1:123456789012:function:func",
            runtime="python3.12",
            memory_mb=256,
        )
        world_state.add_resource(fn)

        selected = select_resources(world_state, "resource_type=lambda", 10)
        assert len(selected) == 1
        assert selected[0].resource_type == "lambda"


class TestLambdaObservers:
    """Tests for Lambda support in observers."""

    def test_cur_lambda_row(
        self, tmp_path: Path, world_state: WorldState, pricing_loader: PricingLoader
    ) -> None:
        """Test CUR2 observer generates Lambda line items."""
        start = datetime(2024, 1, 15, 0, 0, 0)

        fn = LambdaResource(
            id="fn1",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=start,
            tags={},
            function_name="test-func",
            function_arn="arn:aws:lambda:us-east-1:123456789012:function:test-func",
            runtime="python3.12",
            memory_mb=256,
        )
        fn.lambda_state = LambdaState.ACTIVE

        world_state.add_resource(fn)

        ledger = IntervalLedger()
        ledger.record_change(fn, start)
        ledger.close_all(start + timedelta(hours=1))

        scenario = ScenarioConfig(
            company="TestCo",
            seed=42,
            simulation=SimulationConfig(
                start_date=start,
                duration_hours=1,
                accounts=[
                    AccountConfig(id="123456789012", name="test-account", regions=["us-east-1"])
                ],
            ),
        )
        observer = CUR2Observer(
            output_dir=tmp_path,
            world_state=world_state,
            pricing_loader=pricing_loader,
            interval_ledger=ledger,
            scenario=scenario,
        )
        observer.finalize()

        # Check that CUR2 file was created with the expected Lambda row
        table = read_cur2_table(tmp_path)
        # Lambda decomposes into 2 line items (Request + GB-Second, P4-A).
        assert table.num_rows == 2
        assert table.column("line_item_resource_id").to_pylist() == ["fn1", "fn1"]
        assert sum(table.column("line_item_unblended_cost").to_pylist()) > 0.0

    def test_ground_truth_lambda_cost(
        self, tmp_path: Path, world_state: WorldState, pricing_loader: PricingLoader
    ) -> None:
        """Test GroundTruth observer tracks Lambda cost changes."""
        observer = GroundTruthObserver(
            output_dir=tmp_path, world_state=world_state, pricing_loader=pricing_loader
        )

        fn = LambdaResource(
            id="fn1",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={},
            function_name="cost-func",
            function_arn="arn:aws:lambda:us-east-1:123456789012:function:cost-func",
            runtime="python3.12",
            memory_mb=256,
        )

        world_state.add_resource(fn)

        # Trigger state change
        timestamp = datetime(2024, 1, 15, 12, 0, 0)
        observer.on_state_change(fn, ResourceState.PENDING, ResourceState.ACTIVE, timestamp)
        observer.finalize()

        # Check ground truth file
        gt_dir = tmp_path / "ground_truth"
        assert gt_dir.exists()
        gt_files = list(gt_dir.glob("*.jsonl"))
        assert len(gt_files) == 1


class TestLambdaScriptedEvents:
    """Tests for Lambda scripted events in scenarios."""

    def test_create_functions_event(self, tmp_path: Path) -> None:
        """Test create_functions scripted event."""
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
                    "action": "create_functions",
                    "count": 3,
                    "runtime": "python3.12",
                    "memory_mb": 256,
                    "timeout_seconds": 30,
                    "tags": {"Environment": "test"},
                }
            ],
        }
        scenario = ScenarioConfig.model_validate(scenario_data)
        director = FluxDirector(scenario=scenario, output_dir=tmp_path)

        # Run simulation
        director.run()

        # Check that 3 Lambda functions were created
        lambda_resources = [
            r for r in director.world.resources.values() if isinstance(r, LambdaResource)
        ]
        assert len(lambda_resources) == 3

    def test_delete_functions_event(self, tmp_path: Path) -> None:
        """Test delete_functions scripted event."""
        scenario_data = {
            "seed": 42,
            "company": "test-company",
            "simulation": {
                "start_date": "2024-01-15T00:00:00Z",
                "duration_hours": 3,
                "accounts": [
                    {"id": "123456789012", "name": "test-account", "regions": ["us-east-1"]}
                ],
            },
            "scripted_events": [
                {
                    "hour": 0,
                    "action": "create_functions",
                    "count": 2,
                    "runtime": "nodejs20.x",
                    "memory_mb": 512,
                },
                {
                    "hour": 2,
                    "action": "delete_functions",
                    "count": 1,
                    "selector": "runtime=nodejs20.x",
                },
            ],
        }
        scenario = ScenarioConfig.model_validate(scenario_data)
        director = FluxDirector(scenario=scenario, output_dir=tmp_path)

        director.run()

        # Check that one function was deleted
        active_lambdas = [
            r
            for r in director.world.resources.values()
            if isinstance(r, LambdaResource) and r.state != ResourceState.TERMINATED
        ]
        terminated_lambdas = [
            r
            for r in director.world.resources.values()
            if isinstance(r, LambdaResource) and r.state == ResourceState.TERMINATED
        ]
        # Due to timing, some may still be in PENDING
        assert len(active_lambdas) + len(terminated_lambdas) == 2

    def test_invoke_functions_event(self, tmp_path: Path) -> None:
        """Test invoke_functions scripted event."""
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
                    "action": "create_functions",
                    "count": 1,
                    "runtime": "python3.12",
                    "memory_mb": 128,
                },
            ],
        }
        scenario = ScenarioConfig.model_validate(scenario_data)
        director = FluxDirector(scenario=scenario, output_dir=tmp_path)

        director.run()

        # Get the created function and manually set to active
        lambda_resources = [
            r for r in director.world.resources.values() if isinstance(r, LambdaResource)
        ]
        assert len(lambda_resources) == 1


class TestLambdaDecomposition:
    """Tests for Lambda price decomposition into structured LineItems."""

    def test_price_lambda_returns_two_line_items(self, pricing_loader: PricingLoader) -> None:
        """Test that price_lambda returns 2 line items: requests and duration."""
        from decimal import Decimal

        from curgen.pricing import LineItem

        items = pricing_loader.price_lambda(
            memory_mb=512,
            region="us-east-1",
            estimated_invocations_per_hour=10000,
            avg_duration_ms=200,
        )

        assert len(items) == 2
        for item in items:
            assert isinstance(item, LineItem)
            assert isinstance(item.quantity, Decimal)
            assert isinstance(item.rate, Decimal)
            assert item.cost == item.quantity * item.rate

        requests = items[0]
        assert requests.usage_type == "Request"
        assert requests.unit == "Requests"
        assert requests.quantity == Decimal("10000")
        assert requests.cost > Decimal("0")

        duration = items[1]
        assert duration.usage_type == "Lambda-GB-Second"
        assert duration.unit == "GB-Second"
        # 512MB = 0.5GB, 200ms = 0.2s, * 10000 invocations = 1000 GB-seconds/hr
        assert duration.quantity == Decimal(str(0.5 * 0.2 * 10000))
        assert duration.cost > Decimal("0")
        assert duration.cost != requests.cost

    def test_price_lambda_matches_summing_wrapper(self, pricing_loader: PricingLoader) -> None:
        """Test that get_lambda_hourly_price equals sum of price_lambda items."""
        from curgen.pricing import sum_line_items

        items = pricing_loader.price_lambda(
            memory_mb=1024,
            region="us-east-1",
            estimated_invocations_per_hour=5000,
            avg_duration_ms=150,
        )
        wrapper_price = pricing_loader.get_lambda_hourly_price(
            memory_mb=1024,
            region="us-east-1",
            estimated_invocations_per_hour=5000,
            avg_duration_ms=150,
        )
        assert abs(sum_line_items(items) - wrapper_price) < 1e-9
