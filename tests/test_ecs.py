"""Tests for ECS support in CURGen.

This module tests the ECS cluster, service, and task lifecycle, pricing calculations,
and observer output formats.
"""

from datetime import datetime
from pathlib import Path

import pytest

from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.models import (
    ECSClusterResource,
    ECSClusterState,
    ECSLaunchType,
    ECSServiceResource,
    ECSTaskResource,
    ECSTaskState,
    ResourceState,
)
from curgen.observers.cur2 import CUR2Observer
from curgen.pricing import PricingLoader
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


class TestECSClusterModel:
    """Tests for the ECSClusterResource model."""

    def test_ecs_cluster_creation(self) -> None:
        """Test creating an ECSClusterResource with required fields."""
        resource = ECSClusterResource(
            id="arn:aws:ecs:us-east-1:123456789012:cluster/my-cluster",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={"Environment": "test"},
            cluster_name="my-cluster",
            cluster_arn="arn:aws:ecs:us-east-1:123456789012:cluster/my-cluster",
        )

        assert resource.resource_type == "ecs_cluster"
        assert resource.cluster_name == "my-cluster"
        assert resource.ecs_state == ECSClusterState.PROVISIONING
        assert "FARGATE" in resource.capacity_providers

    def test_ecs_cluster_state_enum(self) -> None:
        """Test ECSClusterState enum values."""
        assert ECSClusterState.ACTIVE.value == "ACTIVE"
        assert ECSClusterState.PROVISIONING.value == "PROVISIONING"
        assert ECSClusterState.DEPROVISIONING.value == "DEPROVISIONING"
        assert ECSClusterState.INACTIVE.value == "INACTIVE"


class TestECSServiceModel:
    """Tests for the ECSServiceResource model."""

    def test_ecs_service_creation(self) -> None:
        """Test creating an ECSServiceResource with required fields."""
        resource = ECSServiceResource(
            id="arn:aws:ecs:us-east-1:123456789012:service/my-cluster/my-service",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={"Environment": "test"},
            service_name="my-service",
            service_arn="arn:aws:ecs:us-east-1:123456789012:service/my-cluster/my-service",
            cluster_arn="arn:aws:ecs:us-east-1:123456789012:cluster/my-cluster",
            task_definition="my-task:1",
            desired_count=3,
        )

        assert resource.resource_type == "ecs_service"
        assert resource.service_name == "my-service"
        assert resource.desired_count == 3
        assert resource.launch_type == ECSLaunchType.FARGATE


class TestECSTaskModel:
    """Tests for the ECSTaskResource model."""

    def test_ecs_task_creation(self) -> None:
        """Test creating an ECSTaskResource with required fields."""
        resource = ECSTaskResource(
            id="arn:aws:ecs:us-east-1:123456789012:task/my-cluster/abc123",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=datetime.now(),
            tags={"Environment": "test"},
            task_arn="arn:aws:ecs:us-east-1:123456789012:task/my-cluster/abc123",
            task_definition_arn="arn:aws:ecs:us-east-1:123456789012:task-definition/my-task:1",
            cluster_arn="arn:aws:ecs:us-east-1:123456789012:cluster/my-cluster",
            cpu="256",
            memory="512",
        )

        assert resource.resource_type == "ecs_task"
        assert resource.cpu == "256"
        assert resource.memory == "512"
        assert resource.launch_type == ECSLaunchType.FARGATE

    def test_ecs_task_state_enum(self) -> None:
        """Test ECSTaskState enum values."""
        assert ECSTaskState.PROVISIONING.value == "PROVISIONING"
        assert ECSTaskState.RUNNING.value == "RUNNING"
        assert ECSTaskState.STOPPED.value == "STOPPED"


