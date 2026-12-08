"""Tests for the billing-change chokepoint helper.

Verifies that FluxDirector._record_billing_change routes every state transition
and every audited priced-attribute mutation (including the 4 seed priced-attribute cases) into
the IntervalLedger -- the single chokepoint CUR rows are rendered from.

These assertions used to read a separate ``director.billing_change_ledger`` list.
That list was removed as vestigial: nothing consumed it, and it stored live ``Resource`` references, so a
mutation after the fact silently rewrote the "history" it had recorded. The
tests now spy on the interval ledger instead, which snapshots the billing key.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from curgen.billing_interval import BillingInterval, extract_billing_key
from curgen.director import FluxDirector
from curgen.models import (
    CloudFrontDistributionResource,
    CloudFrontState,
    DynamoDBResource,
    EBSResource,
    EC2Resource,
    ECSServiceResource,
    EKSNodeGroupResource,
    ElastiCacheResource,
    LambdaResource,
    OpenSearchResource,
    Resource,
    ResourceState,
    S3BucketResource,
)
from curgen.scenario import AccountConfig, ScenarioConfig, SimulationConfig


@pytest.fixture
def test_scenario() -> ScenarioConfig:
    """Create a minimal scenario configuration for testing."""
    return ScenarioConfig(
        scenario_name="Chokepoint Test Scenario",
        version="1.0",
        company="TestCorp",
        simulation=SimulationConfig(
            start_date=datetime(2024, 1, 1, 0, 0, 0),
            duration_hours=24,
            accounts=[
                AccountConfig(
                    id="123456789012",
                    name="test-account",
                    regions=["us-east-1"],
                )
            ],
        ),
        seed=42,
        scripted_events=[],
    )


@pytest.fixture
def director(test_scenario: ScenarioConfig, tmp_path: Path) -> FluxDirector:
    """Create a FluxDirector instance for testing."""
    return FluxDirector(scenario=test_scenario, output_dir=tmp_path)


@pytest.fixture
def ledger_spy(
    director: FluxDirector, monkeypatch: pytest.MonkeyPatch
) -> list[tuple[str, datetime]]:
    """Record every (resource_id, timestamp) the chokepoint sends to the ledger.

    Wraps the real ``record_change`` so the ledger keeps behaving normally --
    these tests care that a mutation is *routed*, not what the ledger does with
    the billing key.
    """
    calls: list[tuple[str, datetime]] = []
    original = director.interval_ledger.record_change

    def spy(resource: Resource, timestamp: datetime) -> BillingInterval | None:
        calls.append((resource.id, timestamp))
        return original(resource, timestamp)

    monkeypatch.setattr(director.interval_ledger, "record_change", spy)
    return calls


def recorded_for(calls: list[tuple[str, datetime]], resource_id: str) -> int:
    """How many times the chokepoint recorded a change for one resource."""
    return sum(1 for rid, _ in calls if rid == resource_id)


class TestBillingChokepointLedger:
    """Tests for basic ledger recording and state change integration."""

    def test_direct_record_billing_change(
        self, director: FluxDirector, ledger_spy: list[tuple[str, datetime]]
    ) -> None:
        """Test that _record_billing_change directly drives the interval ledger."""
        assert director.interval_ledger.active_intervals == {}

        resource = EC2Resource(
            id="i-test123",
            resource_type="ec2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=datetime(2024, 1, 1),
            instance_type="t3.micro",
            launch_time=datetime(2024, 1, 1),
        )
        ts = datetime(2024, 1, 1, 1, 0, 0)
        director._record_billing_change(resource, ts)

        assert recorded_for(ledger_spy, resource.id) == 1
        assert ledger_spy[0] == (resource.id, ts)

        active = director.interval_ledger.active_intervals[resource.id]
        assert active.start_time == ts
        # The ledger snapshots the billing key rather than a live resource ref.
        assert active.key == extract_billing_key(resource)

    def test_state_change_records_billing_change(
        self, director: FluxDirector, ledger_spy: list[tuple[str, datetime]]
    ) -> None:
        """Test that _notify_state_change calls _record_billing_change."""
        resource = EC2Resource(
            id="i-test456",
            resource_type="ec2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.PENDING,
            created_at=datetime(2024, 1, 1),
            instance_type="t3.micro",
            launch_time=datetime(2024, 1, 1),
        )
        ts = datetime(2024, 1, 1, 2, 0, 0)
        director._notify_state_change(resource, ResourceState.PENDING, ResourceState.RUNNING, ts)

        assert recorded_for(ledger_spy, resource.id) == 1
        assert ledger_spy[0] == (resource.id, ts)


class TestPricedAttributeSeedCases:
    """Tests asserting the 4 seed priced-attribute cases record to the billing change ledger."""

    def test_dynamodb_update_table_capacity(
        self, director: FluxDirector, ledger_spy: list[tuple[str, datetime]]
    ) -> None:
        """Seed case 1: update_table_capacity mutates RCU/WCU and records changes."""
        table_id = director.create_table(
            table_name="billing-test-table",
            billing_mode="PROVISIONED",
            account_id="123456789012",
            region="us-east-1",
            rcu=5,
            wcu=5,
        )
        # Advance simulation to let table become ACTIVE
        director.env.run(until=60)

        # Update capacity
        ok = director.update_table_capacity(table_id, rcu=25, wcu=35)
        assert ok is True

        # Check ledger recorded the change
        assert recorded_for(ledger_spy, table_id) >= 1

        resource = director.world.get_resource(table_id)
        assert isinstance(resource, DynamoDBResource)
        assert resource.read_capacity_units == 25
        assert resource.write_capacity_units == 35

    def test_s3_update_bucket_storage(
        self, director: FluxDirector, ledger_spy: list[tuple[str, datetime]]
    ) -> None:
        """Seed case 2: update_s3_bucket_storage mutates storage and records change."""
        bucket_arn = director.create_s3_bucket(
            bucket_name="billing-test-bucket",
            account_id="123456789012",
            region="us-east-1",
        )
        director.env.run(until=60)

        # Update storage (this does NOT emit a state change, purely priced attribute mutation)
        new_storage_bytes = 100 * 1024 * 1024 * 1024  # 100 GB
        ok = director.update_s3_bucket_storage(
            bucket_arn,
            storage_bytes=new_storage_bytes,
            object_count=5000,
        )
        assert ok is True

        assert recorded_for(ledger_spy, bucket_arn) >= 1

        resource = director.world.get_resource(bucket_arn)
        assert isinstance(resource, S3BucketResource)
        assert resource.storage_bytes == new_storage_bytes
        assert resource.object_count == 5000

    def test_eks_scale_nodegroup(
        self, director: FluxDirector, ledger_spy: list[tuple[str, datetime]]
    ) -> None:
        """Seed case 3: scale_eks_nodegroup mutates desired_size and records change."""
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
        director.env.run(until=200)

        ok = director.scale_eks_nodegroup(
            nodegroup_arn,
            desired_size=6,
            min_size=2,
            max_size=10,
        )
        assert ok is True

        assert recorded_for(ledger_spy, nodegroup_arn) >= 1

        resource = director.world.get_resource(nodegroup_arn)
        assert isinstance(resource, EKSNodeGroupResource)
        assert resource.desired_size == 6

    def test_ebs_modify_volume(
        self, director: FluxDirector, ledger_spy: list[tuple[str, datetime]]
    ) -> None:
        """Seed case 4: modify_volume mutates size_gb/iops/throughput and records change."""
        volume_id = director.create_volume(
            volume_type="gp3",
            size_gb=50,
            account_id="123456789012",
            region="us-east-1",
        )
        director.env.run(until=60)

        ok = director.modify_volume(
            volume_id,
            new_size_gb=150,
            new_iops=4000,
            new_throughput=250,
        )
        assert ok is True

        assert recorded_for(ledger_spy, volume_id) >= 1

        resource = director.world.get_resource(volume_id)
        assert isinstance(resource, EBSResource)
        assert resource.size_gb == 150
        assert resource.iops == 4000
        assert resource.throughput == 250


class TestAuditedMutationSites:
    """Tests for the remaining audited mutation sites from priced-attribute-mutations.md."""

    def test_ec2_modify_instance_type(
        self, director: FluxDirector, ledger_spy: list[tuple[str, datetime]]
    ) -> None:
        """Test modify_instance_type records billing change on stopped instance."""
        instance_id = director.launch_instance(
            instance_type="t3.micro",
            account_id="123456789012",
            region="us-east-1",
        )
        # Instance launch takes 30-90 seconds to transition to RUNNING
        director.env.run(until=100)

        # Stop instance first (required by modify_instance_type, takes 10-30 seconds)
        stop_ok = director.stop_instance(instance_id)
        assert stop_ok is True
        director.env.run(until=150)

        ok = director.modify_instance_type(instance_id, "t3.large")
        assert ok is True

        assert recorded_for(ledger_spy, instance_id) >= 1

        resource = director.world.get_resource(instance_id)
        assert isinstance(resource, EC2Resource)
        assert resource.instance_type == "t3.large"

    def test_ecs_update_ecs_service(
        self, director: FluxDirector, ledger_spy: list[tuple[str, datetime]]
    ) -> None:
        """Test update_ecs_service records billing change for desired_count changes."""
        service_arn = director.create_ecs_service(
            cluster_name="test-cluster",
            service_name="test-service",
            task_definition="app:1",
            desired_count=2,
            launch_type="FARGATE",
            cpu="256",
            memory="512",
            account_id="123456789012",
            region="us-east-1",
        )
        director.env.run(until=60)

        ok = director.update_ecs_service(service_arn, desired_count=5)
        assert ok is True

        assert recorded_for(ledger_spy, service_arn) >= 1

        resource = director.world.get_resource(service_arn)
        assert isinstance(resource, ECSServiceResource)
        assert resource.desired_count == 5

    def test_elasticache_modify_cluster(
        self, director: FluxDirector, ledger_spy: list[tuple[str, datetime]]
    ) -> None:
        """Test modify_elasticache_cluster records billing change."""
        cluster_id = director.create_elasticache_cluster(
            cluster_id="billing-cache-cluster",
            engine="redis",
            node_type="cache.t3.micro",
            account_id="123456789012",
            region="us-east-1",
            num_cache_nodes=1,
        )
        # Cluster creation takes 30-90 seconds to become AVAILABLE
        director.env.run(until=100)

        ok = director.modify_elasticache_cluster(
            resource_id=cluster_id,
            num_cache_nodes=2,
            node_type="cache.t3.small",
        )
        assert ok is True

        assert recorded_for(ledger_spy, cluster_id) >= 1

        resource = director.world.get_resource(cluster_id)
        assert isinstance(resource, ElastiCacheResource)
        assert resource.num_cache_nodes == 2
        assert resource.node_type == "cache.t3.small"

    def test_opensearch_update_domain(
        self, director: FluxDirector, ledger_spy: list[tuple[str, datetime]]
    ) -> None:
        """Test update_opensearch_domain records billing change."""
        domain_arn = director.create_opensearch_domain(
            domain_name="billing-domain",
            engine_version="OpenSearch_2.5",
            instance_type="t3.small.search",
            instance_count=1,
            account_id="123456789012",
            region="us-east-1",
            ebs_volume_size=20,
        )
        # Domain creation takes 60-180 seconds to become ACTIVE
        director.env.run(until=200)

        ok = director.update_opensearch_domain(
            resource_id=domain_arn,
            instance_count=3,
            ebs_volume_size=50,
        )
        assert ok is True

        assert recorded_for(ledger_spy, domain_arn) >= 1

        resource = director.world.get_resource(domain_arn)
        assert isinstance(resource, OpenSearchResource)
        assert resource.instance_count == 3
        assert resource.ebs_volume_size == 50

    def test_api_gateway_update(
        self, director: FluxDirector, ledger_spy: list[tuple[str, datetime]]
    ) -> None:
        """Test update_api_gateway records billing change."""
        api_id = director.create_api_gateway(
            api_type="REST",
            account_id="123456789012",
            region="us-east-1",
            monthly_requests=100000,
        )
        director.env.run(until=60)

        ok = director.update_api_gateway(api_id, monthly_requests=500000)
        assert ok is True

        assert recorded_for(ledger_spy, api_id) >= 1

    def test_cloudfront_disable(
        self, director: FluxDirector, ledger_spy: list[tuple[str, datetime]]
    ) -> None:
        """Test disable_cloudfront_distribution records billing change."""
        dist_arn = director.create_cloudfront_distribution(
            account_id="123456789012",
            region="us-east-1",
        )
        # CloudFront deployment takes up to 300 seconds
        director.env.run(until=350)

        resource = director.world.get_resource(dist_arn)
        assert isinstance(resource, CloudFrontDistributionResource)
        assert resource.cloudfront_state == CloudFrontState.DEPLOYED

        ok = director.disable_cloudfront_distribution(dist_arn)
        assert ok is True

        assert recorded_for(ledger_spy, dist_arn) >= 1

    def test_lambda_invoke_function(
        self, director: FluxDirector, ledger_spy: list[tuple[str, datetime]]
    ) -> None:
        """Test invoke_function mutates invocations_per_hour/avg_duration_ms and records change."""
        fn_arn = director.create_function(
            function_name="billing-fn",
            runtime="python3.12",
            memory_mb=512,
            timeout_seconds=30,
            account_id="123456789012",
            region="us-east-1",
        )
        director.env.run(until=60)

        before_calls = recorded_for(ledger_spy, fn_arn)
        ok = director.invoke_function(fn_arn, count=25000, avg_duration_ms=250)
        assert ok is True

        assert recorded_for(ledger_spy, fn_arn) > before_calls

        resource = director.world.get_resource(fn_arn)
        assert isinstance(resource, LambdaResource)
        assert resource.invocations_per_hour == 25000
        assert resource.avg_duration_ms == 250
        active = director.interval_ledger.active_intervals[fn_arn]
        assert active.key == extract_billing_key(resource)
