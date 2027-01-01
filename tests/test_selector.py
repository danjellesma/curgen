"""Selector strings pick exactly the resources they describe.

The selector vocabulary is covered by one table (`KEY_CASES`) that must name every
key in ``VALID_SELECTOR_KEYS``, so a key cannot be added without saying which
resource types it applies to and what it matches.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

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
    CapacityReservationResource,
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
    DynamoDBTableClass,
    EBSResource,
    EBSSnapshotResource,
    EBSSnapshotTier,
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
    GlueExecutionClass,
    GlueJobResource,
    GlueJobState,
    KMSKeyResource,
    KMSKeyState,
    LambdaResource,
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
    SageMakerJobResource,
    SageMakerNotebookResource,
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
)
from curgen.selector import (
    VALID_SELECTOR_KEYS,
    select_resources,
    selector_applies_to,
    validate_selector_string,
)
from curgen.world import WorldState
from tests.service_helpers import make_director

_NOW = datetime(2024, 1, 1)
_NON_STRING_FIELDS: dict[str, Any] = {
    "state": ResourceState.ACTIVE,
    "created_at": _NOW,
    "launch_time": _NOW,
    "volume_type": "gp3",
    "size_gb": 100,
    "ebs_state": EBSState.AVAILABLE,
    "stored_size_gb": 100,
    "full_size_gb": 100,
    "memory_mb": 128,
    "instance_count": 1,
    "duration_hours": 1,
    "engine": "aurora-mysql",
    "instance_role": "reader",
}


def make(cls: type[Resource], rid: str, **fields: Any) -> Resource:
    """Build a resource, filling the required fields a test does not care about."""
    values: dict[str, Any] = {
        name: _NON_STRING_FIELDS.get(name, f"placeholder-{name}")
        for name, field in cls.model_fields.items()
        if field.is_required()
    }
    return cls(**{**values, "id": rid, **fields})


def world_of(*resources: Resource) -> WorldState:
    """A world holding exactly these resources."""
    world = WorldState(seed=42)
    for resource in resources:
        world.add_resource(resource)
    return world


def selected(world: WorldState, selector: str | None, count: int = 100) -> list[str]:
    """IDs picked by a selector, in the order they were returned."""
    return [r.id for r in select_resources(world, selector, count)]


def _ecs_arn(cluster: str) -> str:
    return f"arn:aws:ecs:us-east-1:123456789012:cluster/{cluster}"


# (selector key, resource type, model field, (value, selector text), (value, selector text)).
# The two values are both legal for the field; each must select its own resource only.
_Side = tuple[Any, str]
KEY_CASES: list[tuple[str, type[Resource], str, _Side, _Side]] = []


def _case(key: str, cls: type[Resource], a: Any, b: Any, field: str | None = None) -> None:
    """Add a row whose selector text is the field's value as a scenario writes it."""

    def side(value: Any) -> _Side:
        raw = getattr(value, "value", value)
        return value, str(raw).lower() if raw is None or isinstance(raw, bool) else str(raw)

    KEY_CASES.append((key, cls, field or key, side(a), side(b)))