class TestECSDirector:
    """Tests for ECS operations in FluxDirector."""

    def test_create_ecs_cluster(self, director: FluxDirector) -> None:
        """Test creating an ECS cluster."""
        cluster_arn = director.create_ecs_cluster(
            cluster_name="test-cluster",
            account_id="123456789012",
            region="us-east-1",
            tags={"Environment": "test"},
        )

        assert cluster_arn.startswith("arn:aws:ecs:")
        assert "test-cluster" in cluster_arn

        resource = director.world.get_resource(cluster_arn)
        assert resource is not None
        assert isinstance(resource, ECSClusterResource)
        assert resource.cluster_name == "test-cluster"
        assert resource.ecs_state == ECSClusterState.PROVISIONING

    def test_delete_ecs_cluster(self, director: FluxDirector) -> None:
        """Test deleting an ECS cluster."""
        # First create a cluster
        cluster_arn = director.create_ecs_cluster(
            cluster_name="test-cluster",
            account_id="123456789012",
            region="us-east-1",
        )

        # Run simulation to let it become ACTIVE
        director.env.run(until=20)

        resource = director.world.get_resource(cluster_arn)
        assert isinstance(resource, ECSClusterResource)
        assert resource.ecs_state == ECSClusterState.ACTIVE

        # Now delete it
        result = director.delete_ecs_cluster(cluster_arn)
        assert result is True
        assert resource.ecs_state == ECSClusterState.DEPROVISIONING

    def test_create_ecs_service(self, director: FluxDirector) -> None:
        """Test creating an ECS service."""
        # First create a cluster
        director.create_ecs_cluster(
            cluster_name="test-cluster",
            account_id="123456789012",
            region="us-east-1",
        )

        # Create a service
        service_arn = director.create_ecs_service(
            cluster_name="test-cluster",
            service_name="test-service",
            task_definition="my-task:1",
            desired_count=3,
            launch_type="FARGATE",
            cpu="512",
            memory="1024",
            account_id="123456789012",
            region="us-east-1",
            tags={"Application": "web"},
        )

        assert service_arn.startswith("arn:aws:ecs:")
        assert "test-service" in service_arn

        resource = director.world.get_resource(service_arn)
        assert resource is not None
        assert isinstance(resource, ECSServiceResource)
        assert resource.service_name == "test-service"
        assert resource.desired_count == 3
        assert resource.launch_type == ECSLaunchType.FARGATE

    def test_update_ecs_service(self, director: FluxDirector) -> None:
        """Test updating an ECS service."""
        # Create a service
        service_arn = director.create_ecs_service(
            cluster_name="test-cluster",
            service_name="test-service",
            task_definition="my-task:1",
            desired_count=2,
            launch_type="FARGATE",
            cpu="256",
            memory="512",
            account_id="123456789012",
            region="us-east-1",
        )

        resource = director.world.get_resource(service_arn)
        assert isinstance(resource, ECSServiceResource)

        # Update desired count
        result = director.update_ecs_service(service_arn, desired_count=5)
        assert result is True
        assert resource.desired_count == 5

    def test_run_ecs_task(self, director: FluxDirector) -> None:
        """Test running a standalone ECS task."""
        # Create a cluster first
        director.create_ecs_cluster(
            cluster_name="test-cluster",
            account_id="123456789012",
            region="us-east-1",
        )

        # Run a task
        task_arn = director.run_ecs_task(
            cluster_name="test-cluster",
            task_definition="my-task:1",
            launch_type="FARGATE",
            cpu="256",
            memory="512",
            account_id="123456789012",
            region="us-east-1",
            tags={"Job": "batch"},
        )

        assert task_arn.startswith("arn:aws:ecs:")
        assert "task" in task_arn

        resource = director.world.get_resource(task_arn)
        assert resource is not None
        assert isinstance(resource, ECSTaskResource)
        assert resource.cpu == "256"
        assert resource.memory == "512"

    def test_stop_ecs_task(self, director: FluxDirector) -> None:
        """Test stopping an ECS task."""
        # Run a task
        task_arn = director.run_ecs_task(
            cluster_name="test-cluster",
            task_definition="my-task:1",
            launch_type="FARGATE",
            cpu="256",
            memory="512",
            account_id="123456789012",
            region="us-east-1",
        )

        # Run simulation to let it become RUNNING
        director.env.run(until=20)

        resource = director.world.get_resource(task_arn)
        assert isinstance(resource, ECSTaskResource)
        assert resource.ecs_task_state == ECSTaskState.RUNNING

        # Stop it
        result = director.stop_ecs_task(task_arn)
        assert result is True
        assert resource.ecs_task_state == ECSTaskState.STOPPING


