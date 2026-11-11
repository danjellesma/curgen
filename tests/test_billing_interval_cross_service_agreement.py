"""Cross-service agreement between is_billable(resource=...) and
is_billable(key=extract_billing_key(...)).

billing_interval.is_billable() answers the same question two ways: given a
live Resource, or given only the price-determining key tuple
extract_billing_key() derives from one. tests/test_billing_interval.py and
tests/test_billing_interval_properties.py cover each service's resource-based
rule and (for EBS) the specific bug that motivated this file. This module
instead sweeps one resource per service across every value of its
service-specific sub-state and asserts the two call conventions never
silently disagree.

Two services -- EBS and S3 -- cannot be answered from the key alone: their
billability rule depends on ebs_state / s3_state, and extract_billing_key()
does not include that sub-state in their key tuples (it is not itself a
price-determining, i.e. cost-affecting, attribute). Changing the key to carry it was
considered and rejected: EBS attach/detach flips ebs_state between AVAILABLE
and IN_USE (both billable) with no other price-determining attribute
changing, so adding it to the key would newly split CUR billing intervals on
every attach/detach -- verified against scenarios/teaching/ec2_ebs_lifecycle.yaml
(which exercises exactly this) by diffing CUR2Observer + GroundTruthObserver
output before/after. For these two, is_billable(key=...) raises ValueError
instead of silently returning a possibly-wrong boolean; this test asserts the
raise rather than a specific boolean.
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

T0 = datetime(2026, 1, 1)
ACCOUNT_ID = "111122223333"
REGION = "us-east-1"

# Services whose key genuinely cannot answer the billability question (see
# module docstring). is_billable(key=...) must raise for these rather than
# return a boolean.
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
}


def _agreement_cases() -> list[tuple[str, Resource]]:
    cases: list[tuple[str, Resource]] = []
    for service, (builder, substates) in _CASES.items():
        for substate in substates:
            cases.append((service, builder(substate)))
    return cases


_AGREEMENT_CASES = _agreement_cases()
_AGREEMENT_IDS = [
    f"{service}[{getattr(r, 'state', '?')}]-#{i}" for i, (service, r) in enumerate(_AGREEMENT_CASES)
]


@pytest.mark.parametrize(("service", "resource"), _AGREEMENT_CASES, ids=_AGREEMENT_IDS)
def test_is_billable_key_only_agrees_with_resource_dispatch(
    service: str, resource: Resource
) -> None:
    """is_billable(resource=r) and is_billable(key=extract_billing_key(r))
    must never silently disagree, for one resource per service swept across
    every value of its service-specific sub-state.

    EBS and S3 are the documented exception: their key cannot carry the
    sub-state their billability depends on, so the key-only call must raise
    instead of guessing (see module docstring).
    """
    by_resource = is_billable(resource=resource)
    key = extract_billing_key(resource)

    base_service = service.removesuffix("_disabled").removesuffix("_zero_running")
    if base_service in NO_KEY_ANSWER:
        with pytest.raises(ValueError):
            is_billable(key=key)
        return

    by_key = is_billable(key=key)
    assert by_resource == by_key, (
        f"{service}: is_billable(resource=...)={by_resource} but is_billable(key={key})={by_key}"
    )


#: The transient state each in-place update action passes through, per service.
#: AWS keeps billing throughout all of them.
_UPDATE_WINDOW_STATES: dict[str, Any] = {
    "dynamodb": ResourceState.UPDATING,  # update_table_capacity
    "eks_nodegroup": EKSNodeGroupState.UPDATING,  # scale_eks_nodegroup
    "elasticache": ElastiCacheState.MODIFYING,  # modify_elasticache_cluster
    "opensearch": OpenSearchState.PROCESSING,  # update_opensearch_domain
    "apigateway": APIGatewayState.UPDATING,  # update_api_gateway
}


@pytest.mark.parametrize(("service", "state"), list(_UPDATE_WINDOW_STATES.items()))
def test_update_window_keeps_billing(service: str, state: Any) -> None:
    """A resource mid-update is billable by both call forms.

    Treating the window as free cost a whole billed hour in CUR per update
    (updates fire on the hour, and CUR bills an hour by its state at that tick)
    and a spurious negative ``cost_delta`` in ground truth.
    """
    builder, _ = _CASES[service]
    resource = builder(state)
    assert is_billable(resource=resource)
    assert is_billable(key=extract_billing_key(resource))
