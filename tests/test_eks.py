"""Tests for EKS support in CURGen.

This module tests the EKS cluster and node group lifecycle, pricing calculations,
and observer output formats.
"""

from datetime import datetime
from decimal import Decimal
from pathlib import Path

import pytest

from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.models import (
    EKSClusterResource,
    EKSClusterState,
    EKSNodeGroupResource,
    EKSNodeGroupState,
    ResourceState,
)
from curgen.observers.cur2 import CUR2Observer
from curgen.pricing import PricingLoader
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


class TestEKSClusterModel:
    """Tests for the EKSClusterResource model."""

    def test_eks_cluster_creation(self) -> None:
        """Test creating an EKSClusterResource with required fields."""
        resource = EKSClusterResource(
            id="arn:aws:eks:us-east-1:123456789012:cluster/my-cluster",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={"Environment": "test"},
            cluster_name="my-cluster",
            cluster_arn="arn:aws:eks:us-east-1:123456789012:cluster/my-cluster",
            kubernetes_version="1.29",
            endpoint="https://abc123.gr7.us-east-1.eks.amazonaws.com",
            role_arn="arn:aws:iam::123456789012:role/eks-cluster-role",
        )

        assert resource.resource_type == "eks_cluster"
        assert resource.cluster_name == "my-cluster"
        assert resource.kubernetes_version == "1.29"
        assert resource.eks_state == EKSClusterState.CREATING

    def test_eks_cluster_state_enum(self) -> None:
        """Test EKSClusterState enum values."""
        assert EKSClusterState.CREATING.value == "CREATING"
        assert EKSClusterState.ACTIVE.value == "ACTIVE"
        assert EKSClusterState.DELETING.value == "DELETING"
        assert EKSClusterState.FAILED.value == "FAILED"


class TestEKSNodeGroupModel:
    """Tests for the EKSNodeGroupResource model."""

    def test_eks_nodegroup_creation(self) -> None:
        """Test creating an EKSNodeGroupResource with required fields."""
        resource = EKSNodeGroupResource(
            id="arn:aws:eks:us-east-1:123456789012:nodegroup/my-cluster/my-ng/abc123",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            tags={"Environment": "test"},
            nodegroup_name="my-ng",
            nodegroup_arn="arn:aws:eks:us-east-1:123456789012:nodegroup/my-cluster/my-ng/abc123",
            cluster_name="my-cluster",
            node_role_arn="arn:aws:iam::123456789012:role/eks-node-role",
            instance_types=["t3.medium"],
            desired_size=2,
            min_size=1,
            max_size=3,
        )

        assert resource.resource_type == "eks_nodegroup"
        assert resource.nodegroup_name == "my-ng"
        assert resource.cluster_name == "my-cluster"
        assert resource.instance_types == ["t3.medium"]
        assert resource.desired_size == 2
        assert resource.nodegroup_state == EKSNodeGroupState.CREATING