_case("instance_type", EC2Resource, "t3.micro", "t3.micro.x")
_case("operating_system", EC2Resource, "Linux", "Windows")
_case("tenancy", EC2Resource, "Shared", "Dedicated")
_case("instance_type", CapacityReservationResource, "t3.micro", "t3.micro.x")
_case("operating_system", CapacityReservationResource, "Linux", "Windows")
_case("capacity_reservation_id", CapacityReservationResource, "cr-1", "cr-2")
_case("purchase_option", EC2Resource, "on-demand", "spot")
_case("state", EC2Resource, ResourceState.RUNNING, ResourceState.STOPPED)
_case("state", ELBResource, ResourceState.ACTIVE, ResourceState.PROVISIONING)
_case("lb_type", ELBResource, "application", "network")
_case("scheme", ELBResource, "internal", "internet-facing")
_case("volume_type", EBSResource, "gp2", "gp3")
_case("ebs_state", EBSResource, EBSState.IN_USE, EBSState.AVAILABLE)
_case("snapshot_id", EBSSnapshotResource, "snap-1", "snap-12")
_case("source_volume_id", EBSSnapshotResource, "vol-1", "vol-12")
_case("source_volume_name", EBSSnapshotResource, "db", None)
_case("source_volume_deleted", EBSSnapshotResource, True, False)
_case("storage_tier", EBSSnapshotResource, *EBSSnapshotTier)
_case("runtime", LambdaResource, "python3.12", "nodejs20.x")
_case("memory_mb", LambdaResource, 128, 1280)
_case("function_name", LambdaResource, "resize", "resize-large")
_case("billing_mode", DynamoDBResource, *DynamoDBBillingMode)
_case("table_class", DynamoDBResource, *DynamoDBTableClass)
_case("table_name", DynamoDBResource, "orders", "orders-archive")
_case("cluster_name", EKSClusterResource, "prod", "prod-east")
_case("cluster_name", EKSNodeGroupResource, "prod", "prod-east")
_case("cluster_name", ECSClusterResource, "prod", "prod-east")
_case("kubernetes_version", EKSClusterResource, "1.29", "1.30")
_case("nodegroup_name", EKSNodeGroupResource, "general", "general-gpu")
_case("ami_type", EKSNodeGroupResource, "AL2_x86_64", "AL2_ARM_64")
_case("service_name", ECSServiceResource, "web", "web-admin")
_case("launch_type", ECSServiceResource, ECSLaunchType.EC2, ECSLaunchType.FARGATE)
_case("launch_type", ECSTaskResource, ECSLaunchType.FARGATE, ECSLaunchType.FARGATE_SPOT)
_case("task_definition", ECSServiceResource, "web:1", "web:10")
_case("task_definition", ECSTaskResource, "web:1", "web:10", field="task_definition_arn")
_case("ecs_state", ECSClusterResource, ECSClusterState.ACTIVE, ECSClusterState.INACTIVE)
_case(
    "ecs_state",
    ECSServiceResource,
    ECSServiceState.ACTIVE,
    ECSServiceState.DRAINING,
    field="ecs_service_state",
)
_case(
    "ecs_state", ECSTaskResource, ECSTaskState.RUNNING, ECSTaskState.STOPPED, field="ecs_task_state"
)
_case("eks_state", EKSClusterResource, EKSClusterState.ACTIVE, EKSClusterState.UPDATING)
_case(
    "eks_state",
    EKSNodeGroupResource,
    EKSNodeGroupState.ACTIVE,
    EKSNodeGroupState.DEGRADED,
    field="nodegroup_state",
)
_case("domain_name", OpenSearchResource, "logs", "logs-dev")
_case("engine_version", OpenSearchResource, "OpenSearch_2.11", "OpenSearch_2.1")
_case("opensearch_state", OpenSearchResource, OpenSearchState.ACTIVE, OpenSearchState.PROCESSING)
_case("cluster_identifier", RedshiftResource, "dw", "dw-dev")
_case("node_type", RedshiftResource, "ra3.xlplus", "ra3.4xlarge")
_case("redshift_state", RedshiftResource, RedshiftState.AVAILABLE, RedshiftState.PAUSED)
_case("db_instance_identifier", RDSResource, "orders", "orders-replica")
_case("db_instance_class", RDSResource, "db.t3.micro", "db.m5.large")
_case("engine", RDSResource, "postgres", "mysql")
_case("storage_type", RDSResource, "gp2", "gp3")
_case("multi_az", RDSResource, True, False)
_case("rds_state", RDSResource, RDSState.AVAILABLE, RDSState.STOPPED)
_case("db_cluster_identifier", AuroraClusterResource, "orders", "orders-dev")
_case("engine", AuroraClusterResource, "aurora-mysql", "aurora-postgresql")
_case("storage_type", AuroraClusterResource, "aurora", "aurora-iopt1")
_case(
    "aurora_state", AuroraClusterResource, AuroraClusterState.AVAILABLE, AuroraClusterState.STOPPED
)
_case("db_cluster_identifier", AuroraInstanceResource, "orders", "orders-dev")
_case("db_instance_identifier", AuroraInstanceResource, "orders-1", "orders-10")
_case("db_instance_class", AuroraInstanceResource, "db.r6g.large", "db.r6g.xlarge")
_case("engine", AuroraInstanceResource, "aurora-mysql", "aurora-postgresql")
_case("storage_type", AuroraInstanceResource, "aurora", "aurora-iopt1")
_case("instance_role", AuroraInstanceResource, "reader", "writer")
_case(
    "aurora_state",
    AuroraInstanceResource,
    AuroraInstanceState.AVAILABLE,
    AuroraInstanceState.DELETING,
)
_case("queue_name", SQSQueueResource, "jobs", "jobs-dlq")
_case("fifo_queue", SQSQueueResource, True, False)
_case("sqs_state", SQSQueueResource, SQSQueueState.ACTIVE, SQSQueueState.CREATING)
_case("topic_name", SNSTopicResource, "alerts", "alerts-dev")
_case("fifo_topic", SNSTopicResource, True, False)
_case("sns_state", SNSTopicResource, SNSTopicState.ACTIVE, SNSTopicState.CREATING)
_case("nat_gateway_id", NATGatewayResource, "nat-1", "nat-11")
_case("vpc_id", NATGatewayResource, "vpc-1", "vpc-11")
_case("subnet_id", NATGatewayResource, "subnet-1", "subnet-11")
_case("vpc_id", VPCEndpointResource, "vpc-1", "vpc-11")
_case("vpc_id", TransitGatewayAttachmentResource, "vpc-1", "vpc-11")
_case("address_status", PublicIPv4AddressResource, "in_use", "idle")
_case("endpoint_service", VPCEndpointResource, "com.a", "com.ab")
for _cls in (TransitGatewayResource, TransitGatewayAttachmentResource):
    _case("transit_gateway_id", _cls, "tgw-1", "tgw-11")
    _case("transit_gateway_name", _cls, "core", "core-dev")