class TestECSPricing:
    """Tests for ECS pricing calculations."""

    def test_ecs_fargate_hourly_price(self, pricing_loader: PricingLoader) -> None:
        """Test ECS Fargate hourly price calculation."""
        price = pricing_loader.get_ecs_fargate_hourly_price(
            cpu="256",
            memory="512",
            region="us-east-1",
            spot=False,
        )
        # 0.25 vCPU * $0.04048 + 0.5 GB * $0.004445
        assert price > 0.01
        assert price < 0.02

    def test_ecs_fargate_spot_price(self, pricing_loader: PricingLoader) -> None:
        """Test ECS Fargate Spot pricing is lower than on-demand."""
        on_demand = pricing_loader.get_ecs_fargate_hourly_price(
            cpu="256",
            memory="512",
            region="us-east-1",
            spot=False,
        )
        spot = pricing_loader.get_ecs_fargate_hourly_price(
            cpu="256",
            memory="512",
            region="us-east-1",
            spot=True,
        )
        assert spot < on_demand

    def test_ecs_service_hourly_price(self, pricing_loader: PricingLoader) -> None:
        """Test ECS service hourly price calculation."""
        price = pricing_loader.get_ecs_service_hourly_price(
            cpu="512",
            memory="1024",
            desired_count=3,
            launch_type="FARGATE",
            region="us-east-1",
        )
        # Should be 3x the single task price
        single_price = pricing_loader.get_ecs_fargate_hourly_price(
            cpu="512",
            memory="1024",
            region="us-east-1",
        )
        assert abs(price - single_price * 3) < 0.001


class TestECSSelector:
    """Tests for ECS resource selection."""

    def test_select_ecs_cluster_by_name(self, world_state: WorldState) -> None:
        """Test selecting ECS clusters by name."""
        cluster = ECSClusterResource(
            id="arn:aws:ecs:us-east-1:123456789012:cluster/my-cluster",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            cluster_name="my-cluster",
            cluster_arn="arn:aws:ecs:us-east-1:123456789012:cluster/my-cluster",
        )
        world_state.add_resource(cluster)

        selected = select_resources(world_state, "cluster_name=my-cluster", 10)
        assert len(selected) == 1
        assert selected[0].id == cluster.id

    def test_select_ecs_service_by_launch_type(self, world_state: WorldState) -> None:
        """Test selecting ECS services by launch type."""
        service1 = ECSServiceResource(
            id="arn:aws:ecs:us-east-1:123456789012:service/cluster/svc1",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            service_name="svc1",
            service_arn="arn:aws:ecs:us-east-1:123456789012:service/cluster/svc1",
            cluster_arn="arn:aws:ecs:us-east-1:123456789012:cluster/my-cluster",
            task_definition="task:1",
            launch_type=ECSLaunchType.FARGATE,
        )
        service2 = ECSServiceResource(
            id="arn:aws:ecs:us-east-1:123456789012:service/cluster/svc2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            service_name="svc2",
            service_arn="arn:aws:ecs:us-east-1:123456789012:service/cluster/svc2",
            cluster_arn="arn:aws:ecs:us-east-1:123456789012:cluster/my-cluster",
            task_definition="task:1",
            launch_type=ECSLaunchType.EC2,
        )
        world_state.add_resource(service1)
        world_state.add_resource(service2)

        selected = select_resources(world_state, "launch_type=FARGATE", 10)
        assert len(selected) == 1
        assert selected[0].id == service1.id


