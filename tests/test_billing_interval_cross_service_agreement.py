"""Which states bill, for every service, asked both ways.

``is_billable()`` answers from a live resource or from the price-determining key
tuple ``extract_billing_key()`` derives from one. This module sweeps one
resource per service across every value of its sub-state, states which of them
bill, and requires the two call forms to agree.

EBS and S3 cannot be answered from the key alone: their rule needs
``ebs_state`` / ``s3_state``, which the key leaves out on purpose. Adding it
would split CUR billing intervals on every attach and detach, although neither
changes the price. ``is_billable(key=...)`` must raise for those two rather
than guess.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

import pytest

from curgen.billing_interval import extract_billing_key, is_billable
from curgen.models import (
    APIGatewayResource,
    APIGatewayState,
    AthenaCapacityReservationResource,
    AthenaCapacityReservationState,
    AthenaWorkgroupResource,
    AthenaWorkgroupState,
    AuroraClusterResource,
    AuroraClusterState,
    AuroraInstanceResource,
    AuroraInstanceState,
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
    GlueCatalogResource,
    GlueCatalogState,
    GlueCrawlerResource,
    GlueCrawlerState,
    GlueJobResource,
    GlueJobState,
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
    SageMakerEndpointResource,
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

T0 = datetime(2026, 1, 1)
ACCOUNT_ID = "111122223333"
REGION = "us-east-1"

NO_KEY_ANSWER = {"ebs", "s3"}


def _base(cls: type[Resource], resource_type: str, **kwargs: Any) -> Resource:
    return cls(
        id=f"{resource_type}-1",
        resource_type=resource_type,
        account_id=ACCOUNT_ID,
        region=REGION,
        created_at=T0,
        **kwargs,
    )


# Each entry: service name -> (builder(substate) -> Resource, [substates to sweep]).
# The builder holds every other field fixed at an arbitrary valid value so
# only the sub-state varies between cases.
_CASES: dict[str, tuple[Callable[[Any], Resource], list[Any]]] = {
    "ec2": (
        lambda st: _base(EC2Resource, "ec2", state=st, instance_type="m5.large", launch_time=T0),
        [ResourceState.RUNNING, ResourceState.STOPPED],
    ),
    "ebs": (
        lambda st: _base(
            EBSResource,
            "ebs",
            state=ResourceState.RUNNING,
            volume_type="gp3",
            size_gb=100,
            ebs_state=st,
        ),
        list(EBSState),
    ),
    "s3": (
        lambda st: _base(
            S3BucketResource,
            "s3",
            state=ResourceState.ACTIVE,
            bucket_name="b",
            bucket_arn="arn:b",
            storage_class=S3StorageClass.STANDARD,
            storage_bytes=100,
            s3_state=st,
        ),
        list(S3BucketState),
    ),
    "dynamodb": (
        lambda st: _base(
            DynamoDBResource,
            "dynamodb",
            state=st,
            table_name="t",
            table_arn="arn:t",
            billing_mode=DynamoDBBillingMode.PAY_PER_REQUEST,
            read_capacity_units=1,
            write_capacity_units=1,
            storage_gb=1.0,
        ),
        [
            ResourceState.ACTIVE,
            ResourceState.CREATING,
            ResourceState.UPDATING,
            ResourceState.DELETING,
        ],
    ),
    "rds": (
        lambda st: _base(
            RDSResource,
            "rds",
            state=ResourceState.ACTIVE,
            db_instance_identifier="d",
            db_instance_arn="arn:d",
            db_instance_class="db.r5.large",
            engine="postgres",
            allocated_storage=100,
            storage_type="gp3",
            iops=3000,
            multi_az=True,
            rds_state=st,
        ),
        list(RDSState),
    ),
    "aurora_cluster": (
        lambda st: _base(
            AuroraClusterResource,
            "aurora_cluster",
            state=ResourceState.ACTIVE,
            db_cluster_identifier="c",
            db_cluster_arn="arn:c",
            engine="aurora-mysql",
            aurora_state=st,
        ),
        list(AuroraClusterState),
    ),
    "aurora_instance": (
        lambda st: _base(
            AuroraInstanceResource,
            "aurora_instance",
            state=ResourceState.ACTIVE,
            cluster_id="arn:c",
            db_cluster_identifier="c",
            db_instance_identifier="c-instance-1",
            db_instance_arn="arn:i",
            db_instance_class="db.r6g.large",
            engine="aurora-mysql",
            instance_role="writer",
            aurora_state=st,
        ),
        list(AuroraInstanceState),
    ),
    "eks_nodegroup": (
        lambda st: _base(
            EKSNodeGroupResource,
            "eks_nodegroup",
            state=ResourceState.ACTIVE,
            nodegroup_name="ng",
            nodegroup_arn="arn:ng",
            cluster_name="c",
            instance_types=["t3.medium"],
            desired_size=2,
            node_role_arn="arn:role",
            nodegroup_state=st,
        ),
        list(EKSNodeGroupState),
    ),
    "eks_cluster": (
        lambda st: _base(
            EKSClusterResource,
            "eks_cluster",
            state=ResourceState.ACTIVE,
            cluster_name="c",
            cluster_arn="arn:c",
            endpoint="https://e",
            role_arn="arn:role",
            eks_state=st,
        ),
        list(EKSClusterState),
    ),
    "ecs_service": (
        lambda st: _base(
            ECSServiceResource,
            "ecs_service",
            state=ResourceState.ACTIVE,
            service_name="s",
            service_arn="arn:s",
            cluster_arn="arn:cl",
            task_definition="td:1",
            launch_type=ECSLaunchType.FARGATE,
            running_count=1,
            ecs_service_state=st,
        ),
        list(ECSServiceState),
    ),
    "ecs_service_zero_running": (
        lambda st: _base(
            ECSServiceResource,
            "ecs_service",
            state=ResourceState.ACTIVE,
            service_name="s",
            service_arn="arn:s",
            cluster_arn="arn:cl",
            task_definition="td:1",
            launch_type=ECSLaunchType.FARGATE,
            running_count=0,
            ecs_service_state=st,
        ),
        [ECSServiceState.ACTIVE],
    ),
    "ecs_task": (
        lambda st: _base(
            ECSTaskResource,
            "ecs_task",
            state=ResourceState.RUNNING,
            task_arn="arn:t",
            task_definition_arn="arn:td",
            cluster_arn="arn:cl",
            launch_type=ECSLaunchType.FARGATE,
            cpu="256",
            memory="512",
            ecs_task_state=st,
        ),
        list(ECSTaskState),
    ),
    "ecs_cluster": (
        lambda st: _base(
            ECSClusterResource,
            "ecs_cluster",
            state=ResourceState.ACTIVE,
            cluster_name="c",
            cluster_arn="arn:c",
            ecs_state=st,
        ),
        list(ECSClusterState),
    ),
    "elasticache": (
        lambda st: _base(
            ElastiCacheResource,
            "elasticache",
            state=ResourceState.ACTIVE,
            cluster_id="ci",
            cluster_arn="arn:ci",
            engine="redis",
            node_type="cache.r6g.large",
            num_cache_nodes=1,
            elasticache_state=st,
        ),
        list(ElastiCacheState),
    ),
    "opensearch": (
        lambda st: _base(
            OpenSearchResource,
            "opensearch",
            state=ResourceState.ACTIVE,
            domain_name="d",
            domain_arn="arn:d",
            instance_type="r6g.large.search",
            instance_count=1,
            ebs_volume_size=100,
            ebs_volume_type="gp3",
            dedicated_master_enabled=False,
            dedicated_master_type=None,
            dedicated_master_count=0,
            opensearch_state=st,
        ),
        list(OpenSearchState),
    ),
    "redshift": (
        lambda st: _base(
            RedshiftResource,
            "redshift",
            state=ResourceState.ACTIVE,
            cluster_identifier="ci",
            cluster_arn="arn:ci",
            node_type="ra3.xlplus",
            number_of_nodes=1,
            redshift_state=st,
        ),
        list(RedshiftState),
    ),
    "lambda": (
        lambda st: _base(
            LambdaResource,
            "lambda",
            state=ResourceState.ACTIVE,
            function_name="f",
            function_arn="arn:f",
            runtime="python3.12",
            memory_mb=128,
            lambda_state=st,
        ),
        list(LambdaState),
    ),
    "elb": (
        lambda st: _base(
            ELBResource,
            "elb",
            state=st,
            load_balancer_arn="arn:e",
            load_balancer_name="e",
            lb_type="application",
            scheme="internet-facing",
            dns_name="e.example.com",
        ),
        [ResourceState.ACTIVE, ResourceState.PROVISIONING, ResourceState.FAILED],
    ),
    "sqs": (
        lambda st: _base(
            SQSQueueResource,
            "sqs",
            state=ResourceState.ACTIVE,
            queue_name="q",
            queue_arn="arn:q",
            queue_url="https://sqs/q",
            fifo_queue=False,
            monthly_requests=1,
            sqs_state=st,
        ),
        list(SQSQueueState),
    ),
    "sns": (
        lambda st: _base(
            SNSTopicResource,
            "sns",
            state=ResourceState.ACTIVE,
            topic_name="t",
            topic_arn="arn:t",
            fifo_topic=False,
            monthly_notifications=1,
            sns_state=st,
        ),
        list(SNSTopicState),
    ),
    "nat": (
        lambda st: _base(
            NATGatewayResource,
            "natgateway",
            state=ResourceState.ACTIVE,
            nat_gateway_id="n",
            nat_gateway_arn="arn:n",
            vpc_id="v",
            subnet_id="s",
            data_processed_gb=1.0,
            nat_state=st,
        ),
        list(NATGatewayState),
    ),
    "public_ipv4": (
        lambda st: _base(
            PublicIPv4AddressResource,
            "public_ipv4",
            state=ResourceState.ACTIVE,
            allocation_id="e",
            public_ipv4_arn="arn:e",
            vpc_state=st,
        ),
        list(VPCResourceState),
    ),
    "vpc_endpoint": (
        lambda st: _base(
            VPCEndpointResource,
            "vpc_endpoint",
            state=ResourceState.ACTIVE,
            vpc_endpoint_id="e",
            vpc_endpoint_arn="arn:e",
            vpc_id="v",
            endpoint_service="s",
            vpc_state=st,
        ),
        list(VPCResourceState),
    ),
    "transit_gateway": (
        lambda st: _base(
            TransitGatewayResource,
            "transit_gateway",
            state=ResourceState.ACTIVE,
            transit_gateway_id="t",
            transit_gateway_arn="arn:t",
            transit_gateway_name="core",
            vpc_state=st,
        ),
        list(VPCResourceState),
    ),
    "transit_gateway_attachment": (
        lambda st: _base(
            TransitGatewayAttachmentResource,
            "transit_gateway_attachment",
            state=ResourceState.ACTIVE,
            transit_gateway_attachment_id="a",
            transit_gateway_attachment_arn="arn:a",
            transit_gateway_id="t",
            transit_gateway_name="core",
            vpc_id="v",
            vpc_state=st,
        ),
        list(VPCResourceState),
    ),
    "cloudwatchlogs": (
        lambda st: _base(
            CloudWatchLogsResource,
            "cloudwatchlogs",
            state=ResourceState.ACTIVE,
            log_group_name="/lg",
            log_group_arn="arn:lg",
            stored_bytes=1,
            ingested_bytes_per_month=1,
            logs_state=st,
        ),
        list(CloudWatchLogsState),
    ),
    "cloudwatch_metrics": (
        lambda st: _base(
            CloudWatchMetricGroupResource,
            "cloudwatch_metrics",
            state=ResourceState.ACTIVE,
            metric_namespace="Shop/Api",
            cloudwatch_state=st,
        ),
        list(CloudWatchState),
    ),
    "cloudwatch_alarm": (
        lambda st: _base(
            CloudWatchAlarmResource,
            "cloudwatch_alarm",
            state=ResourceState.ACTIVE,
            alarm_name="errors",
            cloudwatch_state=st,
        ),
        list(CloudWatchState),
    ),
    "cloudwatch_dashboard": (
        lambda st: _base(
            CloudWatchDashboardResource,
            "cloudwatch_dashboard",
            state=ResourceState.ACTIVE,
            dashboard_name="ops",
            cloudwatch_state=st,
        ),
        list(CloudWatchState),
    ),
    "cloudfront": (
        lambda st: _base(
            CloudFrontDistributionResource,
            "cloudfront",
            state=ResourceState.ACTIVE,
            distribution_id="D1",
            distribution_arn="arn:d",
            domain_name="d.cf.net",
            origin_domain="o.example.com",
            enabled=True,
            monthly_requests=1,
            data_transfer_gb=1.0,
            cloudfront_state=st,
        ),
        list(CloudFrontState),
    ),
    "cloudfront_disabled": (
        lambda st: _base(
            CloudFrontDistributionResource,
            "cloudfront",
            state=ResourceState.ACTIVE,
            distribution_id="D1",
            distribution_arn="arn:d",
            domain_name="d.cf.net",
            origin_domain="o.example.com",
            enabled=False,
            monthly_requests=1,
            data_transfer_gb=1.0,
            cloudfront_state=st,
        ),
        [CloudFrontState.DEPLOYED],
    ),
    "kms": (
        lambda st: _base(
            KMSKeyResource,
            "kms",
            state=ResourceState.ACTIVE,
            key_id="k",
            key_arn="arn:k",
            key_spec="RSA_2048",
            monthly_requests=1,
            kms_state=st,
        ),
        list(KMSKeyState),
    ),
    "secretsmanager": (
        lambda st: _base(
            SecretsManagerResource,
            "secretsmanager",
            state=ResourceState.ACTIVE,
            secret_id="s",
            secret_arn="arn:s",
            secret_name="s",
            monthly_api_calls=1,
            secrets_state=st,
        ),
        list(SecretsManagerState),
    ),
    "apigateway": (
        lambda st: _base(
            APIGatewayResource,
            "apigateway",
            state=ResourceState.ACTIVE,
            api_id="a",
            api_arn="arn:a",
            api_name="a",
            api_type="REST",
            monthly_requests=1,
            api_state=st,
        ),
        list(APIGatewayState),
    ),
    "bedrock": (
        lambda st: _base(
            BedrockResource,
            "bedrock",
            state=ResourceState.ACTIVE,
            endpoint_name="e",
            endpoint_arn="arn:e",
            hourly_input_tokens=1000,
            bedrock_state=st,
        ),
        list(BedrockState),
    ),
    "sagemaker": (
        lambda st: _base(
            SageMakerEndpointResource,
            "sagemaker_endpoint",
            state=ResourceState.ACTIVE,
            endpoint_name="e",
            sagemaker_state=st,
        ),
        list(SageMakerState),
    ),
    "athena_workgroup": (
        lambda st: _base(
            AthenaWorkgroupResource,
            "athena_workgroup",
            state=ResourceState.ACTIVE,
            workgroup_name="w",
            workgroup_arn="arn:w",
            workgroup_state=st,
        ),
        list(AthenaWorkgroupState),
    ),
    "athena_capacity_reservation": (
        lambda st: _base(
            AthenaCapacityReservationResource,
            "athena_capacity_reservation",
            state=ResourceState.ACTIVE,
            reservation_name="r",
            reservation_arn="arn:r",
            reservation_state=st,
        ),
        list(AthenaCapacityReservationState),
    ),
    "glue_job": (
        lambda st: _base(
            GlueJobResource,
            "glue_job",
            state=ResourceState.ACTIVE,
            job_name="j",
            job_arn="arn:j",
            run_minutes=60,
            active_run_dpus=2,
            active_run_minutes_left=60,
            job_state=st,
        ),
        list(GlueJobState),
    ),
    "glue_crawler": (
        lambda st: _base(
            GlueCrawlerResource,
            "glue_crawler",
            state=ResourceState.ACTIVE,
            crawler_name="c",
            crawler_arn="arn:c",
            run_minutes=60,
            active_run_dpus=2,
            active_run_minutes_left=60,
            crawler_state=st,
        ),
        list(GlueCrawlerState),
    ),
    "glue_catalog": (
        lambda st: _base(
            GlueCatalogResource,
            "glue_catalog",
            state=ResourceState.ACTIVE,
            catalog_arn="arn:g",
            catalog_state=st,
        ),
        list(GlueCatalogState),
    ),
}

#: The sub-states AWS bills, per case. Everything else in the sweep is free.
#: In-place updates keep billing: treating the window as free cost a whole
#: billed hour in CUR per update and a spurious dip in ground truth.
_BILLABLE: dict[str, set[Any]] = {
    "ec2": {ResourceState.RUNNING},
    "ebs": {EBSState.AVAILABLE, EBSState.IN_USE},
    "s3": {S3BucketState.ACTIVE},
    "dynamodb": {ResourceState.ACTIVE, ResourceState.UPDATING},
    "rds": {RDSState.AVAILABLE, RDSState.STOPPING, RDSState.STOPPED, RDSState.STARTING},
    "aurora_cluster": {
        AuroraClusterState.AVAILABLE,
        AuroraClusterState.STOPPING,
        AuroraClusterState.STOPPED,
        AuroraClusterState.STARTING,
    },
    "aurora_instance": {AuroraInstanceState.AVAILABLE},
    "eks_nodegroup": {EKSNodeGroupState.ACTIVE, EKSNodeGroupState.UPDATING},
    "eks_cluster": {EKSClusterState.ACTIVE},
    "ecs_service": {ECSServiceState.ACTIVE},
    "ecs_service_zero_running": set(),
    "ecs_task": {ECSTaskState.RUNNING},
    "ecs_cluster": set(),  # the control plane is free
    "elasticache": {ElastiCacheState.AVAILABLE, ElastiCacheState.MODIFYING},
    "opensearch": {OpenSearchState.ACTIVE, OpenSearchState.PROCESSING},
    "redshift": {RedshiftState.AVAILABLE},
    "lambda": {LambdaState.ACTIVE},
    "elb": {ResourceState.ACTIVE},
    "sqs": {SQSQueueState.ACTIVE},
    "sns": {SNSTopicState.ACTIVE},
    "nat": {NATGatewayState.AVAILABLE},
    "public_ipv4": {VPCResourceState.AVAILABLE},
    "vpc_endpoint": {VPCResourceState.AVAILABLE},
    "transit_gateway": set(),  # AWS bills its attachments
    "transit_gateway_attachment": {VPCResourceState.AVAILABLE},
    "cloudwatchlogs": {CloudWatchLogsState.ACTIVE},
    "cloudwatch_metrics": {CloudWatchState.ACTIVE},
    "cloudwatch_alarm": {CloudWatchState.ACTIVE},
    "cloudwatch_dashboard": {CloudWatchState.ACTIVE},
    "cloudfront": {CloudFrontState.DEPLOYED},
    "cloudfront_disabled": set(),
    "kms": {KMSKeyState.ENABLED},
    "secretsmanager": {SecretsManagerState.ACTIVE},
    "apigateway": {APIGatewayState.ACTIVE, APIGatewayState.UPDATING},
    "bedrock": {BedrockState.ACTIVE},
    "sagemaker": {SageMakerState.IN_SERVICE, SageMakerState.UPDATING, SageMakerState.IN_PROGRESS},
    "athena_workgroup": {AthenaWorkgroupState.ACTIVE},
    "athena_capacity_reservation": {AthenaCapacityReservationState.ACTIVE},
    "glue_job": {GlueJobState.ACTIVE},
    "glue_crawler": {GlueCrawlerState.ACTIVE},
    "glue_catalog": {GlueCatalogState.ACTIVE},
}


@pytest.mark.parametrize(
    ("service", "substate"),
    [
        pytest.param(service, substate, id=f"{service}-{substate.name}")
        for service, (_, substates) in _CASES.items()
        for substate in substates
    ],
)
def test_billable_substates_by_resource_and_by_key(service: str, substate: Any) -> None:
    """Both call forms give the documented answer for every sub-state."""
    build, _ = _CASES[service]
    resource = build(substate)
    expected = substate in _BILLABLE[service]
    assert is_billable(resource=resource) is expected

    key = extract_billing_key(resource)
    if service in NO_KEY_ANSWER:
        with pytest.raises(ValueError, match="cannot determine"):
            is_billable(key=key)
    else:
        assert is_billable(key=key) is expected


@pytest.mark.parametrize("service", [name for name, states in _BILLABLE.items() if states])
def test_a_terminated_resource_never_bills(service: str) -> None:
    """A billable sub-state left behind on a dead resource must not keep billing."""
    build, _ = _CASES[service]
    resource = build(next(iter(_BILLABLE[service])))
    resource.state = ResourceState.TERMINATED
    assert not is_billable(resource=resource)
    assert not is_billable(key=extract_billing_key(resource))


def test_no_key_is_not_billable() -> None:
    assert not is_billable()
    assert not is_billable(key=())