_case("connectivity_type", NATGatewayResource, "public", "private")
_case("nat_state", NATGatewayResource, NATGatewayState.AVAILABLE, NATGatewayState.PENDING)
_case("bucket_name", S3BucketResource, "assets", "assets-dev")
_case("storage_class", S3BucketResource, S3StorageClass.STANDARD, S3StorageClass.STANDARD_IA)
_case("versioning_enabled", S3BucketResource, True, False)
_case("s3_state", S3BucketResource, S3BucketState.ACTIVE, S3BucketState.CREATING)
_case("log_group_name", CloudWatchLogsResource, "/app", "/app/web")
_case("retention_days", CloudWatchLogsResource, None, 30)
_case(
    "logs_state", CloudWatchLogsResource, CloudWatchLogsState.ACTIVE, CloudWatchLogsState.CREATING
)
_case("metric_namespace", CloudWatchMetricGroupResource, "Shop/Api", "Shop/Api2")
_case("monthly_requests", CloudWatchMetricGroupResource, 1000, 10000)
_case("alarm_name", CloudWatchAlarmResource, "errors", "errors-high")
_case("alarm_type", CloudWatchAlarmResource, "standard", "composite")
_case("dashboard_name", CloudWatchDashboardResource, "ops", "ops-eu")
for _cls in (CloudWatchMetricGroupResource, CloudWatchAlarmResource, CloudWatchDashboardResource):
    _case("cloudwatch_state", _cls, CloudWatchState.ACTIVE, CloudWatchState.CREATING)
