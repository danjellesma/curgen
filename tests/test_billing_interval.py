"""The interval ledger, the billing key of every service, and the director that drives them.

An interval must close exactly when something that sets the price changes, so
each service's key is pinned field by field: a price-determining attribute left
out of the key bills the old price for the rest of the run. Which states bill
lives in ``test_billing_interval_cross_service_agreement.py``.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from curgen.billing_interval import IntervalLedger, extract_billing_key
from curgen.director import FluxDirector
from curgen.models import (
    APIGatewayResource,
    APIGatewayState,
    BedrockResource,
    BedrockState,
    CloudFrontDistributionResource,
    CloudFrontState,
    CloudWatchAlarmResource,
    CloudWatchDashboardResource,
    CloudWatchLogsResource,
    CloudWatchLogsState,
    CloudWatchMetricGroupResource,
    CloudWatchState,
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
    PublicIPv4AddressResource,
    RDSResource,
    RDSState,
    RedshiftResource,
    RedshiftState,
    Resource,
    ResourceState,
    S3BucketResource,
    S3BucketState,
    S3StorageClass,
    SageMakerJobResource,
    SageMakerState,
    SecretsManagerResource,
    SecretsManagerState,
    SNSTopicResource,
    SNSTopicState,
    SQSQueueResource,
    SQSQueueState,
    TransitGatewayAttachmentResource,
    TransitGatewayResource,
    VPCEndpointResource,
    VPCResourceState,
)
from curgen.scenario import ScenarioConfig

T0 = datetime(2026, 1, 1)
ACCOUNT_ID = "111122223333"
REGION = "us-east-1"
ACTIVE = ResourceState.ACTIVE
RUNNING = ResourceState.RUNNING


def _make[R: Resource](cls: type[R], state: ResourceState, **fields: Any) -> R:
    fields = {"id": "r-1", "resource_type": "x", **fields}
    return cls(account_id=ACCOUNT_ID, region=REGION, state=state, created_at=T0, **fields)


def _ec2(resource_id: str = "i-1", instance_type: str = "m5.large", **fields: Any) -> EC2Resource:
    return _make(
        EC2Resource,
        RUNNING,
        id=resource_id,
        resource_type="ec2",
        instance_type=instance_type,
        launch_time=T0,
        **fields,
    )


class TestLedger:
    def test_state_changes_split_and_toggle_billing(self) -> None:
        """RUNNING -> STOPPED -> RUNNING is three intervals, the middle one free."""
        ledger = IntervalLedger()
        instance = _ec2()
        assert ledger.record_change(instance, T0) is None
        assert ledger.record_change(instance, T0 + timedelta(hours=2)) is None

        instance.state = ResourceState.STOPPED
        first = ledger.record_change(instance, T0 + timedelta(hours=5))
        instance.state = RUNNING
        ledger.record_change(instance, T0 + timedelta(hours=8))
        ledger.close_interval("i-1", T0 + timedelta(hours=12))

        intervals = ledger.get_intervals("i-1")
        assert intervals[0] == first
        assert [(i.key[0], i.duration_hours, i.is_billable) for i in intervals] == [
            (RUNNING, 5.0, True),
            (ResourceState.STOPPED, 3.0, False),
            (RUNNING, 4.0, True),
        ]
        assert (first.resource_type, first.account_id, first.region) == ("ec2", ACCOUNT_ID, REGION)
        assert ledger.active_intervals == {}

    def test_close_all_closes_every_resource_once(self) -> None:
        ledger = IntervalLedger()
        ledger.record_change(_ec2("i-2"), T0)
        ledger.record_change(_ec2("i-1"), T0 + timedelta(hours=2))

        end = T0 + timedelta(hours=24)
        closed = ledger.close_all(end)

        # Sorted by ID, not by insertion, so output order is reproducible.
        assert [(i.resource_id, i.duration_hours) for i in closed] == [("i-1", 22.0), ("i-2", 24.0)]
        assert ledger.close_all(end + timedelta(hours=1)) == []
        assert ledger.close_interval("i-1", end) is None
        assert ledger.get_intervals() == closed
        assert ledger.get_intervals("i-2") == [closed[1]]
        assert ledger.get_intervals("i-unknown") == []


#: One resource per service with every price-determining field away from its
#: default, and the exact key it must produce.
_KEYS: list[tuple[Resource, tuple[Any, ...]]] = [
    (_ec2(), (RUNNING, ACCOUNT_ID, REGION, "m5.large", "Linux", "Shared")),
    (
        _ec2(operating_system="Windows", tenancy="Dedicated"),
        (RUNNING, ACCOUNT_ID, REGION, "m5.large", "Windows", "Dedicated"),
    ),
    (
        _make(
            EBSResource,
            RUNNING,
            volume_type="io2",
            size_gb=200,
            iops=5000,
            throughput=500,
            ebs_state=EBSState.IN_USE,
        ),
        (RUNNING, ACCOUNT_ID, REGION, "io2", 200, 5000, 500),
    ),
    (
        _make(
            S3BucketResource,
            ACTIVE,
            bucket_name="b",
            bucket_arn="arn:b",
            storage_class=S3StorageClass.GLACIER,
            storage_bytes=5000,
            s3_state=S3BucketState.ACTIVE,
        ),
        (ACTIVE, ACCOUNT_ID, REGION, "GLACIER", 5000),
    ),
    (
        _make(
            DynamoDBResource,
            ACTIVE,
            table_name="t",
            table_arn="arn:t",
            billing_mode=DynamoDBBillingMode.PAY_PER_REQUEST,
            read_capacity_units=10,
            write_capacity_units=20,
            storage_gb=15.5,
        ),
        (ACTIVE, ACCOUNT_ID, REGION, "PAY_PER_REQUEST", 10, 20, 15.5),
    ),
    (
        _make(
            RDSResource,
            ACTIVE,
            db_instance_identifier="db",
            db_instance_arn="arn:db",
            db_instance_class="db.r5.large",
            engine="postgres",
            allocated_storage=100,
            storage_type="gp3",
            iops=3000,
            multi_az=True,
            rds_state=RDSState.AVAILABLE,
        ),
        (
            ACTIVE,
            RDSState.AVAILABLE,
            ACCOUNT_ID,
            REGION,
            "postgres",
            "db.r5.large",
            100,
            "gp3",
            3000,
            True,
            "8.0",
            False,
            "yr1_yr2",
        ),
    ),
    (
        _make(
            EKSNodeGroupResource,
            ACTIVE,
            nodegroup_name="ng",
            nodegroup_arn="arn:ng",
            cluster_name="c",
            instance_types=["t3.medium", "t3.large"],
            desired_size=4,
            node_role_arn="arn:role",
            nodegroup_state=EKSNodeGroupState.ACTIVE,
        ),
        (ACTIVE, EKSNodeGroupState.ACTIVE, ACCOUNT_ID, REGION, ("t3.medium", "t3.large"), 4),
    ),
    (
        _make(
            EKSClusterResource,
            ACTIVE,
            cluster_name="c",
            cluster_arn="arn:c",
            endpoint="https://e",
            role_arn="arn:role",
            eks_state=EKSClusterState.ACTIVE,
        ),
        (ACTIVE, EKSClusterState.ACTIVE, ACCOUNT_ID, REGION, False),
    ),
    (
        _make(
            ECSServiceResource,
            ACTIVE,
            service_name="s",
            service_arn="arn:s",
            cluster_arn="arn:c",
            task_definition="td:1",
            launch_type=ECSLaunchType.FARGATE,
            running_count=3,
            ecs_service_state=ECSServiceState.ACTIVE,
            tags={"_cpu": "512", "_memory": "1024"},
        ),
        (ACTIVE, ECSServiceState.ACTIVE, ACCOUNT_ID, REGION, "FARGATE", 3, "512", "1024"),
    ),
    (
        _make(
            ECSTaskResource,
            RUNNING,
            task_arn="arn:t",
            task_definition_arn="arn:td",
            cluster_arn="arn:c",
            launch_type=ECSLaunchType.FARGATE,
            cpu="1024",
            memory="2048",
            ecs_task_state=ECSTaskState.RUNNING,
        ),
        (RUNNING, ECSTaskState.RUNNING, ACCOUNT_ID, REGION, "FARGATE", "1024", "2048"),
    ),
    (
        _make(
            ECSClusterResource,
            ACTIVE,
            cluster_name="c",
            cluster_arn="arn:c",
            ecs_state=ECSClusterState.ACTIVE,
        ),
        (ACTIVE, ECSClusterState.ACTIVE, ACCOUNT_ID, REGION),
    ),
    (
        _make(
            ElastiCacheResource,
            ACTIVE,
            cluster_id="c",
            cluster_arn="arn:c",
            engine="redis",
            node_type="cache.r6g.large",
            num_cache_nodes=3,
            elasticache_state=ElastiCacheState.AVAILABLE,
        ),
        (ACTIVE, ElastiCacheState.AVAILABLE, ACCOUNT_ID, REGION, "redis", "cache.r6g.large", 3),
    ),
    (
        _make(
            OpenSearchResource,
            ACTIVE,
            domain_name="d",
            domain_arn="arn:d",
            instance_type="r6g.large.search",
            instance_count=4,
            ebs_volume_size=200,
            ebs_volume_type="gp3",
            dedicated_master_enabled=True,
            dedicated_master_type="m6g.large.search",
            dedicated_master_count=3,
            opensearch_state=OpenSearchState.ACTIVE,
        ),
        (
            ACTIVE,
            OpenSearchState.ACTIVE,
            ACCOUNT_ID,
            REGION,
            "r6g.large.search",
            4,
            200,
            "gp3",
            True,
            "m6g.large.search",
            3,
        ),
    ),
    (
        _make(
            RedshiftResource,
            ACTIVE,
            cluster_identifier="c",
            cluster_arn="arn:c",
            node_type="ra3.xlplus",
            number_of_nodes=2,
            redshift_state=RedshiftState.AVAILABLE,
        ),
        (ACTIVE, RedshiftState.AVAILABLE, ACCOUNT_ID, REGION, "ra3.xlplus", 2),
    ),
    (
        _make(
            LambdaResource,
            ACTIVE,
            function_name="f",
            function_arn="arn:f",
            runtime="python3.12",
            memory_mb=1024,
            invocations_per_hour=5000,
            avg_duration_ms=250,
            lambda_state=LambdaState.ACTIVE,
        ),
        (ACTIVE, LambdaState.ACTIVE, ACCOUNT_ID, REGION, 1024, 5000, 250),
    ),
    (
        _make(
            ELBResource,
            ACTIVE,
            load_balancer_arn="arn:e",
            load_balancer_name="e",
            lb_type="network",
            scheme="internet-facing",
            dns_name="e.example.com",
        ),
        (ACTIVE, ACCOUNT_ID, REGION, "network", 0.0),
    ),
    (
        _make(
            SQSQueueResource,
            ACTIVE,
            queue_name="q.fifo",
            queue_arn="arn:q",
            queue_url="https://sqs/q.fifo",
            fifo_queue=True,
            monthly_requests=500_000,
            sqs_state=SQSQueueState.ACTIVE,
        ),
        (ACTIVE, SQSQueueState.ACTIVE, ACCOUNT_ID, REGION, True, 500_000),
    ),
    (
        _make(
            SNSTopicResource,
            ACTIVE,
            topic_name="t.fifo",
            topic_arn="arn:t",
            fifo_topic=True,
            monthly_notifications=200_000,
            sns_state=SNSTopicState.ACTIVE,
        ),
        (ACTIVE, SNSTopicState.ACTIVE, ACCOUNT_ID, REGION, True, 200_000),
    ),
    (
        _make(
            NATGatewayResource,
            ACTIVE,
            nat_gateway_id="n",
            nat_gateway_arn="arn:n",
            vpc_id="v",
            subnet_id="s",
            data_processed_gb=150.0,
            nat_state=NATGatewayState.AVAILABLE,
        ),
        (ACTIVE, NATGatewayState.AVAILABLE, ACCOUNT_ID, REGION, 150.0),
    ),
    (
        _make(
            PublicIPv4AddressResource,
            ACTIVE,
            allocation_id="e",
            public_ipv4_arn="arn:e",
            address_status="idle",
            vpc_state=VPCResourceState.AVAILABLE,
        ),
        (ACTIVE, VPCResourceState.AVAILABLE, ACCOUNT_ID, REGION, "idle"),
    ),
    (
        _make(
            VPCEndpointResource,
            ACTIVE,
            vpc_endpoint_id="e",
            vpc_endpoint_arn="arn:e",
            vpc_id="v",
            endpoint_service="s",
            availability_zone_count=2,
            gb_per_hour=1.5,
            vpc_state=VPCResourceState.AVAILABLE,
        ),
        (ACTIVE, VPCResourceState.AVAILABLE, ACCOUNT_ID, REGION, 2, 1.5),
    ),
    (
        _make(
            TransitGatewayResource,
            ACTIVE,
            transit_gateway_id="t",
            transit_gateway_arn="arn:t",
            transit_gateway_name="core",
            vpc_state=VPCResourceState.AVAILABLE,
        ),
        (ACTIVE, VPCResourceState.AVAILABLE, ACCOUNT_ID, REGION),
    ),
    (
        _make(
            TransitGatewayAttachmentResource,
            ACTIVE,
            transit_gateway_attachment_id="a",
            transit_gateway_attachment_arn="arn:a",
            transit_gateway_id="t",
            transit_gateway_name="core",
            vpc_id="v",
            gb_per_hour=1.5,
            vpc_state=VPCResourceState.AVAILABLE,
        ),
        (ACTIVE, VPCResourceState.AVAILABLE, ACCOUNT_ID, REGION, 1.5),
    ),
    (
        _make(
            CloudWatchLogsResource,
            ACTIVE,
            log_group_name="/lg",
            log_group_arn="arn:lg",
            stored_bytes=10_000_000,
            ingested_bytes_per_month=50_000_000,
            logs_state=CloudWatchLogsState.ACTIVE,
        ),
        (ACTIVE, CloudWatchLogsState.ACTIVE, ACCOUNT_ID, REGION, 10_000_000, 50_000_000),
    ),
    (
        _make(
            CloudWatchMetricGroupResource,
            ACTIVE,
            metric_namespace="Shop/Api",
            metric_count=300,
            monthly_requests=40_000,
            monthly_metrics_requested=5_000,
            cloudwatch_state=CloudWatchState.ACTIVE,
        ),
        (ACTIVE, CloudWatchState.ACTIVE, ACCOUNT_ID, REGION, 300, 40_000, 5_000),
    ),
    (
        _make(
            CloudWatchAlarmResource,
            ACTIVE,
            alarm_name="errors",
            alarm_type="high_resolution",
            metric_count=2,
            cloudwatch_state=CloudWatchState.ACTIVE,
        ),
        (ACTIVE, CloudWatchState.ACTIVE, ACCOUNT_ID, REGION, "high_resolution", 2),
    ),
    (
        _make(
            CloudWatchDashboardResource,
            ACTIVE,
            dashboard_name="ops",
            metric_count=75,
            cloudwatch_state=CloudWatchState.ACTIVE,
        ),
        (ACTIVE, CloudWatchState.ACTIVE, ACCOUNT_ID, REGION, 75),
    ),
    (
        _make(
            CloudFrontDistributionResource,
            ACTIVE,
            distribution_id="D1",
            distribution_arn="arn:d",
            domain_name="d.cf.net",
            origin_domain="o.example.com",
            enabled=True,
            monthly_requests=2_500_000,
            data_transfer_gb=500.0,
            cloudfront_state=CloudFrontState.DEPLOYED,
        ),
        (ACTIVE, CloudFrontState.DEPLOYED, True, ACCOUNT_ID, REGION, 2_500_000, 500.0),
    ),
    (
        _make(
            KMSKeyResource,
            ACTIVE,
            key_id="k",
            key_arn="arn:k",
            key_spec="RSA_2048",
            monthly_requests=50_000,
            kms_state=KMSKeyState.ENABLED,
        ),
        (ACTIVE, KMSKeyState.ENABLED, ACCOUNT_ID, REGION, "RSA_2048", 50_000),
    ),
    (
        _make(
            SecretsManagerResource,
            ACTIVE,
            secret_id="s",
            secret_arn="arn:s",
            secret_name="s",
            monthly_api_calls=30_000,
            secrets_state=SecretsManagerState.ACTIVE,
        ),
        (ACTIVE, SecretsManagerState.ACTIVE, ACCOUNT_ID, REGION, 30_000),
    ),
    (
        _make(
            APIGatewayResource,
            ACTIVE,
            api_id="a",
            api_arn="arn:a",
            api_name="a",
            api_type="REST",
            monthly_requests=10_000_000,
            api_state=APIGatewayState.ACTIVE,
        ),
        (ACTIVE, APIGatewayState.ACTIVE, ACCOUNT_ID, REGION, "REST", 10_000_000),
    ),
    (
        _make(
            BedrockResource,
            ACTIVE,
            endpoint_name="e",
            endpoint_arn="arn:e",
            provider="Anthropic",
            model_id="m",
            tier="batch",
            hourly_input_tokens=1,
            hourly_output_tokens=2,
            hourly_cache_read_tokens=3,
            hourly_cache_write_tokens=4,
            bedrock_state=BedrockState.ACTIVE,
        ),
        (
            ACTIVE,
            BedrockState.ACTIVE,
            ACCOUNT_ID,
            REGION,
            "Anthropic",
            "m",
            "batch",
            1,
            2,
            3,
            4,
        ),
    ),
    (
        _make(
            SageMakerJobResource,
            ACTIVE,
            job_name="j",
            job_type="processing",
            duration_hours=4,
            instance_type="ml.c5.xlarge",
            instance_count=3,
            sagemaker_state=SageMakerState.IN_PROGRESS,
        ),
        (
            ACTIVE,
            SageMakerState.IN_PROGRESS,
            ACCOUNT_ID,
            REGION,
            "processing",
            "ml.c5.xlarge",
            3,
        ),
    ),
    (_make(Resource, ACTIVE, resource_type="custom_service"), (ACTIVE, ACCOUNT_ID, REGION)),
]


@pytest.mark.parametrize(
    ("resource", "expected"), _KEYS, ids=[type(resource).__name__ for resource, _ in _KEYS]
)
def test_billing_key_holds_every_price_determining_field(
    resource: Resource, expected: tuple[Any, ...]
) -> None:
    assert extract_billing_key(resource) == expected


class TestDirectorDrivesTheLedger:
    """One run of baseline resources plus a scripted lifecycle."""

    START = datetime(2026, 1, 1)
    END = START + timedelta(hours=72)

    @pytest.fixture(scope="class")
    @classmethod
    def director(cls, tmp_path_factory: pytest.TempPathFactory) -> FluxDirector:
        output_dir: Path = tmp_path_factory.mktemp("interval_run")
        director = FluxDirector(
            scenario=ScenarioConfig.model_validate(
                {
                    "company": "TestCorp",
                    "seed": 99,
                    "simulation": {
                        "start_date": cls.START,
                        "duration_hours": 72,
                        "accounts": [{"id": ACCOUNT_ID, "name": "test", "regions": [REGION]}],
                    },
                    # The keys below are the declared capacities, not
                    # demand-scaled ones.
                    "demand": {"enabled": False},
                    "baseline": {
                        "resources": [
                            {"service": "dynamodb", "count": 1, "age_days": 5},
                            {
                                "service": "ebs",
                                "count": 1,
                                "size_gb": 100,
                                "volume_type": "gp3",
                                "age_days": 10,
                            },
                            {"service": "rds", "count": 1, "age_days": 15},
                        ]
                    },
                    "scripted_events": [
                        {
                            "hour": 6,
                            "action": "launch_instances",
                            "instance_type": "m5.large",
                            "count": 1,
                        },
                        {
                            "hour": 12,
                            "action": "update_table_capacity",
                            "selector": "resource_type=dynamodb",
                            "rcu": 30,
                            "wcu": 30,
                        },
                        {
                            "hour": 24,
                            "action": "modify_volumes",
                            "selector": "resource_type=ebs",
                            "size_gb": 250,
                            "iops": 4000,
                            "throughput": 200,
                        },
                        {
                            "hour": 36,
                            "action": "stop_instances",
                            "selector": "resource_type=ec2",
                            "count": 1,
                        },
                        {
                            "hour": 48,
                            "action": "start_instances",
                            "selector": "resource_type=ec2",
                            "count": 1,
                        },
                        {
                            "hour": 60,
                            "action": "terminate_instances",
                            "selector": "resource_type=ec2",
                            "count": 1,
                        },
                    ],
                }
            ),
            output_dir=output_dir,
        )
        director.run()
        return director

    @staticmethod
    def _only(director: FluxDirector, cls: type[Resource]) -> list[Any]:
        (resource,) = [r for r in director.world.resources.values() if isinstance(r, cls)]
        return director.interval_ledger.get_intervals(resource.id)

    def test_every_resource_is_covered_without_gap_or_overlap(self, director: FluxDirector) -> None:
        """A baseline resource bills from the run's start, not from its ``age_days`` creation."""
        assert director.interval_ledger.active_intervals == {}
        assert len(director.world.resources) == 4
        for resource_id, resource in director.world.resources.items():
            intervals = director.interval_ledger.get_intervals(resource_id)
            assert intervals[0].start_time == max(resource.created_at, self.START)
            assert intervals[-1].end_time == self.END
            for current, following in zip(intervals, intervals[1:], strict=False):
                assert current.end_time == following.start_time, resource_id

    def test_an_untouched_resource_is_one_interval(self, director: FluxDirector) -> None:
        (interval,) = self._only(director, RDSResource)
        assert interval.duration_hours == 72.0
        assert interval.is_billable

    def test_priced_changes_split_at_the_event_and_keep_billing(
        self, director: FluxDirector
    ) -> None:
        tables = self._only(director, DynamoDBResource)
        assert tables[0].end_time == self.START + timedelta(hours=12)
        assert tables[0].key[4:6] == (5, 5)
        assert tables[-1].key[4:6] == (30, 30)
        assert all(interval.is_billable for interval in tables)

        before, after = self._only(director, EBSResource)
        assert before.key[3:] == ("gp3", 100, None, None)
        assert after.key[3:] == ("gp3", 250, 4000, 200)
        assert after.start_time == self.START + timedelta(hours=24)

    def test_an_instance_bills_only_while_running(self, director: FluxDirector) -> None:
        intervals = self._only(director, EC2Resource)
        billed = [i for i in intervals if i.is_billable]
        assert [i.key[0] for i in billed] == [RUNNING, RUNNING]
        assert [i.end_time for i in billed] == [
            self.START + timedelta(hours=36),
            self.START + timedelta(hours=60),
        ]
        assert intervals[-1].key[0] == ResourceState.TERMINATED