class TestECSObservers:
    """Tests for ECS observer output."""

    def test_ecs_cur_records(self, tmp_path: Path, pricing_loader: PricingLoader) -> None:
        """Test that ECS resources generate CUR records."""
        # Create scenario with ECS events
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
                    "action": "create_ecs_clusters",
                    "count": 1,
                    "cluster_name": "test-cluster",
                },
                {
                    "hour": 0,
                    "action": "create_ecs_services",
                    "count": 1,
                    "cluster_name": "test-cluster",
                    "task_definition": "task:1",
                    "desired_size": 2,
                    "launch_type": "FARGATE",
                },
            ],
        }
        scenario = ScenarioConfig.model_validate(scenario_data)
        director = FluxDirector(scenario=scenario, output_dir=tmp_path)

        cur_observer = CUR2Observer(
            output_dir=tmp_path,
            world_state=director.world,
            pricing_loader=pricing_loader,
            interval_ledger=director.interval_ledger,
            scenario=scenario,
        )
        director.add_observer(cur_observer)

        # Run full simulation
        director.run()
        cur_observer.finalize()

        # Check that CUR2 file was created and contains billable ECS service rows.
        #
        # This used to only check file existence: `_transition_ecs_service_tasks_running`
        # (director.py) set `resource.running_count` directly without going
        # through `_record_billing_change`, so the interval ledger never
        # observed the running_count > 0 transition that `is_billable()`
        # requires for ECSServiceResource, and this scenario's service never
        # accrued billable rows. Fixed in director.py (the delayed transition
        # now calls `_record_billing_change` after setting running_count) -
        # this assertion was strengthened accordingly.
        table = read_cur2_table(tmp_path)
        assert table.num_rows > 0, "Expected billable ECS service rows after the running_count fix"
        assert set(table.column("line_item_product_code").to_pylist()) == {"AmazonECS"}


class TestECSScenarioExecution:
    """Tests for ECS scenario execution."""

    def test_ecs_scripted_events(self, tmp_path: Path) -> None:
        """Test executing ECS scripted events."""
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
                    "action": "create_ecs_clusters",
                    "count": 1,
                    "cluster_name": "prod-cluster",
                },
                {
                    "hour": 1,
                    "action": "create_ecs_services",
                    "count": 2,
                    "cluster_name": "prod-cluster",
                    "task_definition": "web-app:1",
                    "desired_size": 3,
                    "launch_type": "FARGATE",
                },
                {
                    "hour": 12,
                    "action": "run_ecs_tasks",
                    "count": 5,
                    "cluster_name": "prod-cluster",
                    "task_definition": "batch-job:1",
                    "cpu": "1024",
                    "memory": "2048",
                },
                {
                    "hour": 24,
                    "action": "update_ecs_services",
                    "count": 1,
                    "desired_size": 5,
                    "selector": "resource_type=ecs_service",
                },
            ],
        }
        scenario = ScenarioConfig.model_validate(scenario_data)
        director = FluxDirector(scenario=scenario, output_dir=tmp_path)

        # Run simulation
        director.run()

        # Verify resources were created
        clusters = [
            r for r in director.world.resources.values() if isinstance(r, ECSClusterResource)
        ]
        services = [
            r for r in director.world.resources.values() if isinstance(r, ECSServiceResource)
        ]
        tasks = [r for r in director.world.resources.values() if isinstance(r, ECSTaskResource)]

        assert len(clusters) == 1
        assert len(services) == 2
        assert len(tasks) == 5
        assert director.total_events_executed == 4

    def test_create_ecs_services_same_name_count_gt_1_generates_unique_ids(
        self, director: FluxDirector
    ) -> None:
        """Regression test for batch-creating ECS services with a shared,
        explicit service_name and count > 1.

        Reproduces the crash seen running
        scenarios/production_realistic_full.yaml:
            Error: Simulation failed: Resource
            arn:aws:ecs:us-east-1:111222333444:service/ecs-cluster-1/api-service
            already exists

        Before the fix, ``create_ecs_services`` reused the literal
        ``service_name`` verbatim for every iteration of the count loop, so
        all N services built the identical ARN
        (``cluster_name`` + ``service_name`` are the only ARN inputs) and
        ``world.add_resource`` raised ``ValueError`` on the second one. AWS
        requires service names to be unique per (cluster, ACTIVE service),
        so count > 1 with an explicit name must fan out into distinct names,
        the same base-name-or-generate idiom used elsewhere in director.py.
        """
        cluster_event = ScriptedEvent(
            hour=0,
            action="create_ecs_clusters",
            count=1,
            cluster_name="ecs-cluster-1",
        )
        director._execute_scripted_event(cluster_event)

        service_event = ScriptedEvent(
            hour=0,
            action="create_ecs_services",
            count=25,
            cluster_name="ecs-cluster-1",
            service_name="api-service",
            task_definition="api-task:1",
            launch_type="FARGATE",
            desired_size=10,
            cpu="1024",
            memory="2048",
        )

        # Before the fix this raised:
        #   ValueError: Resource arn:aws:ecs:...:service/ecs-cluster-1/api-service already exists
        director._execute_scripted_event(service_event)

        services = [
            r for r in director.world.resources.values() if isinstance(r, ECSServiceResource)
        ]
        assert len(services) == 25

        service_ids = {r.id for r in services}
        assert len(service_ids) == 25  # every ARN is unique

        service_names = {r.service_name for r in services}
        assert len(service_names) == 25  # every service_name is unique
        for name in service_names:
            assert name.startswith("api-service")

    def test_create_ecs_services_single_explicit_name_is_used_verbatim(
        self, director: FluxDirector
    ) -> None:
        """count == 1 with an explicit service_name must keep the exact
        name (no suffix, no extra world.random draw) - this is the common
        single-service case and must stay byte-identical to pre-fix output.
        """
        cluster_event = ScriptedEvent(
            hour=0,
            action="create_ecs_clusters",
            count=1,
            cluster_name="ecs-cluster-1",
        )
        director._execute_scripted_event(cluster_event)

        service_event = ScriptedEvent(
            hour=0,
            action="create_ecs_services",
            count=1,
            cluster_name="ecs-cluster-1",
            service_name="api-service",
            task_definition="api-task:1",
            launch_type="FARGATE",
        )
        director._execute_scripted_event(service_event)

        services = [
            r for r in director.world.resources.values() if isinstance(r, ECSServiceResource)
        ]
        assert len(services) == 1
        assert services[0].service_name == "api-service"