_case("distribution_id", CloudFrontDistributionResource, "E1", "E11")
_case("origin_domain", CloudFrontDistributionResource, "a.example.com", "b.example.com")
_case("price_class", CloudFrontDistributionResource, "PriceClass_100", "PriceClass_All")
_case("enabled", CloudFrontDistributionResource, True, False)
_case(
    "cloudfront_state",
    CloudFrontDistributionResource,
    CloudFrontState.DEPLOYED,
    CloudFrontState.DISABLED,
)
_case("key_id", KMSKeyResource, "k-1", "k-11")
_case("alias", KMSKeyResource, None, "alias/app")
_case("key_spec", KMSKeyResource, "SYMMETRIC_DEFAULT", "RSA_2048")
_case("key_usage", KMSKeyResource, "ENCRYPT_DECRYPT", "SIGN_VERIFY")
_case("kms_state", KMSKeyResource, KMSKeyState.ENABLED, KMSKeyState.DISABLED)
_case("monthly_requests", KMSKeyResource, 1000, 10000)
_case("monthly_requests", APIGatewayResource, 1000, 10000)
_case("api_id", APIGatewayResource, "a1", "a11")
_case("api_name", APIGatewayResource, "public", "public-v2")
_case("api_type", APIGatewayResource, "REST", "HTTP")
_case("endpoint_type", APIGatewayResource, "REGIONAL", "EDGE")
_case("api_state", APIGatewayResource, APIGatewayState.ACTIVE, APIGatewayState.UPDATING)
_case("secret_name", SecretsManagerResource, "db", "db-dev")
_case("rotation_enabled", SecretsManagerResource, True, False)
_case("kms_key_id", SecretsManagerResource, None, "k-1")
_case(
    "secrets_state",
    SecretsManagerResource,
    SecretsManagerState.ACTIVE,
    SecretsManagerState.CREATING,
)
_case("endpoint_name", BedrockResource, "chat", "chat-dev")
_case("model_id", BedrockResource, "model-a", "model-b")
_case("provider", BedrockResource, "amazon", "meta")
_case("tier", BedrockResource, "standard", "priority")
_case("bedrock_state", BedrockResource, BedrockState.ACTIVE, BedrockState.CREATING)
_case("endpoint_name", SageMakerEndpointResource, "ep-a", "ep-b")
_case("notebook_name", SageMakerNotebookResource, "nb-a", "nb-b")
_case("job_name", SageMakerJobResource, "job-a", "job-b")
_case("job_type", SageMakerJobResource, "training", "transform")
for _sagemaker in (SageMakerEndpointResource, SageMakerNotebookResource, SageMakerJobResource):
    _case("instance_type", _sagemaker, "ml.m5.xlarge", "ml.g5.xlarge")
    _case("sagemaker_state", _sagemaker, SageMakerState.IN_SERVICE, SageMakerState.STOPPED)