class TestEKSDirector:
    """Tests for EKS operations in FluxDirector."""

    def test_create_eks_cluster(self, director: FluxDirector) -> None:
        """Test creating an EKS cluster."""
        cluster_arn = director.create_eks_cluster(
            cluster_name="test-cluster",
            kubernetes_version="1.29",
            account_id="123456789012",
            region="us-east-1",
            tags={"Environment": "test"},
        )

        assert cluster_arn.startswith("arn:aws:eks:")
        assert "test-cluster" in cluster_arn

        resource = director.world.get_resource(cluster_arn)
        assert resource is not None
        assert isinstance(resource, EKSClusterResource)
        assert resource.cluster_name == "test-cluster"
        assert resource.kubernetes_version == "1.29"
        assert resource.eks_state == EKSClusterState.CREATING

    def test_delete_eks_cluster(self, director: FluxDirector) -> None:
        """Test deleting an EKS cluster."""
        # First create a cluster
        cluster_arn = director.create_eks_cluster(
            cluster_name="test-cluster",
            kubernetes_version="1.29",
            account_id="123456789012",
            region="us-east-1",
        )

        # Run simulation to let it become ACTIVE
        director.env.run(until=200)

        resource = director.world.get_resource(cluster_arn)
        assert resource is not None
        assert isinstance(resource, EKSClusterResource)
        assert resource.eks_state == EKSClusterState.ACTIVE

        # Now delete it
        result = director.delete_eks_cluster(cluster_arn)
        assert result is True
        assert resource.eks_state == EKSClusterState.DELETING

    def test_create_eks_nodegroup(self, director: FluxDirector) -> None:
        """Test creating an EKS node group."""
        # First create a cluster
        director.create_eks_cluster(
            cluster_name="test-cluster",
            kubernetes_version="1.29",
            account_id="123456789012",
            region="us-east-1",
        )

        # Create a node group
        nodegroup_arn = director.create_eks_nodegroup(
            cluster_name="test-cluster",
            nodegroup_name="test-nodegroup",
            instance_types=["t3.medium", "t3.large"],
            desired_size=3,
            min_size=1,
            max_size=5,
            disk_size=20,
            account_id="123456789012",
            region="us-east-1",
            tags={"Role": "worker"},
        )

        assert nodegroup_arn.startswith("arn:aws:eks:")
        assert "test-nodegroup" in nodegroup_arn

        resource = director.world.get_resource(nodegroup_arn)
        assert resource is not None
        assert isinstance(resource, EKSNodeGroupResource)
        assert resource.nodegroup_name == "test-nodegroup"
        assert resource.cluster_name == "test-cluster"
        assert resource.desired_size == 3
        assert resource.instance_types == ["t3.medium", "t3.large"]

    def test_scale_eks_nodegroup(self, director: FluxDirector) -> None:
        """Test scaling an EKS node group."""
        # Create a node group
        nodegroup_arn = director.create_eks_nodegroup(
            cluster_name="test-cluster",
            nodegroup_name="test-nodegroup",
            instance_types=["t3.medium"],
            desired_size=2,
            min_size=1,
            max_size=5,
            disk_size=20,
            account_id="123456789012",
            region="us-east-1",
        )

        # Run simulation to let it become ACTIVE
        director.env.run(until=200)

        resource = director.world.get_resource(nodegroup_arn)
        assert isinstance(resource, EKSNodeGroupResource)
        assert resource.nodegroup_state == EKSNodeGroupState.ACTIVE

        # Scale it
        result = director.scale_eks_nodegroup(
            nodegroup_arn,
            desired_size=5,
            min_size=2,
            max_size=10,
        )
        assert result is True
        assert resource.desired_size == 5
        assert resource.min_size == 2
        assert resource.max_size == 10
        assert resource.nodegroup_state == EKSNodeGroupState.UPDATING


class TestEKSPricing:
    """Tests for EKS pricing calculations."""

    def test_eks_cluster_hourly_price(self, pricing_loader: PricingLoader) -> None:
        """Test EKS cluster hourly price retrieval."""
        price = pricing_loader.get_eks_cluster_hourly_price(region="us-east-1")
        assert price == 0.10  # $0.10/hour for EKS control plane

    def test_eks_nodegroup_hourly_price(self, pricing_loader: PricingLoader) -> None:
        """Test EKS node group hourly price calculation."""
        price = pricing_loader.get_eks_nodegroup_hourly_price(
            instance_types=["t3.medium"],
            desired_size=3,
            region="us-east-1",
        )
        # 3 t3.medium instances at ~$0.0416/hour each
        assert price > 0.12
        assert price < 0.15


class TestEKSSelector:
    """Tests for EKS resource selection."""

    def test_select_eks_cluster_by_name(self, world_state: WorldState) -> None:
        """Test selecting EKS clusters by name."""
        # Add a cluster
        cluster = EKSClusterResource(
            id="arn:aws:eks:us-east-1:123456789012:cluster/my-cluster",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            cluster_name="my-cluster",
            cluster_arn="arn:aws:eks:us-east-1:123456789012:cluster/my-cluster",
            endpoint="https://abc123.gr7.us-east-1.eks.amazonaws.com",
            role_arn="arn:aws:iam::123456789012:role/eks-cluster-role",
        )
        world_state.add_resource(cluster)

        # Select by cluster_name
        selected = select_resources(world_state, "cluster_name=my-cluster", 10)
        assert len(selected) == 1
        assert selected[0].id == cluster.id

    def test_select_eks_nodegroup_by_cluster(self, world_state: WorldState) -> None:
        """Test selecting EKS node groups by cluster name."""
        # Add node groups for different clusters
        ng1 = EKSNodeGroupResource(
            id="arn:aws:eks:us-east-1:123456789012:nodegroup/cluster-a/ng1/abc",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            nodegroup_name="ng1",
            nodegroup_arn="arn:aws:eks:us-east-1:123456789012:nodegroup/cluster-a/ng1/abc",
            cluster_name="cluster-a",
            node_role_arn="arn:aws:iam::123456789012:role/eks-node-role",
        )
        ng2 = EKSNodeGroupResource(
            id="arn:aws:eks:us-east-1:123456789012:nodegroup/cluster-b/ng2/def",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime.now(),
            nodegroup_name="ng2",
            nodegroup_arn="arn:aws:eks:us-east-1:123456789012:nodegroup/cluster-b/ng2/def",
            cluster_name="cluster-b",
            node_role_arn="arn:aws:iam::123456789012:role/eks-node-role",
        )
        world_state.add_resource(ng1)
        world_state.add_resource(ng2)

        # Select by cluster_name
        selected = select_resources(world_state, "cluster_name=cluster-a", 10)
        assert len(selected) == 1
        assert selected[0].id == ng1.id


