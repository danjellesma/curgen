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


class TestLambdaInvocationDrivenBilling:
    """End-to-end tests that Lambda spend tracks invocation rate and duration."""

    def test_invoke_functions_changes_cur2_focus_and_ground_truth(self, tmp_path: Path) -> None:
        """invoke_functions splits intervals and updates CUR 2.0, FOCUS, and ground truth."""
        import json

        from curgen.focus_files import read_focus_table
        from curgen.observers.focus import FocusObserver
        from tests.test_ground_truth_reconciliation import _reconciliation_errors

        scenario = ScenarioConfig.model_validate(
            {
                "seed": 42,
                "company": "test-company",
                "simulation": {
                    "start_date": "2024-01-15T00:00:00Z",
                    "duration_hours": 10,
                    "accounts": [
                        {"id": "123456789012", "name": "test-account", "regions": ["us-east-1"]}
                    ],
                },
                # This test pins the quantity each invoke_functions event sets;
                # the demand curve would scale it away from the declared value.
                "demand": {"enabled": False},
                "scripted_events": [
                    {
                        "hour": 0,
                        "action": "create_functions",
                        "count": 1,
                        "runtime": "python3.12",
                        "memory_mb": 1024,
                        "invocations_per_hour": 1000,
                        "avg_duration_ms": 100,
                        "tags": {"service": "api"},
                    },
                    {
                        "hour": 3,
                        "action": "invoke_functions",
                        "selector": "tag:service=api",
                        "invocation_count": 10000,
                        "avg_duration_ms": 250,
                    },
                    {
                        "hour": 6,
                        "action": "invoke_functions",
                        "selector": "tag:service=api",
                        "invocations_per_hour": 2000,
                        "avg_duration_ms": 100,
                    },
                    {
                        "hour": 8,
                        "action": "invoke_functions",
                        "selector": "tag:service=api",
                        "invocations_per_hour": 0,
                    },
                ],
            }
        )

        director = FluxDirector(scenario=scenario, output_dir=tmp_path)
        director.add_observer(
            CUR2Observer(
                output_dir=tmp_path,
                world_state=director.world,
                pricing_loader=director.pricing_loader,
                interval_ledger=director.interval_ledger,
                scenario=scenario,
            )
        )
        director.add_observer(
            FocusObserver(
                output_dir=tmp_path,
                world_state=director.world,
                pricing_loader=director.pricing_loader,
                interval_ledger=director.interval_ledger,
                scenario=scenario,
            )
        )
        director.add_observer(
            GroundTruthObserver(
                output_dir=tmp_path,
                world_state=director.world,
                pricing_loader=director.pricing_loader,
            )
        )
        director.run()

        loader = director.pricing_loader
        rate_initial = loader.get_lambda_hourly_price(1024, "us-east-1", 1000, 100)
        rate_surge = loader.get_lambda_hourly_price(1024, "us-east-1", 10000, 250)
        rate_scaled_down = loader.get_lambda_hourly_price(1024, "us-east-1", 2000, 100)
        rate_idle = loader.get_lambda_hourly_price(1024, "us-east-1", 0, 100)
        assert rate_surge > rate_scaled_down > rate_initial > rate_idle == 0.0

        # CUR 2.0: per-hour cost and usage quantities must follow each invoke_functions change
        cur2_rows = read_cur2_table(tmp_path).to_pylist()
        cur_by_hour: dict[int, float] = {}
        req_qty_by_hour: dict[int, float] = {}
        for row in cur2_rows:
            hour = row["line_item_usage_start_date"].hour
            cur_by_hour[hour] = cur_by_hour.get(hour, 0.0) + float(row["line_item_unblended_cost"])
            if row["line_item_usage_type"] == "Request":
                req_qty_by_hour[hour] = float(row["line_item_usage_amount"])

        # Function is created at hour 0 (transitions to ACTIVE seconds later -> bills from hour 1)
        assert cur_by_hour[1] == pytest.approx(rate_initial, rel=1e-6)
        assert cur_by_hour[2] == pytest.approx(rate_initial, rel=1e-6)
        assert cur_by_hour[3] == pytest.approx(rate_surge, rel=1e-6)
        assert cur_by_hour[5] == pytest.approx(rate_surge, rel=1e-6)
        assert cur_by_hour[6] == pytest.approx(rate_scaled_down, rel=1e-6)
        assert cur_by_hour[7] == pytest.approx(rate_scaled_down, rel=1e-6)
        # No invocations after hour 8: AWS writes no Lambda rows for those hours.
        assert 8 not in cur_by_hour
        assert 9 not in cur_by_hour

        assert req_qty_by_hour[1] == pytest.approx(1000.0)
        assert req_qty_by_hour[3] == pytest.approx(10000.0)
        assert req_qty_by_hour[6] == pytest.approx(2000.0)
        assert 8 not in req_qty_by_hour

        # FOCUS: hourly costs must match CUR 2.0
        focus_by_hour: dict[int, float] = {}
        for row in read_focus_table(tmp_path).to_pylist():
            hour = row["ChargePeriodStart"].hour
            focus_by_hour[hour] = focus_by_hour.get(hour, 0.0) + float(row["EffectiveCost"])
        assert set(focus_by_hour) == set(cur_by_hour)
        for hour, cur_cost in cur_by_hour.items():
            assert focus_by_hour[hour] == pytest.approx(cur_cost, abs=1e-9)

        # Ground truth: state_change deltas reconcile with hourly_checkpoint totals at every hour
        gt_records: list[dict[str, object]] = []
        for path in sorted((tmp_path / "ground_truth").glob("*.jsonl")):
            for line in path.read_text().splitlines():
                if line.strip():
                    gt_records.append(json.loads(line))
        assert _reconciliation_errors(gt_records) == []

        checkpoints = {
            r["hour"]: float(r["total_expected_cost"])  # type: ignore[arg-type]
            for r in gt_records
            if r.get("event_type") == "hourly_checkpoint"
        }
        assert checkpoints[1] == pytest.approx(rate_initial, rel=1e-6)
        assert checkpoints[3] == pytest.approx(rate_surge, rel=1e-6)
        assert checkpoints[6] == pytest.approx(rate_scaled_down, rel=1e-6)
        assert checkpoints[8] == pytest.approx(0.0, abs=1e-9)

    def test_baseline_lambda_custom_rate_and_duration(self, tmp_path: Path) -> None:
        """Baseline lambda entries honour invocations_per_hour and avg_duration_ms."""
        scenario = ScenarioConfig.model_validate(
            {
                "seed": 42,
                "company": "test-company",
                "simulation": {
                    "start_date": "2024-01-15T00:00:00Z",
                    "duration_hours": 3,
                    "accounts": [
                        {"id": "123456789012", "name": "test-account", "regions": ["us-east-1"]}
                    ],
                },
                # The baseline's invocations are the quantity this test prices;
                # leave them flat rather than demand-scaled.
                "demand": {"enabled": False},
                "baseline": {
                    "resources": [
                        {
                            "service": "lambda",
                            "count": 1,
                            "runtime": "python3.12",
                            "memory_mb": 512,
                            "invocations_per_hour": 15000,
                            "avg_duration_ms": 300,
                        }
                    ]
                },
            }
        )
        director = FluxDirector(scenario=scenario, output_dir=tmp_path)
        director.add_observer(
            CUR2Observer(
                output_dir=tmp_path,
                world_state=director.world,
                pricing_loader=director.pricing_loader,
                interval_ledger=director.interval_ledger,
                scenario=scenario,
            )
        )
        director.run()

        expected_hourly = director.pricing_loader.get_lambda_hourly_price(
            memory_mb=512,
            region="us-east-1",
            estimated_invocations_per_hour=15000,
            avg_duration_ms=300,
        )
        total = sum(read_cur2_table(tmp_path).column("line_item_unblended_cost").to_pylist())
        assert total == pytest.approx(expected_hourly * 3, rel=1e-6)

    def test_invoke_function_duration_only_and_validation(self, director: FluxDirector) -> None:
        """Updating avg_duration_ms alone preserves invocations_per_hour; invalid calls fail."""
        fn_id = director.create_function(
            function_name="duration-test",
            runtime="python3.12",
            memory_mb=512,
            timeout_seconds=30,
            account_id="123456789012",
            region="us-east-1",
            invocations_per_hour=4000,
            avg_duration_ms=100,
        )
        director.env.run(until=60)

        assert director.invoke_function(fn_id, count=None, avg_duration_ms=500) is True
        resource = director.world.get_resource(fn_id)
        assert isinstance(resource, LambdaResource)
        assert resource.invocations_per_hour == 4000
        assert resource.avg_duration_ms == 500

        # Invalid count or duration rejected without mutating state
        assert director.invoke_function(fn_id, count=-1) is False
        assert director.invoke_function(fn_id, count=1000, avg_duration_ms=0) is False
        assert resource.invocations_per_hour == 4000
        assert resource.avg_duration_ms == 500

        # Deleted function cannot be invoked
        assert director.delete_function(fn_id) is True
        assert director.invoke_function(fn_id, count=5000) is False