_case("workgroup_name", AthenaWorkgroupResource, "ad-hoc", "ad-hoc-2")
_case(
    "workgroup_state",
    AthenaWorkgroupResource,
    AthenaWorkgroupState.ACTIVE,
    AthenaWorkgroupState.CREATING,
)
_case("reservation_name", AthenaCapacityReservationResource, "bi", "bi-2")
_case(
    "reservation_state",
    AthenaCapacityReservationResource,
    AthenaCapacityReservationState.ACTIVE,
    AthenaCapacityReservationState.CREATING,
)
_case("dpus", AthenaCapacityReservationResource, 4, 40)
_case("dpus", GlueJobResource, 10, 100)
_case("dpus", GlueCrawlerResource, 2, 20)
_case("job_name", GlueJobResource, "nightly", "nightly-2")
_case("job_state", GlueJobResource, GlueJobState.ACTIVE, GlueJobState.CREATING)
_case(
    "execution_class",
    GlueJobResource,
    GlueExecutionClass.FLEX,
    GlueExecutionClass.STANDARD,
)
_case("crawler_name", GlueCrawlerResource, "lake", "lake-2")
_case("crawler_state", GlueCrawlerResource, GlueCrawlerState.ACTIVE, GlueCrawlerState.CREATING)
_case("catalog_state", GlueCatalogResource, GlueCatalogState.ACTIVE, GlueCatalogState.CREATING)
_case("tenancy", CapacityReservationResource, "Shared", "Dedicated")
_case("instance_type", OpenSearchResource, "m5.large.search", "r5.large.search")
_case("engine_version", RDSResource, "8.0", "8.0.36")
_case("engine", ElastiCacheResource, "redis", "memcached")
_case("engine_version", ElastiCacheResource, "7.0", "7.1")
_case("node_type", ElastiCacheResource, "cache.t3.micro", "cache.m5.large")
_case("domain_name", CloudFrontDistributionResource, "a.cloudfront.net", "b.cloudfront.net")
_case("monthly_requests", CloudFrontDistributionResource, 1000, 10000)
_case("monthly_requests", SQSQueueResource, 1000, 10000)
_case("monthly_requests", GlueCatalogResource, 1000, 10000)
_case("kms_key_id", CloudWatchLogsResource, None, "k-1")
# ECS services and tasks hold the cluster's ARN rather than its name.
KEY_CASES += [
    ("cluster_name", cls, "cluster_arn", (_ecs_arn("prod"), "prod"), (_ecs_arn("dev"), "dev"))
    for cls in (ECSServiceResource, ECSTaskResource)
]


def test_every_key_and_resource_type_has_a_case() -> None:
    """Each service a key applies to needs a row, so none can be advertised but never match.

    ``state`` and ``resource_type`` apply to every service: the first has two rows and the
    second, which compares types rather than a field, its own test.
    """
    shared = {"state", "resource_type"}
    applicable = {
        (key, cls)
        for key in VALID_SELECTOR_KEYS - shared
        for cls in Resource.__subclasses__()
        if selector_applies_to(key, cls)
    }
    assert {(case[0], case[1]) for case in KEY_CASES if case[0] not in shared} == applicable
    assert {key for key, _cls in applicable} == VALID_SELECTOR_KEYS - shared


@pytest.mark.parametrize(
    ("key", "cls", "field", "first", "second"),
    KEY_CASES,
    ids=[f"{case[0]}-{case[1].__name__}" for case in KEY_CASES],
)
def test_key_selects_only_its_own_value_and_type(
    key: str, cls: type[Resource], field: str, first: _Side, second: _Side
) -> None:
    other_type = EBSResource if cls in (EC2Resource, CapacityReservationResource) else EC2Resource
    world = world_of(
        make(cls, "first", **{field: first[0]}),
        make(cls, "second", **{field: second[0]}),
        make(other_type, "other-type", state=ResourceState.PENDING),
    )

    assert selected(world, f"{key}={first[1]}") == ["first"]
    assert selected(world, f"{key}={second[1]}") == ["second"]


def test_scripted_delete_by_elasticache_engine_takes_effect(tmp_path: Path) -> None:
    """The scripted path end to end: this selector used to match nothing."""
    events = [
        {"hour": 0, "action": "create_elasticache_clusters", "engine": engine}
        for engine in ("redis", "memcached")
    ]
    events.append({"hour": 5, "action": "delete_elasticache_clusters", "selector": "engine=redis"})
    director = make_director(tmp_path, events, hours=8)
    director.run()

    assert director.zero_match_events == []
    states = {
        r.engine: r.elasticache_state
        for r in director.world.get_all_resources()
        if isinstance(r, ElastiCacheResource)
    }
    assert states["memcached"] == ElastiCacheState.AVAILABLE
    assert states["redis"] != ElastiCacheState.AVAILABLE


def test_resource_type_selects_by_service() -> None:
    world = world_of(make(EC2Resource, "i-1"), make(DynamoDBResource, "t-1"))
    assert selected(world, "resource_type=ec2") == ["i-1"]
    assert selected(world, "resource_type=dynamodb") == ["t-1"]