class TestEKSObservers:
    """Tests for EKS observer output."""

    def test_eks_cur_records(self, tmp_path: Path, pricing_loader: PricingLoader) -> None:
        """Test that EKS resources generate CUR records."""
        # Create scenario with EKS events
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
                    "action": "create_eks_clusters",
                    "count": 1,
                    "cluster_name": "test-cluster",
                },
                {
                    "hour": 0,
                    "action": "create_eks_nodegroups",
                    "count": 1,
                    "cluster_name": "test-cluster",
                    "instance_types": ["t3.medium"],
                    "desired_size": 2,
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

        # Check that CUR2 file was created with EKS line items
        table = read_cur2_table(tmp_path)
        assert table.num_rows > 0
        assert any(
            "eks" in rid.lower() for rid in table.column("line_item_resource_id").to_pylist()
        )


class TestEKSScenarioExecution:
    """Tests for EKS scenario execution."""

    def test_eks_scripted_events(self, tmp_path: Path) -> None:
        """Test executing EKS scripted events."""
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
                    "action": "create_eks_clusters",
                    "count": 1,
                    "cluster_name": "prod-cluster",
                    "kubernetes_version": "1.29",
                },
                {
                    "hour": 1,
                    "action": "create_eks_nodegroups",
                    "count": 2,
                    "cluster_name": "prod-cluster",
                    "instance_types": ["t3.medium"],
                    "desired_size": 3,
                },
                {
                    "hour": 24,
                    "action": "scale_eks_nodegroups",
                    "count": 1,
                    "desired_size": 5,
                    "selector": "resource_type=eks_nodegroup",
                },
            ],
        }
        scenario = ScenarioConfig.model_validate(scenario_data)
        director = FluxDirector(scenario=scenario, output_dir=tmp_path)

        # Run simulation
        director.run()

        # Verify resources were created
        clusters = [
            r for r in director.world.resources.values() if isinstance(r, EKSClusterResource)
        ]
        nodegroups = [
            r for r in director.world.resources.values() if isinstance(r, EKSNodeGroupResource)
        ]

        assert len(clusters) == 1
        assert len(nodegroups) == 2
        assert director.total_events_executed == 3


class TestEKSDecomposition:
    """Tests for EKS pricing decomposition into structured LineItems."""

    def test_price_eks_cluster_is_single_line_item(self, pricing_loader: PricingLoader) -> None:
        """EKS cluster control plane has no sub-components: single LineItem is intentional."""
        items = pricing_loader.price_eks_cluster(region="us-east-1")
        assert len(items) == 1
        assert items[0].usage_type == "AmazonEKS-Hours:perCluster"

    def test_price_eks_nodegroup_one_item_per_instance_type(
        self, pricing_loader: PricingLoader
    ) -> None:
        """price_eks_nodegroup returns one LineItem per distinct instance type."""
        items = pricing_loader.price_eks_nodegroup(
            instance_types=["t3.medium", "m5.large"],
            desired_size=4,
            region="us-east-1",
        )
        assert len(items) == 2
        by_type = {item.product_attributes["instance_type"]: item for item in items}
        assert by_type["t3.medium"].quantity == Decimal(2)
        assert by_type["m5.large"].quantity == Decimal(2)
        assert by_type["t3.medium"].rate == Decimal("0.0416")
        assert by_type["m5.large"].rate == Decimal("0.096")

    def test_price_eks_nodegroup_remainder_goes_to_first_type(
        self, pricing_loader: PricingLoader
    ) -> None:
        """Remainder nodes (desired_size not evenly divisible) go to the first instance type."""
        items = pricing_loader.price_eks_nodegroup(
            instance_types=["t3.medium", "m5.large"],
            desired_size=5,
            region="us-east-1",
        )
        by_type = {item.product_attributes["instance_type"]: item for item in items}
        assert by_type["t3.medium"].quantity == Decimal(3)
        assert by_type["m5.large"].quantity == Decimal(2)

    def test_price_eks_nodegroup_matches_summing_wrapper(
        self, pricing_loader: PricingLoader
    ) -> None:
        from curgen.pricing import sum_line_items

        items = pricing_loader.price_eks_nodegroup(
            instance_types=["t3.medium", "m5.large", "m5.xlarge"],
            desired_size=7,
            region="us-east-1",
        )
        wrapper_price = pricing_loader.get_eks_nodegroup_hourly_price(
            instance_types=["t3.medium", "m5.large", "m5.xlarge"],
            desired_size=7,
            region="us-east-1",
        )
        assert abs(sum_line_items(items) - wrapper_price) < 1e-9
