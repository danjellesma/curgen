"""Tests for billing interval representations, keys, and ledger.

Verifies that:
1. A resource with no changes over 500h produces exactly one interval.
2. The four seed priced-attribute mutations each close an interval and open a new one:
   - DynamoDB: update read/write capacity units
   - S3: update storage_bytes
   - EKS NodeGroup: scale desired_size
   - EBS: modify size_gb / iops / throughput
3. Redundant record_change with identical key does NOT split the interval.
4. State changes (e.g. EC2 RUNNING -> STOPPED) close active interval and open a new one.
5. close_all closes all open intervals with the given end_time.
6. Interval key extraction across all 23 resources matches each service's price-determining attributes.
7. Billability flag correctly reflects resource state and attributes.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from curgen.billing_interval import (
    ActiveInterval,
    BillingInterval,
    BillingIntervalLedger,
    IntervalLedger,
    extract_billing_key,
    is_billable,
)
from curgen.director import FluxDirector
from curgen.models import (
    APIGatewayResource,
    APIGatewayState,
    CloudFrontDistributionResource,
    CloudFrontState,
    CloudWatchLogsResource,
    CloudWatchLogsState,
    DynamoDBBillingMode,
    DynamoDBResource,
    EBSResource,
    EBSState,
    EC2Resource,
    ECSClusterResource,
    ECSClusterState,
    ECSLaunchType,
    ECSServiceResource,
    ECSServiceState,
    ECSTaskResource,
    ECSTaskState,
    EKSClusterResource,
    EKSClusterState,
    EKSNodeGroupResource,
    EKSNodeGroupState,
    ElastiCacheResource,
    ElastiCacheState,
    ELBResource,
    KMSKeyResource,
    KMSKeyState,
    LambdaResource,
    LambdaState,
    NATGatewayResource,
    NATGatewayState,
    OpenSearchResource,
    OpenSearchState,
    RDSResource,
    RDSState,
    RedshiftResource,
    RedshiftState,
    Resource,
    ResourceState,
    S3BucketResource,
    S3BucketState,
    S3StorageClass,
    SecretsManagerResource,
    SecretsManagerState,
    SNSTopicResource,
    SNSTopicState,
    SQSQueueResource,
    SQSQueueState,
)
from curgen.scenario import (
    AccountConfig,
    BaselineConfig,
    BaselineResource,
    DemandConfig,
    ScenarioConfig,
    ScriptedEvent,
    SimulationConfig,
)


class TestBillingIntervalLedgerBasics:
    """Test fundamental ledger behavior: steady-state, redundant changes, and closing."""

    def test_resource_no_changes_500h_produces_single_interval(self) -> None:
        """A resource with no changes over 500h produces exactly one interval when closed at 500h."""
        ledger = IntervalLedger()
        t0 = datetime(2026, 1, 1, 0, 0, 0)
        t500 = t0 + timedelta(hours=500)

        ec2 = EC2Resource(
            id="i-steady123",
            resource_type="ec2",
            account_id="111122223333",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=t0,
            instance_type="m5.xlarge",
            launch_time=t0,
        )

        # Initial registration at t0
        initial_close = ledger.record_change(ec2, t0)
        assert initial_close is None
        assert len(ledger.closed_intervals) == 0
        assert "i-steady123" in ledger.active_intervals

        # Midpoint checks with unchanged attributes should be no-ops
        assert ledger.record_change(ec2, t0 + timedelta(hours=100)) is None
        assert ledger.record_change(ec2, t0 + timedelta(hours=250)) is None
        assert ledger.record_change(ec2, t0 + timedelta(hours=499)) is None
        assert len(ledger.closed_intervals) == 0

        # Close interval at 500h
        closed = ledger.close_interval(ec2.id, t500)
        assert closed is not None
        assert closed.resource_id == "i-steady123"
        assert closed.resource_type == "ec2"
        assert closed.account_id == "111122223333"
        assert closed.region == "us-east-1"
        assert closed.start_time == t0
        assert closed.end_time == t500
        assert closed.duration_hours == 500.0
        assert closed.is_billable is True
        assert closed.key == (
            ResourceState.RUNNING,
            "111122223333",
            "us-east-1",
            "m5.xlarge",
            "Linux",
            "Shared",
        )

        # Verify ledger state
        intervals = ledger.get_intervals("i-steady123")
        assert len(intervals) == 1
        assert intervals[0] == closed
        assert len(ledger.active_intervals) == 0

    def test_redundant_record_change_does_not_split_interval(self) -> None:
        """Calling record_change with identical key does not split the active interval."""
        ledger = IntervalLedger()
        t0 = datetime(2026, 1, 1, 0, 0, 0)
        ec2 = EC2Resource(
            id="i-ec2-redundant",
            resource_type="ec2",
            account_id="111122223333",
            region="us-west-2",
            state=ResourceState.RUNNING,
            created_at=t0,
            instance_type="c5.large",
            launch_time=t0,
        )

        ledger.record_change(ec2, t0)

        # 10 identical invocations at successive hours
        for h in range(1, 11):
            res = ledger.record_change(ec2, t0 + timedelta(hours=h))
            assert res is None
            assert len(ledger.closed_intervals) == 0

        # Close at hour 10
        t10 = t0 + timedelta(hours=10)
        closed = ledger.close_interval(ec2.id, t10)
        assert closed is not None
        assert closed.duration_hours == 10.0
        assert closed.start_time == t0
        assert closed.end_time == t10
        assert len(ledger.closed_intervals) == 1

    def test_state_changes_close_and_open_interval(self) -> None:
        """State changes (RUNNING -> STOPPED -> RUNNING) close active intervals and toggle billability."""
        ledger = IntervalLedger()
        t0 = datetime(2026, 1, 1, 0, 0, 0)
        t1 = t0 + timedelta(hours=5)
        t2 = t0 + timedelta(hours=8)
        t3 = t0 + timedelta(hours=12)

        ec2 = EC2Resource(
            id="i-state-cycle",
            resource_type="ec2",
            account_id="111122223333",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=t0,
            instance_type="t3.micro",
            launch_time=t0,
        )

        ledger.record_change(ec2, t0)

        # Transition: STOPPED at t1
        ec2.state = ResourceState.STOPPED
        closed1 = ledger.record_change(ec2, t1)
        assert closed1 is not None
        assert closed1.start_time == t0
        assert closed1.end_time == t1
        assert closed1.duration_hours == 5.0
        assert closed1.is_billable is True
        assert closed1.key[0] == ResourceState.RUNNING

        # Active interval is now STOPPED
        active = ledger.active_intervals["i-state-cycle"]
        assert active.start_time == t1
        assert active.key[0] == ResourceState.STOPPED
        assert active.is_billable is False

        # Transition: RUNNING again at t2
        ec2.state = ResourceState.RUNNING
        closed2 = ledger.record_change(ec2, t2)
        assert closed2 is not None
        assert closed2.start_time == t1
        assert closed2.end_time == t2
        assert closed2.duration_hours == 3.0
        assert closed2.is_billable is False
        assert closed2.key[0] == ResourceState.STOPPED

        # Final close at t3
        closed3 = ledger.close_interval("i-state-cycle", t3)
        assert closed3 is not None
        assert closed3.start_time == t2
        assert closed3.end_time == t3
        assert closed3.duration_hours == 4.0
        assert closed3.is_billable is True

        all_intervals = ledger.get_intervals("i-state-cycle")
        assert len(all_intervals) == 3
        assert [i.is_billable for i in all_intervals] == [True, False, True]
        assert sum(i.duration_hours for i in all_intervals) == 12.0

    def test_close_all_closes_all_open_intervals(self) -> None:
        """close_all closes all open intervals with the given end_time deterministically."""
        ledger = IntervalLedger()
        t0 = datetime(2026, 1, 1, 0, 0, 0)
        end_time = t0 + timedelta(hours=24)

        r1 = EC2Resource(
            id="i-res1",
            resource_type="ec2",
            account_id="111122223333",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=t0,
            instance_type="t3.nano",
            launch_time=t0,
        )
        r2 = EBSResource(
            id="vol-res2",
            resource_type="ebs",
            account_id="111122223333",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=t0 + timedelta(hours=2),
            volume_type="gp3",
            size_gb=50,
            ebs_state=EBSState.AVAILABLE,
        )

        ledger.record_change(r1, t0)
        ledger.record_change(r2, t0 + timedelta(hours=2))

        assert len(ledger.active_intervals) == 2
        closed_list = ledger.close_all(end_time)

        assert len(closed_list) == 2
        assert len(ledger.active_intervals) == 0
        assert len(ledger.closed_intervals) == 2

        # Verify end_times
        for inv in closed_list:
            assert inv.end_time == end_time

        # Calling close_all again should return empty list
        assert ledger.close_all(end_time + timedelta(hours=1)) == []

    def test_close_interval_nonexistent_returns_none(self) -> None:
        """Closing a resource that has no active interval returns None."""
        ledger = IntervalLedger()
        assert ledger.close_interval("nonexistent-id", datetime(2026, 1, 1)) is None

    def test_get_intervals_filter(self) -> None:
        """get_intervals returns all intervals when unfiltered, or filters by resource_id."""
        ledger = IntervalLedger()
        t0 = datetime(2026, 1, 1, 0, 0, 0)
        t1 = t0 + timedelta(hours=1)

        r1 = EC2Resource(
            id="i-1",
            resource_type="ec2",
            account_id="111122223333",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=t0,
            instance_type="t3.nano",
            launch_time=t0,
        )
        r2 = EC2Resource(
            id="i-2",
            resource_type="ec2",
            account_id="111122223333",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=t0,
            instance_type="t3.micro",
            launch_time=t0,
        )

        ledger.record_change(r1, t0)
        ledger.record_change(r2, t0)
        ledger.close_all(t1)

        assert len(ledger.get_intervals()) == 2
        assert len(ledger.get_intervals("i-1")) == 1
        assert ledger.get_intervals("i-1")[0].resource_id == "i-1"
        assert len(ledger.get_intervals("i-2")) == 1
        assert ledger.get_intervals("i-2")[0].resource_id == "i-2"
        assert len(ledger.get_intervals("i-unknown")) == 0

    def test_ledger_alias_compatibility(self) -> None:
        """BillingIntervalLedger is an alias for IntervalLedger."""
        assert BillingIntervalLedger is IntervalLedger
        ledger = BillingIntervalLedger()
        assert isinstance(ledger, IntervalLedger)

    def test_active_interval_properties(self) -> None:
        """ActiveInterval properties return expected defaults."""
        t0 = datetime(2026, 1, 1, 0, 0, 0)
        active = ActiveInterval(
            resource_id="res-1",
            resource_type="ec2",
            account_id="123456789012",
            region="us-east-1",
            start_time=t0,
            key=(ResourceState.RUNNING, "123456789012", "us-east-1", "t3.micro"),
            is_billable=True,
        )
        assert active.end_time is None
        assert active.duration_hours == 0.0

        closed = active.close(t0 + timedelta(hours=2))
        assert isinstance(closed, BillingInterval)
        assert closed.end_time == t0 + timedelta(hours=2)
        assert closed.duration_hours == 2.0


class TestPricedAttributeSeedMutations:
    """Test the four seed priced-attribute mutations."""

    def test_seed_1_dynamodb_capacity_mutation(self) -> None:
        """Seed 1: DynamoDB read/write capacity units modification splits interval."""
        ledger = IntervalLedger()
        t0 = datetime(2026, 1, 1, 0, 0, 0)
        t1 = t0 + timedelta(hours=2)

        ddb = DynamoDBResource(
            id="table-1",
            resource_type="dynamodb",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=t0,
            table_name="orders",
            table_arn="arn:aws:dynamodb:us-east-1:123456789012:table/orders",
            billing_mode=DynamoDBBillingMode.PROVISIONED,
            read_capacity_units=5,
            write_capacity_units=5,
            storage_gb=1.0,
        )

        ledger.record_change(ddb, t0)

        # Mutate RCU / WCU
        ddb.read_capacity_units = 25
        ddb.write_capacity_units = 50
        closed = ledger.record_change(ddb, t1)

        assert closed is not None
        assert closed.start_time == t0
        assert closed.end_time == t1
        assert closed.duration_hours == 2.0
        assert closed.is_billable is True
        # Original key had (5, 5)
        assert closed.key == (
            ResourceState.ACTIVE,
            "123456789012",
            "us-east-1",
            "PROVISIONED",
            5,
            5,
            1.0,
        )

        # Active interval has new key with (25, 50)
        active = ledger.active_intervals["table-1"]
        assert active.start_time == t1
        assert active.key == (
            ResourceState.ACTIVE,
            "123456789012",
            "us-east-1",
            "PROVISIONED",
            25,
            50,
            1.0,
        )

    def test_seed_2_s3_storage_bytes_mutation(self) -> None:
        """Seed 2: S3 bucket storage_bytes modification splits interval."""
        ledger = IntervalLedger()
        t0 = datetime(2026, 1, 1, 0, 0, 0)
        t1 = t0 + timedelta(hours=6)

        s3 = S3BucketResource(
            id="bucket-1",
            resource_type="s3",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=t0,
            bucket_name="my-app-data",
            bucket_arn="arn:aws:s3:::my-app-data",
            storage_class=S3StorageClass.STANDARD,
            storage_bytes=1000,
            s3_state=S3BucketState.ACTIVE,
        )

        ledger.record_change(s3, t0)

        # Mutate storage_bytes
        s3.storage_bytes = 10_000_000
        closed = ledger.record_change(s3, t1)

        assert closed is not None
        assert closed.start_time == t0
        assert closed.end_time == t1
        assert closed.duration_hours == 6.0
        assert closed.is_billable is True
        assert closed.key == (
            ResourceState.ACTIVE,
            "123456789012",
            "us-east-1",
            "STANDARD",
            1000,
        )

        # Active interval reflects new storage_bytes
        active = ledger.active_intervals["bucket-1"]
        assert active.start_time == t1
        assert active.key == (
            ResourceState.ACTIVE,
            "123456789012",
            "us-east-1",
            "STANDARD",
            10_000_000,
        )

    def test_seed_3_eks_nodegroup_scale_mutation(self) -> None:
        """Seed 3: EKS NodeGroup desired_size scaling splits interval."""
        ledger = IntervalLedger()
        t0 = datetime(2026, 1, 1, 0, 0, 0)
        t1 = t0 + timedelta(hours=4)

        ng = EKSNodeGroupResource(
            id="ng-prod",
            resource_type="eks_nodegroup",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=t0,
            nodegroup_name="prod-workers",
            nodegroup_arn="arn:aws:eks:us-east-1:123456789012:nodegroup/cluster/prod-workers",
            cluster_name="prod-cluster",
            instance_types=["m5.large"],
            desired_size=3,
            node_role_arn="arn:aws:iam::123456789012:role/eks-node-role",
            nodegroup_state=EKSNodeGroupState.ACTIVE,
        )

        ledger.record_change(ng, t0)

        # Scale desired_size from 3 to 6
        ng.desired_size = 6
        closed = ledger.record_change(ng, t1)

        assert closed is not None
        assert closed.start_time == t0
        assert closed.end_time == t1
        assert closed.duration_hours == 4.0
        assert closed.is_billable is True
        assert closed.key == (
            ResourceState.ACTIVE,
            EKSNodeGroupState.ACTIVE,
            "123456789012",
            "us-east-1",
            ("m5.large",),
            3,
        )

        active = ledger.active_intervals["ng-prod"]
        assert active.start_time == t1
        assert active.key == (
            ResourceState.ACTIVE,
            EKSNodeGroupState.ACTIVE,
            "123456789012",
            "us-east-1",
            ("m5.large",),
            6,
        )

    def test_seed_4_ebs_volume_modification(self) -> None:
        """Seed 4: EBS volume modify size_gb, iops, and throughput splits interval."""
        ledger = IntervalLedger()
        t0 = datetime(2026, 1, 1, 0, 0, 0)
        t1 = t0 + timedelta(hours=8)

        ebs = EBSResource(
            id="vol-data",
            resource_type="ebs",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=t0,
            volume_type="gp3",
            size_gb=100,
            iops=3000,
            throughput=125,
            ebs_state=EBSState.IN_USE,
        )

        ledger.record_change(ebs, t0)

        # Modify size_gb, iops, and throughput
        ebs.size_gb = 500
        ebs.iops = 6000
        ebs.throughput = 250
        closed = ledger.record_change(ebs, t1)

        assert closed is not None
        assert closed.start_time == t0
        assert closed.end_time == t1
        assert closed.duration_hours == 8.0
        assert closed.is_billable is True
        assert closed.key == (
            ResourceState.RUNNING,
            "123456789012",
            "us-east-1",
            "gp3",
            100,
            3000,
            125,
        )

        active = ledger.active_intervals["vol-data"]
        assert active.start_time == t1
        assert active.key == (
            ResourceState.RUNNING,
            "123456789012",
            "us-east-1",
            "gp3",
            500,
            6000,
            250,
        )


class TestBillingKeyExtractionAcrossAllResources:
    """Verify extract_billing_key captures exact key tuples specified in Section 4."""

    def test_ec2_key(self) -> None:
        ec2 = EC2Resource(
            id="i-1",
            resource_type="ec2",
            account_id="111",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=datetime(2026, 1, 1),
            instance_type="c5.large",
            launch_time=datetime(2026, 1, 1),
        )
        assert extract_billing_key(ec2) == (
            ResourceState.RUNNING,
            "111",
            "us-east-1",
            "c5.large",
            "Linux",
            "Shared",
        )

    def test_ec2_key_carries_custom_platform(self) -> None:
        ec2 = EC2Resource(
            id="i-1",
            resource_type="ec2",
            account_id="111",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=datetime(2026, 1, 1),
            instance_type="c5.large",
            operating_system="Windows",
            tenancy="Dedicated",
            launch_time=datetime(2026, 1, 1),
        )
        assert extract_billing_key(ec2) == (
            ResourceState.RUNNING,
            "111",
            "us-east-1",
            "c5.large",
            "Windows",
            "Dedicated",
        )

    def test_ebs_key(self) -> None:
        ebs = EBSResource(
            id="vol-1",
            resource_type="ebs",
            account_id="111",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=datetime(2026, 1, 1),
            volume_type="io2",
            size_gb=200,
            iops=5000,
            throughput=500,
            ebs_state=EBSState.IN_USE,
        )
        assert extract_billing_key(ebs) == (
            ResourceState.RUNNING,
            "111",
            "us-east-1",
            "io2",
            200,
            5000,
            500,
        )

    def test_s3_key(self) -> None:
        s3 = S3BucketResource(
            id="b-1",
            resource_type="s3",
            account_id="111",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2026, 1, 1),
            bucket_name="b-1",
            bucket_arn="arn:b-1",
            storage_class=S3StorageClass.GLACIER,
            storage_bytes=5000,
        )
        assert extract_billing_key(s3) == (
            ResourceState.ACTIVE,
            "111",
            "us-east-1",
            "GLACIER",
            5000,
        )

    def test_dynamodb_key(self) -> None:
        ddb = DynamoDBResource(
            id="t-1",
            resource_type="dynamodb",
            account_id="111",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2026, 1, 1),
            table_name="t-1",
            table_arn="arn:t-1",
            billing_mode=DynamoDBBillingMode.PAY_PER_REQUEST,
            read_capacity_units=10,
            write_capacity_units=20,
            storage_gb=15.5,
        )
        assert extract_billing_key(ddb) == (
            ResourceState.ACTIVE,
            "111",
            "us-east-1",
            "PAY_PER_REQUEST",
            10,
            20,
            15.5,
        )

    def test_rds_key(self) -> None:
        rds = RDSResource(
            id="db-1",
            resource_type="rds",
            account_id="111",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2026, 1, 1),
            db_instance_identifier="prod-db",
            db_instance_arn="arn:db-1",
            db_instance_class="db.r5.large",
            engine="postgres",
            allocated_storage=100,
            storage_type="gp3",
            iops=3000,
            multi_az=True,
            rds_state=RDSState.AVAILABLE,
        )
        assert extract_billing_key(rds) == (
            ResourceState.ACTIVE,
            RDSState.AVAILABLE,
            "111",
            "us-east-1",
            "postgres",
            "db.r5.large",
            100,
            "gp3",
            3000,
            True,
            "8.0",
            False,
            "yr1_yr2",
        )

    def test_eks_nodegroup_key(self) -> None:
        ng = EKSNodeGroupResource(
            id="ng-1",
            resource_type="eks_nodegroup",
            account_id="111",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2026, 1, 1),
            nodegroup_name="workers",
            nodegroup_arn="arn:ng-1",
            cluster_name="cluster-1",
            instance_types=["t3.medium", "t3.large"],
            desired_size=4,
            node_role_arn="arn:role",
            nodegroup_state=EKSNodeGroupState.ACTIVE,
        )
        assert extract_billing_key(ng) == (
            ResourceState.ACTIVE,
            EKSNodeGroupState.ACTIVE,
            "111",
            "us-east-1",
            ("t3.medium", "t3.large"),
            4,
        )

    def test_eks_cluster_key(self) -> None:
        eks = EKSClusterResource(
            id="eks-1",
            resource_type="eks_cluster",
            account_id="111",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2026, 1, 1),
            cluster_name="main-cluster",
            cluster_arn="arn:eks-1",
            endpoint="https://eks.example.com",
            role_arn="arn:role",
            eks_state=EKSClusterState.ACTIVE,
        )
        assert extract_billing_key(eks) == (
            ResourceState.ACTIVE,
            EKSClusterState.ACTIVE,
            "111",
            "us-east-1",
            False,
        )

    def test_ecs_service_key(self) -> None:
        svc = ECSServiceResource(
            id="svc-1",
            resource_type="ecs_service",
            account_id="111",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2026, 1, 1),
            service_name="api",
            service_arn="arn:svc-1",
            cluster_arn="arn:cluster-1",
            task_definition="api:1",
            launch_type=ECSLaunchType.FARGATE,
            running_count=3,
            ecs_service_state=ECSServiceState.ACTIVE,
            tags={"_cpu": "512", "_memory": "1024"},
        )
        assert extract_billing_key(svc) == (
            ResourceState.ACTIVE,
            ECSServiceState.ACTIVE,
            "111",
            "us-east-1",
            "FARGATE",
            3,
            "512",
            "1024",
        )

    def test_ecs_task_key(self) -> None:
        task = ECSTaskResource(
            id="task-1",
            resource_type="ecs_task",
            account_id="111",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=datetime(2026, 1, 1),
            task_arn="arn:task-1",
            task_definition_arn="arn:taskdef-1",
            cluster_arn="arn:cluster-1",
            launch_type=ECSLaunchType.FARGATE,
            cpu="1024",
            memory="2048",
            ecs_task_state=ECSTaskState.RUNNING,
        )
        assert extract_billing_key(task) == (
            ResourceState.RUNNING,
            ECSTaskState.RUNNING,
            "111",
            "us-east-1",
            "FARGATE",
            "1024",
            "2048",
        )

    def test_ecs_cluster_key(self) -> None:
        cluster = ECSClusterResource(
            id="ecs-c1",
            resource_type="ecs_cluster",
            account_id="111",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2026, 1, 1),
            cluster_name="microservices",
            cluster_arn="arn:ecs-c1",
            ecs_state=ECSClusterState.ACTIVE,
        )
        assert extract_billing_key(cluster) == (
            ResourceState.ACTIVE,
            ECSClusterState.ACTIVE,
            "111",
            "us-east-1",
        )

    def test_elasticache_key(self) -> None:
        ec = ElastiCacheResource(
            id="cache-1",
            resource_type="elasticache",
            account_id="111",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2026, 1, 1),
            cluster_id="redis-cluster",
            cluster_arn="arn:cache-1",
            engine="redis",
            node_type="cache.r6g.large",
            num_cache_nodes=3,
            elasticache_state=ElastiCacheState.AVAILABLE,
        )
        assert extract_billing_key(ec) == (
            ResourceState.ACTIVE,
            ElastiCacheState.AVAILABLE,
            "111",
            "us-east-1",
            "redis",
            "cache.r6g.large",
            3,
        )

    def test_opensearch_key(self) -> None:
        os_res = OpenSearchResource(
            id="os-1",
            resource_type="opensearch",
            account_id="111",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2026, 1, 1),
            domain_name="search-domain",
            domain_arn="arn:os-1",
            instance_type="r6g.large.search",
            instance_count=4,
            ebs_volume_size=200,
            ebs_volume_type="gp3",
            dedicated_master_enabled=True,
            dedicated_master_type="m6g.large.search",
            dedicated_master_count=3,
            opensearch_state=OpenSearchState.ACTIVE,
        )
        assert extract_billing_key(os_res) == (
            ResourceState.ACTIVE,
            OpenSearchState.ACTIVE,
            "111",
            "us-east-1",
            "r6g.large.search",
            4,
            200,
            "gp3",
            True,
            "m6g.large.search",
            3,
        )

    def test_redshift_key(self) -> None:
        rs = RedshiftResource(
            id="rs-1",
            resource_type="redshift",
            account_id="111",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2026, 1, 1),
            cluster_identifier="warehouse",
            cluster_arn="arn:rs-1",
            node_type="ra3.xlplus",
            number_of_nodes=2,
            redshift_state=RedshiftState.AVAILABLE,
        )
        assert extract_billing_key(rs) == (
            ResourceState.ACTIVE,
            RedshiftState.AVAILABLE,
            "111",
            "us-east-1",
            "ra3.xlplus",
            2,
        )

    def test_lambda_key(self) -> None:
        lam = LambdaResource(
            id="fn-1",
            resource_type="lambda",
            account_id="111",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2026, 1, 1),
            function_name="processor",
            function_arn="arn:fn-1",
            runtime="python3.12",
            memory_mb=1024,
            invocations_per_hour=5000,
            avg_duration_ms=250,
            lambda_state=LambdaState.ACTIVE,
        )
        assert extract_billing_key(lam) == (
            ResourceState.ACTIVE,
            LambdaState.ACTIVE,
            "111",
            "us-east-1",
            1024,
            5000,
            250,
        )

    def test_elb_key(self) -> None:
        elb = ELBResource(
            id="alb-1",
            resource_type="elb",
            account_id="111",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2026, 1, 1),
            load_balancer_arn="arn:alb-1",
            load_balancer_name="main-alb",
            lb_type="application",
            scheme="internet-facing",
            dns_name="alb.example.com",
        )
        assert extract_billing_key(elb) == (
            ResourceState.ACTIVE,
            "111",
            "us-east-1",
            "application",
            0.0,
        )

    def test_sqs_key(self) -> None:
        sqs = SQSQueueResource(
            id="sqs-1",
            resource_type="sqs",
            account_id="111",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2026, 1, 1),
            queue_name="orders.fifo",
            queue_arn="arn:sqs-1",
            queue_url="https://sqs.us-east-1.amazonaws.com/111/orders.fifo",
            fifo_queue=True,
            monthly_requests=500000,
            sqs_state=SQSQueueState.ACTIVE,
        )
        assert extract_billing_key(sqs) == (
            ResourceState.ACTIVE,
            SQSQueueState.ACTIVE,
            "111",
            "us-east-1",
            True,
            500000,
        )

    def test_sns_key(self) -> None:
        sns = SNSTopicResource(
            id="sns-1",
            resource_type="sns",
            account_id="111",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2026, 1, 1),
            topic_name="alerts.fifo",
            topic_arn="arn:sns-1",
            fifo_topic=True,
            monthly_notifications=200000,
            sns_state=SNSTopicState.ACTIVE,
        )
        assert extract_billing_key(sns) == (
            ResourceState.ACTIVE,
            SNSTopicState.ACTIVE,
            "111",
            "us-east-1",
            True,
            200000,
        )

    def test_nat_gateway_key(self) -> None:
        nat = NATGatewayResource(
            id="nat-1",
            resource_type="natgateway",
            account_id="111",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2026, 1, 1),
            nat_gateway_id="nat-01234",
            nat_gateway_arn="arn:nat-1",
            vpc_id="vpc-1",
            subnet_id="subnet-1",
            data_processed_gb=150.0,
            nat_state=NATGatewayState.AVAILABLE,
        )
        assert extract_billing_key(nat) == (
            ResourceState.ACTIVE,
            NATGatewayState.AVAILABLE,
            "111",
            "us-east-1",
            150.0,
        )

    def test_cloudwatch_logs_key(self) -> None:
        cw = CloudWatchLogsResource(
            id="cw-1",
            resource_type="cloudwatchlogs",
            account_id="111",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2026, 1, 1),
            log_group_name="/aws/lambda/test",
            log_group_arn="arn:cw-1",
            stored_bytes=10000000,
            ingested_bytes_per_month=50000000,
            logs_state=CloudWatchLogsState.ACTIVE,
        )
        assert extract_billing_key(cw) == (
            ResourceState.ACTIVE,
            CloudWatchLogsState.ACTIVE,
            "111",
            "us-east-1",
            10000000,
            50000000,
        )

    def test_cloudfront_key(self) -> None:
        cf = CloudFrontDistributionResource(
            id="cf-1",
            resource_type="cloudfront",
            account_id="111",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2026, 1, 1),
            distribution_id="EDFDV0EXAMPLE",
            distribution_arn="arn:cf-1",
            domain_name="d123.cloudfront.net",
            origin_domain="example.com",
            enabled=True,
            monthly_requests=2500000,
            data_transfer_gb=500.0,
            cloudfront_state=CloudFrontState.DEPLOYED,
        )
        assert extract_billing_key(cf) == (
            ResourceState.ACTIVE,
            CloudFrontState.DEPLOYED,
            True,
            "111",
            "us-east-1",
            2500000,
            500.0,
        )

    def test_kms_key(self) -> None:
        kms = KMSKeyResource(
            id="kms-1",
            resource_type="kms",
            account_id="111",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2026, 1, 1),
            key_id="12345678-1234-1234-1234-123456789012",
            key_arn="arn:kms-1",
            key_spec="RSA_2048",
            monthly_requests=50000,
            kms_state=KMSKeyState.ENABLED,
        )
        assert extract_billing_key(kms) == (
            ResourceState.ACTIVE,
            KMSKeyState.ENABLED,
            "111",
            "us-east-1",
            "RSA_2048",
            50000,
        )

    def test_secrets_manager_key(self) -> None:
        sm = SecretsManagerResource(
            id="sm-1",
            resource_type="secretsmanager",
            account_id="111",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2026, 1, 1),
            secret_id="sec-1",
            secret_arn="arn:sm-1",
            secret_name="db-creds",
            monthly_api_calls=30000,
            secrets_state=SecretsManagerState.ACTIVE,
        )
        assert extract_billing_key(sm) == (
            ResourceState.ACTIVE,
            SecretsManagerState.ACTIVE,
            "111",
            "us-east-1",
            30000,
        )

    def test_api_gateway_key(self) -> None:
        api = APIGatewayResource(
            id="api-1",
            resource_type="apigateway",
            account_id="111",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2026, 1, 1),
            api_id="api123",
            api_arn="arn:api-1",
            api_name="PublicAPI",
            api_type="REST",
            monthly_requests=10000000,
            api_state=APIGatewayState.ACTIVE,
        )
        assert extract_billing_key(api) == (
            ResourceState.ACTIVE,
            APIGatewayState.ACTIVE,
            "111",
            "us-east-1",
            "REST",
            10000000,
        )

    def test_generic_fallback_key(self) -> None:
        generic = Resource(
            id="generic-1",
            resource_type="custom_service",
            account_id="999",
            region="eu-west-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2026, 1, 1),
        )
        assert extract_billing_key(generic) == (
            ResourceState.ACTIVE,
            "999",
            "eu-west-1",
        )


class TestBillabilityConditions:
    """Verify is_billable accurately distinguishes billable from non-billable states."""

    def test_ec2_billability(self) -> None:
        ec2 = EC2Resource(
            id="i-b",
            resource_type="ec2",
            account_id="111",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=datetime(2026, 1, 1),
            instance_type="t3.micro",
            launch_time=datetime(2026, 1, 1),
        )
        assert is_billable(ec2) is True

        ec2.state = ResourceState.STOPPED
        assert is_billable(ec2) is False

        ec2.state = ResourceState.TERMINATED
        assert is_billable(ec2) is False

    def test_ebs_billability(self) -> None:
        ebs = EBSResource(
            id="vol-b",
            resource_type="ebs",
            account_id="111",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=datetime(2026, 1, 1),
            volume_type="gp3",
            size_gb=20,
            ebs_state=EBSState.AVAILABLE,
        )
        assert is_billable(ebs) is True

        ebs.ebs_state = EBSState.IN_USE
        assert is_billable(ebs) is True

        ebs.ebs_state = EBSState.DELETING
        assert is_billable(ebs) is False

        ebs.ebs_state = EBSState.AVAILABLE
        ebs.state = ResourceState.STOPPED
        assert is_billable(ebs) is False

    def test_cloudfront_billability(self) -> None:
        cf = CloudFrontDistributionResource(
            id="cf-b",
            resource_type="cloudfront",
            account_id="111",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2026, 1, 1),
            distribution_id="EDFDV0EXAMPLE",
            distribution_arn="arn:cf-b",
            domain_name="d.cloudfront.net",
            origin_domain="example.com",
            enabled=True,
            cloudfront_state=CloudFrontState.DEPLOYED,
        )
        # DEPLOYED and enabled = True -> Billable
        assert is_billable(cf) is True

        # DEPLOYED and enabled = False -> Not billable
        cf.enabled = False
        assert is_billable(cf) is False

        # DISABLING and enabled = True -> Not billable
        cf.enabled = True
        cf.cloudfront_state = CloudFrontState.DISABLING
        assert is_billable(cf) is False

    def test_rds_billability(self) -> None:
        rds = RDSResource(
            id="rds-b",
            resource_type="rds",
            account_id="111",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2026, 1, 1),
            db_instance_identifier="db",
            db_instance_arn="arn:rds-b",
            db_instance_class="db.t3.micro",
            engine="mysql",
            rds_state=RDSState.AVAILABLE,
        )
        assert is_billable(rds) is True

        rds.rds_state = RDSState.STOPPED
        assert is_billable(rds) is False

        rds.rds_state = RDSState.CREATING
        assert is_billable(rds) is False

    def test_ecs_service_billability(self) -> None:
        svc = ECSServiceResource(
            id="svc-b",
            resource_type="ecs_service",
            account_id="111",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2026, 1, 1),
            service_name="api",
            service_arn="arn:svc-b",
            cluster_arn="arn:cluster",
            task_definition="api:1",
            running_count=2,
            ecs_service_state=ECSServiceState.ACTIVE,
        )
        # ACTIVE with running_count > 0 -> Billable
        assert is_billable(svc) is True

        # ACTIVE with running_count == 0 -> Not billable
        svc.running_count = 0
        assert is_billable(svc) is False

        # DRAINING with running_count > 0 -> Not billable
        svc.running_count = 2
        svc.ecs_service_state = ECSServiceState.DRAINING
        assert is_billable(svc) is False

    def test_ecs_cluster_billability(self) -> None:
        """ECS Cluster is free control plane ($0) and never billable."""
        cluster = ECSClusterResource(
            id="ecs-c-b",
            resource_type="ecs_cluster",
            account_id="111",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2026, 1, 1),
            cluster_name="main",
            cluster_arn="arn:ecs-c-b",
            ecs_state=ECSClusterState.ACTIVE,
        )
        assert is_billable(cluster) is False

    def test_redshift_billability(self) -> None:
        rs = RedshiftResource(
            id="rs-b",
            resource_type="redshift",
            account_id="111",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2026, 1, 1),
            cluster_identifier="dw",
            cluster_arn="arn:rs-b",
            node_type="dc2.large",
            redshift_state=RedshiftState.AVAILABLE,
        )
        assert is_billable(rs) is True

        rs.redshift_state = RedshiftState.PAUSED
        assert is_billable(rs) is False

    def test_lambda_billability(self) -> None:
        lam = LambdaResource(
            id="fn-b",
            resource_type="lambda",
            account_id="111",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2026, 1, 1),
            function_name="fn",
            function_arn="arn:fn-b",
            runtime="python3.12",
            memory_mb=256,
            lambda_state=LambdaState.ACTIVE,
        )
        assert is_billable(lam) is True

        lam.lambda_state = LambdaState.PENDING
        assert is_billable(lam) is False

    def test_kms_billability(self) -> None:
        kms = KMSKeyResource(
            id="kms-b",
            resource_type="kms",
            account_id="111",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2026, 1, 1),
            key_id="k-1",
            key_arn="arn:kms-b",
            kms_state=KMSKeyState.ENABLED,
        )
        assert is_billable(kms) is True

        kms.kms_state = KMSKeyState.DISABLED
        assert is_billable(kms) is False

    def test_is_billable_from_key_only(self) -> None:
        """is_billable accurately evaluates billability when given only key tuples."""
        # EC2 RUNNING
        assert is_billable(key=(ResourceState.RUNNING, "111", "us-east-1", "t3.micro")) is True
        # EC2 STOPPED
        assert is_billable(key=(ResourceState.STOPPED, "111", "us-east-1", "t3.micro")) is False

        # CloudFront enabled vs disabled
        cf_enabled_key = (
            ResourceState.ACTIVE,
            CloudFrontState.DEPLOYED,
            True,
            "111",
            "us-east-1",
            1000,
            100.0,
        )
        cf_disabled_key = (
            ResourceState.ACTIVE,
            CloudFrontState.DEPLOYED,
            False,
            "111",
            "us-east-1",
            1000,
            100.0,
        )
        assert is_billable(key=cf_enabled_key) is True
        assert is_billable(key=cf_disabled_key) is False

        # ECS Service running_count > 0 vs == 0
        ecs_svc_billable = (
            ResourceState.ACTIVE,
            ECSServiceState.ACTIVE,
            "111",
            "us-east-1",
            "FARGATE",
            2,
            "256",
            "512",
        )
        ecs_svc_idle = (
            ResourceState.ACTIVE,
            ECSServiceState.ACTIVE,
            "111",
            "us-east-1",
            "FARGATE",
            0,
            "256",
            "512",
        )
        assert is_billable(key=ecs_svc_billable) is True
        assert is_billable(key=ecs_svc_idle) is False

        # ECS Cluster ($0)
        ecs_cluster_key = (
            ResourceState.ACTIVE,
            ECSClusterState.ACTIVE,
            "111",
            "us-east-1",
        )
        assert is_billable(key=ecs_cluster_key) is False

        # RDS AVAILABLE vs STOPPED
        rds_avail = (
            ResourceState.ACTIVE,
            RDSState.AVAILABLE,
            "111",
            "us-east-1",
            "mysql",
            "db.t3.micro",
            20,
            "gp2",
            None,
            False,
        )
        rds_stopped = (
            ResourceState.ACTIVE,
            RDSState.STOPPED,
            "111",
            "us-east-1",
            "mysql",
            "db.t3.micro",
            20,
            "gp2",
            None,
            False,
        )
        assert is_billable(key=rds_avail) is True
        assert is_billable(key=rds_stopped) is False

        # Empty or None key
        assert is_billable(key=()) is False
        assert is_billable(None, None) is False


class TestDirectorIntervalIntegration:
    """Integration tests for FluxDirector driving IntervalLedger."""

    def test_full_simulation_populates_closed_intervals(self, tmp_path: Path) -> None:
        """Test that running a full simulation populates director.interval_ledger.closed_intervals."""
        scenario = ScenarioConfig(
            scenario_name="Full Sim Interval Test",
            version="1.0",
            company="TestCorp",
            simulation=SimulationConfig(
                start_date=datetime(2026, 1, 1, 0, 0, 0),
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
            baseline=BaselineConfig(
                resources=[
                    BaselineResource(service="ec2", count=2, instance_type="m5.large"),
                    BaselineResource(service="s3", count=1, bucket_name="my-bucket"),
                ]
            ),
            scripted_events=[],
        )
        director = FluxDirector(scenario=scenario, output_dir=tmp_path)
        director.run()

        # Closed intervals populated
        assert len(director.interval_ledger.closed_intervals) > 0
        # Active intervals drained
        assert len(director.interval_ledger.active_intervals) == 0
        # billing_intervals property matches closed_intervals
        assert director.billing_intervals == director.interval_ledger.closed_intervals
        assert len(director.billing_intervals) == len(director.world.resources)

    def test_no_gaps_and_no_overlaps_for_every_resource(self, tmp_path: Path) -> None:
        """Test 'No gaps and no overlaps': for every resource, intervals form a contiguous partition."""
        start_date = datetime(2026, 1, 1, 0, 0, 0)
        duration_hours = 48
        sim_end_time = start_date + timedelta(hours=duration_hours)

        scenario = ScenarioConfig(
            scenario_name="No Gaps No Overlaps Test",
            version="1.0",
            company="TestCorp",
            simulation=SimulationConfig(
                start_date=start_date,
                duration_hours=duration_hours,
                accounts=[
                    AccountConfig(
                        id="123456789012",
                        name="test-account",
                        regions=["us-east-1"],
                    )
                ],
            ),
            seed=42,
            baseline=BaselineConfig(
                resources=[
                    BaselineResource(service="ec2", count=2, instance_type="t3.medium"),
                    BaselineResource(service="dynamodb", count=1, table_name="users"),
                ]
            ),
            scripted_events=[
                ScriptedEvent(
                    hour=4,
                    action="launch_instances",
                    instance_type="c5.large",
                    count=1,
                ),
                ScriptedEvent(
                    hour=10,
                    action="stop_instances",
                    selector="instance_type=t3.medium",
                    count=1,
                ),
                ScriptedEvent(
                    hour=20,
                    action="update_table_capacity",
                    selector="resource_type=dynamodb",
                    rcu=50,
                    wcu=50,
                ),
                ScriptedEvent(
                    hour=30,
                    action="terminate_instances",
                    selector="instance_type=c5.large",
                    count=1,
                ),
            ],
        )
        director = FluxDirector(scenario=scenario, output_dir=tmp_path)
        director.run()

        # Must have recorded resources
        assert len(director.world.resources) > 0

        for resource_id, resource in director.world.resources.items():
            intervals = director.interval_ledger.get_intervals(resource_id)
            assert len(intervals) > 0, f"Resource {resource_id} has no intervals"

            # Sort by start_time
            sorted_intervals = sorted(intervals, key=lambda inv: inv.start_time)
            assert (
                sorted_intervals == intervals
            )  # intervals should already be in chronological order

            # Initial start_time matches resource creation or simulation start (if baseline)
            if resource.created_at <= start_date:
                assert sorted_intervals[0].start_time == start_date
            else:
                assert sorted_intervals[0].start_time == resource.created_at

            # Adjacent pairs: intervals[i].end_time == intervals[i+1].start_time
            for i in range(len(sorted_intervals) - 1):
                assert sorted_intervals[i].end_time == sorted_intervals[i + 1].start_time, (
                    f"Gap or overlap for {resource_id} between interval {i} "
                    f"({sorted_intervals[i].end_time}) and {i + 1} ({sorted_intervals[i + 1].start_time})"
                )

            # Final interval end_time matches sim_end_time
            assert sorted_intervals[-1].end_time == sim_end_time, (
                f"Resource {resource_id} last interval end {sorted_intervals[-1].end_time} != {sim_end_time}"
            )

            # Total duration matches exactly
            expected_total_hours = (
                sim_end_time - sorted_intervals[0].start_time
            ).total_seconds() / 3600.0
            actual_total_hours = sum(inv.duration_hours for inv in sorted_intervals)
            assert abs(actual_total_hours - expected_total_hours) < 1e-6

    def test_baseline_resources_produce_intervals_from_simulation_start(
        self, tmp_path: Path
    ) -> None:
        """Test that baseline resources produce intervals starting at scenario.simulation.start_date."""
        start_date = datetime(2026, 3, 1, 0, 0, 0)
        scenario = ScenarioConfig(
            scenario_name="Baseline Start Test",
            version="1.0",
            company="TestCorp",
            simulation=SimulationConfig(
                start_date=start_date,
                duration_hours=24,
                accounts=[
                    AccountConfig(
                        id="123456789012",
                        name="test-account",
                        regions=["us-east-1"],
                    )
                ],
            ),
            seed=123,
            baseline=BaselineConfig(
                resources=[
                    BaselineResource(
                        service="ec2", count=2, instance_type="m5.xlarge", age_days=10
                    ),
                    BaselineResource(
                        service="s3", count=1, bucket_name="archive-bucket", age_days=30
                    ),
                    BaselineResource(
                        service="dynamodb", count=1, table_name="sessions", age_days=5
                    ),
                    BaselineResource(
                        service="rds", count=1, db_instance_class="db.t3.medium", age_days=15
                    ),
                ]
            ),
            scripted_events=[],
        )
        director = FluxDirector(scenario=scenario, output_dir=tmp_path)
        director.run()

        for resource_id in director.world.resources:
            intervals = director.interval_ledger.get_intervals(resource_id)
            assert len(intervals) >= 1
            assert intervals[0].start_time == start_date
            # Ensure the age_days didn't leak into the billing interval start time
            assert intervals[0].start_time != director.world.resources[resource_id].created_at

    def test_scripted_events_produce_contiguous_non_overlapping_intervals(
        self, tmp_path: Path
    ) -> None:
        """Test that scripted events (launch, mutate, stop, terminate) produce contiguous intervals."""
        start_date = datetime(2026, 1, 1, 0, 0, 0)
        duration_hours = 72
        sim_end_time = start_date + timedelta(hours=duration_hours)

        scenario = ScenarioConfig(
            scenario_name="Scripted Lifecycle Intervals",
            version="1.0",
            company="TestCorp",
            simulation=SimulationConfig(
                start_date=start_date,
                duration_hours=duration_hours,
                accounts=[
                    AccountConfig(
                        id="123456789012",
                        name="test-account",
                        regions=["us-east-1"],
                    )
                ],
            ),
            seed=99,
            # This test pins the capacity each scripted event sets, so it has
            # to see the declared values rather than demand-scaled ones.
            demand=DemandConfig(enabled=False),
            baseline=BaselineConfig(
                resources=[
                    BaselineResource(service="dynamodb", count=1, table_name="config-table"),
                    BaselineResource(service="ebs", count=1, size_gb=100, volume_type="gp3"),
                ]
            ),
            scripted_events=[
                # Launch EC2 at hour 6
                ScriptedEvent(
                    hour=6,
                    action="launch_instances",
                    instance_type="m5.large",
                    count=1,
                ),
                # Mutate DynamoDB capacity at hour 12
                ScriptedEvent(
                    hour=12,
                    action="update_table_capacity",
                    selector="resource_type=dynamodb",
                    rcu=30,
                    wcu=30,
                ),
                # Mutate EBS volume at hour 24
                ScriptedEvent(
                    hour=24,
                    action="modify_volumes",
                    selector="resource_type=ebs",
                    size_gb=250,
                    iops=4000,
                    throughput=200,
                ),
                # Stop EC2 at hour 36
                ScriptedEvent(
                    hour=36,
                    action="stop_instances",
                    selector="resource_type=ec2",
                    count=1,
                ),
                # Start EC2 at hour 48
                ScriptedEvent(
                    hour=48,
                    action="start_instances",
                    selector="resource_type=ec2",
                    count=1,
                ),
                # Terminate EC2 at hour 60
                ScriptedEvent(
                    hour=60,
                    action="terminate_instances",
                    selector="resource_type=ec2",
                    count=1,
                ),
            ],
        )
        director = FluxDirector(scenario=scenario, output_dir=tmp_path)
        director.run()

        # Verify DynamoDB has contiguous intervals reflecting the capacity update
        ddb_resources = [
            r for r in director.world.resources.values() if isinstance(r, DynamoDBResource)
        ]
        assert len(ddb_resources) == 1
        ddb_intervals = director.interval_ledger.get_intervals(ddb_resources[0].id)
        assert len(ddb_intervals) >= 2
        for i in range(len(ddb_intervals) - 1):
            assert ddb_intervals[i].end_time == ddb_intervals[i + 1].start_time
        assert ddb_intervals[0].start_time == start_date
        assert ddb_intervals[-1].end_time == sim_end_time
        # Before mutation: RCU/WCU = 5, 5
        assert ddb_intervals[0].key[4:6] == (5, 5)
        assert ddb_intervals[0].is_billable is True
        # After mutation: RCU/WCU = 30, 30
        assert ddb_intervals[-1].key[4:6] == (30, 30)
        assert ddb_intervals[-1].is_billable is True

        # Verify EBS has 2 intervals (one before hr 24, one after hr 24)
        ebs_resources = [r for r in director.world.resources.values() if isinstance(r, EBSResource)]
        assert len(ebs_resources) == 1
        ebs_intervals = director.interval_ledger.get_intervals(ebs_resources[0].id)
        assert len(ebs_intervals) == 2
        assert ebs_intervals[0].end_time == ebs_intervals[1].start_time
        assert ebs_intervals[0].start_time == start_date
        assert ebs_intervals[1].end_time == sim_end_time

        # Verify EC2 has multiple lifecycle intervals
        ec2_resources = [r for r in director.world.resources.values() if isinstance(r, EC2Resource)]
        assert len(ec2_resources) == 1
        ec2_intervals = director.interval_ledger.get_intervals(ec2_resources[0].id)
        assert len(ec2_intervals) >= 6
        for i in range(len(ec2_intervals) - 1):
            assert ec2_intervals[i].end_time == ec2_intervals[i + 1].start_time
        assert ec2_intervals[-1].end_time == sim_end_time

    def test_resource_no_mutations_72h_produces_single_interval(self, tmp_path: Path) -> None:
        """Test that a resource with no mutations over 72 hours produces exactly one interval."""
        start_date = datetime(2026, 5, 1, 0, 0, 0)
        duration_hours = 72
        sim_end_time = start_date + timedelta(hours=duration_hours)

        scenario = ScenarioConfig(
            scenario_name="Steady 72h EC2",
            version="1.0",
            company="TestCorp",
            simulation=SimulationConfig(
                start_date=start_date,
                duration_hours=duration_hours,
                accounts=[
                    AccountConfig(
                        id="123456789012",
                        name="test-account",
                        regions=["us-east-1"],
                    )
                ],
            ),
            seed=42,
            baseline=BaselineConfig(
                resources=[
                    BaselineResource(service="ec2", count=1, instance_type="c5.xlarge"),
                ]
            ),
            scripted_events=[],
        )
        director = FluxDirector(scenario=scenario, output_dir=tmp_path)
        director.run()

        assert len(director.world.resources) == 1
        res = list(director.world.resources.values())[0]
        intervals = director.interval_ledger.get_intervals(res.id)
        assert len(intervals) == 1
        inv = intervals[0]
        assert inv.resource_id == res.id
        assert inv.start_time == start_date
        assert inv.end_time == sim_end_time
        assert inv.duration_hours == 72.0
        assert inv.is_billable is True

    def test_close_billing_intervals_default_end_time(self, tmp_path: Path) -> None:
        """Test close_billing_intervals with end_time=None uses current simulation time."""
        scenario = ScenarioConfig(
            scenario_name="Close Default Test",
            version="1.0",
            company="TestCorp",
            simulation=SimulationConfig(
                start_date=datetime(2026, 1, 1, 0, 0, 0),
                duration_hours=10,
                accounts=[
                    AccountConfig(
                        id="123456789012",
                        name="test-account",
                        regions=["us-east-1"],
                    )
                ],
            ),
            seed=42,
            baseline=BaselineConfig(
                resources=[
                    BaselineResource(service="ec2", count=1, instance_type="t3.nano"),
                ]
            ),
        )
        director = FluxDirector(scenario=scenario, output_dir=tmp_path)
        director._initialize_baseline()

        # Advance sim time by 5 hours
        director.env.run(until=5 * 3600)

        closed = director.close_billing_intervals()
        assert len(closed) == 1
        assert closed[0].end_time == datetime(2026, 1, 1, 5, 0, 0)
        assert closed[0].duration_hours == 5.0