@pytest.mark.parametrize("value", ["true", "True", "TRUE"])
def test_boolean_values_ignore_case(value: str) -> None:
    """YAML authors write either `true` or `True`; both mean the same thing."""
    world = world_of(
        make(RDSResource, "multi", multi_az=True), make(RDSResource, "single", multi_az=False)
    )
    assert selected(world, f"multi_az={value}") == ["multi"]


class TestTagSelector:
    @pytest.mark.parametrize(
        ("selector", "expected"),
        [
            ("tag:Env=prod", ["a"]),
            ("  tag:Env  =  prod  ", ["a"]),
            ("tag:Env=PROD", []),
            ("tag:env=prod", []),
            ("tag:Missing=prod", []),
            ("tag:aws:cloudformation:stack-name=web:v1", ["b"]),
            ("tag:Formula=a=b+c", ["b"]),
            # A tag may share its name with something that is not a selector key.
            ("tag:service=api", ["b"]),
        ],
    )
    def test_matches_exact_key_and_value(self, selector: str, expected: list[str]) -> None:
        world = world_of(
            make(EC2Resource, "a", tags={"Env": "prod"}),
            make(
                ELBResource,
                "b",
                tags={
                    "aws:cloudformation:stack-name": "web:v1",
                    "Formula": "a=b+c",
                    "service": "api",
                },
            ),
        )
        assert selected(world, selector) == expected


class TestSelection:
    def test_all_selects_every_live_resource_in_id_order(self) -> None:
        """Order must not depend on insertion order, or output would not be reproducible."""
        world = world_of(
            make(EC2Resource, "c"),
            make(ELBResource, "a"),
            make(EC2Resource, "dead", state=ResourceState.TERMINATED),
            make(EC2Resource, "b"),
        )
        for selector in (None, "all", "ALL"):
            assert selected(world, selector) == ["a", "b", "c"]
        assert selected(world, "state=terminated") == []
        assert selected(world, "all", count=2) == ["a", "b"]
        assert selected(world, "all", count=0) == []

    def test_compound_selector_requires_every_part(self) -> None:
        world = world_of(
            make(EC2Resource, "both", instance_type="t3.micro", tags={"Env": "prod"}),
            make(EC2Resource, "type-only", instance_type="t3.micro", tags={"Env": "dev"}),
            make(EC2Resource, "tag-only", instance_type="m5.large", tags={"Env": "prod"}),
        )
        assert selected(world, "instance_type=t3.micro, tag:Env=prod") == ["both"]


class TestInvalidSelectors:
    @pytest.mark.parametrize("selector", ["", "invalid", "state=running,oops"])
    def test_part_without_equals_is_rejected(self, selector: str) -> None:
        with pytest.raises(ValueError, match="Invalid selector format"):
            select_resources(WorldState(seed=42), selector, 1)
        with pytest.raises(ValueError, match="Invalid selector format"):
            validate_selector_string(selector)

    @pytest.mark.parametrize(
        ("selector", "suggestion"),
        [
            ("instance_typ=t3.micro", "instance_type"),
            ("state=running,volume_typ=gp3", "volume_type"),
            # The nearest spelling is `service_name`, but the author means the service.
            ("service=ec2", "resource_type"),
        ],
    )
    def test_unknown_key_is_rejected_with_a_suggestion(
        self, selector: str, suggestion: str
    ) -> None:
        """An unknown key raises even when no resource exists yet to compare with."""
        with pytest.raises(ValueError, match=f"Did you mean '{suggestion}'"):
            select_resources(WorldState(seed=42), selector, 1)
        with pytest.raises(ValueError, match=f"Did you mean '{suggestion}'"):
            validate_selector_string(selector)

    def test_unknown_key_without_a_near_match_has_no_suggestion(self) -> None:
        with pytest.raises(ValueError, match="Unknown selector key: 'zzzz'") as excinfo:
            validate_selector_string("zzzz=1")
        assert "Did you mean" not in str(excinfo.value)