class TestECSDecomposition:
    """Tests for ECS Fargate/service pricing decomposition into structured LineItems."""

    def test_price_ecs_fargate_returns_vcpu_and_memory_items(
        self, pricing_loader: PricingLoader
    ) -> None:
        items = pricing_loader.price_ecs_fargate(cpu="512", memory="1024", region="us-east-1")
        assert len(items) == 2
        usage_types = {item.usage_type for item in items}
        assert usage_types == {"Fargate-vCPU-Hours:perCPU", "Fargate-GB-Hours"}
        for item in items:
            assert item.cost == item.quantity * item.rate

    def test_price_ecs_fargate_matches_summing_wrapper(self, pricing_loader: PricingLoader) -> None:
        from curgen.pricing import sum_line_items

        items = pricing_loader.price_ecs_fargate(cpu="256", memory="512", region="us-east-1")
        wrapper_price = pricing_loader.get_ecs_fargate_hourly_price(
            cpu="256", memory="512", region="us-east-1"
        )
        assert abs(sum_line_items(items) - wrapper_price) < 1e-9

    @pytest.mark.parametrize("desired_count", [1, 3, 10])
    def test_price_ecs_service_scales_task_line_items_by_desired_count(
        self, pricing_loader: PricingLoader, desired_count: int
    ) -> None:
        task_items = pricing_loader.price_ecs_fargate(cpu="256", memory="512", region="us-east-1")
        service_items = pricing_loader.price_ecs_service(
            cpu="256",
            memory="512",
            desired_count=desired_count,
            launch_type="FARGATE",
            region="us-east-1",
        )
        assert len(service_items) == len(task_items) == 2
        for task_item, service_item in zip(task_items, service_items, strict=True):
            assert service_item.usage_type == task_item.usage_type
            assert service_item.rate == task_item.rate
            assert service_item.quantity == task_item.quantity * desired_count

    def test_price_ecs_service_matches_summing_wrapper(self, pricing_loader: PricingLoader) -> None:
        from curgen.pricing import sum_line_items

        items = pricing_loader.price_ecs_service(
            cpu="512",
            memory="1024",
            desired_count=4,
            launch_type="FARGATE_SPOT",
            region="us-east-1",
        )
        wrapper_price = pricing_loader.get_ecs_service_hourly_price(
            cpu="512",
            memory="1024",
            desired_count=4,
            launch_type="FARGATE_SPOT",
            region="us-east-1",
        )
        assert abs(sum_line_items(items) - wrapper_price) < 1e-9

    def test_price_ecs_service_ec2_launch_type_has_no_ecs_line(
        self, pricing_loader: PricingLoader
    ) -> None:
        items = pricing_loader.price_ecs_service(
            cpu="256", memory="512", desired_count=2, launch_type="EC2", region="us-east-1"
        )
        # EC2 launch type has no ECS charge; AWS bills the instances as EC2.
        assert items == []
