"""Tests for the vendor-neutral FOCUS name and description helpers.

Covers ``curgen.focus_names``: the display-name resolver's per-resource-type
branches, the EC2/EBS ``Name`` tag path, the "no genuine name" path for
system-identifier-only resources, the ``ResourceName != ResourceId`` guard,
the conservative ARN fallback, and the ``ChargeDescription`` builder.

The per-type table is exercised against minimal valid model instances, and a
real ``FluxDirector`` run of ``full_lifecycle_test.yaml`` proves the resolver
works on the resources the simulation actually creates.
"""

from __future__ import annotations

import inspect
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import BaseModel

import curgen.models as models
from curgen.director import FluxDirector
from curgen.focus_names import (
    _NAME_FIELD_BY_TYPE,
    _NAME_TAG_TYPES,
    charge_description,
    resource_display_name,
)
from curgen.models import (
    APIGatewayResource,
    BedrockResource,
    CloudFrontDistributionResource,
    CloudWatchLogsResource,
    DynamoDBResource,
    EBSResource,
    EC2Resource,
    ECSClusterResource,
    ECSServiceResource,
    ECSTaskResource,
    EKSClusterResource,
    EKSNodeGroupResource,
    ElastiCacheResource,
    ELBResource,
    KMSKeyResource,
    LambdaResource,
    NATGatewayResource,
    OpenSearchResource,
    RDSResource,
    RedshiftResource,
    Resource,
    ResourceState,
    S3BucketResource,
    SecretsManagerResource,
    SNSTopicResource,
    SQSQueueResource,
)
from curgen.scenario import load_scenario

PROJECT_ROOT = Path(__file__).parent.parent
SCENARIO_PATH = PROJECT_ROOT / "scenarios" / "teaching" / "full_lifecycle_test.yaml"
T0 = datetime(2024, 1, 1, tzinfo=UTC)
ACCOUNT_ID = "123456789012"
REGION = "us-east-1"

#: Resource types that genuinely have no display name in the data model.
_NO_NAME_TYPES = frozenset({"data_transfer", "ecs_task", "kms", "natgateway"})

_AWS_USAGE_VOCABULARY = ("usage_type", "usagetype", "operation")


def _mk(cls: type[Resource], resource_id: str, **extra: object) -> Resource:
    """Build a minimal valid resource instance of ``cls``."""
    return cls(
        id=resource_id,
        account_id=ACCOUNT_ID,
        region=REGION,
        state=ResourceState.RUNNING,
        created_at=T0,
        **extra,
    )


def _arn(service: str, resource: str) -> str:
    return f"arn:aws:{service}:{REGION}:{ACCOUNT_ID}:{resource}"


#: Every Resource subclass, with the display name each should resolve to.
RESOURCE_CASES: list[tuple[Resource, str | None]] = [
    # EC2 and EBS use the Name tag, never the system ID.
    (
        _mk(
            EC2Resource,
            "i-0a1b2c3d4e5f",
            instance_type="m5.large",
            launch_time=T0,
            tags={"Name": "web-server"},
        ),
        "web-server",
    ),
    (
        _mk(
            EBSResource,
            "vol-0a1b2c3d4e5f",
            volume_type="gp3",
            size_gb=100,
            ebs_state="in-use",
            tags={"Name": "data-volume"},
        ),
        "data-volume",
    ),
    (
        _mk(
            DynamoDBResource,
            "fd7e81e2-34e3-7689-1087-39c0c8a74e44",
            table_name="orders",
            table_arn=_arn("dynamodb", "table/orders"),
        ),
        "orders",
    ),
    (
        _mk(
            LambdaResource,
            _arn("lambda", "function:processor"),
            function_name="processor",
            function_arn=_arn("lambda", "function:processor"),
            runtime="python3.12",
            memory_mb=512,
        ),
        "processor",
    ),
    (
        _mk(
            ELBResource,
            "elb-3942948e26b33838a",
            load_balancer_arn=_arn("elasticloadbalancing", "loadbalancer/app/web/abc"),
            load_balancer_name="web-lb",
            lb_type="application",
            scheme="internet-facing",
            dns_name="web-lb.us-east-1.elb.amazonaws.com",
        ),
        "web-lb",
    ),
    (
        _mk(
            EKSClusterResource,
            _arn("eks", "cluster/prod"),
            cluster_name="prod",
            cluster_arn=_arn("eks", "cluster/prod"),
            endpoint="https://example.eks.amazonaws.com",
            role_arn=_arn("iam", "role/eks-cluster"),
        ),
        "prod",
    ),
    (
        _mk(
            EKSNodeGroupResource,
            _arn("eks", "nodegroup/prod/workers/abc"),
            nodegroup_name="workers",
            nodegroup_arn=_arn("eks", "nodegroup/prod/workers/abc"),
            cluster_name="prod",
            node_role_arn=_arn("iam", "role/eks-node"),
        ),
        "workers",
    ),
    (
        _mk(
            ECSClusterResource,
            _arn("ecs", "cluster/apps"),
            cluster_name="apps",
            cluster_arn=_arn("ecs", "cluster/apps"),
        ),
        "apps",
    ),
    (
        _mk(
            ECSServiceResource,
            _arn("ecs", "service/apps/api"),
            service_name="api",
            service_arn=_arn("ecs", "service/apps/api"),
            cluster_arn=_arn("ecs", "cluster/apps"),
            task_definition="api:1",
        ),
        "api",
    ),
    # ECS task ARNs carry a generated task ID, so there is no display name.
    (
        _mk(
            ECSTaskResource,
            _arn("ecs", "task/apps/cfc385395c0064109bc68c5659806205"),
            task_arn=_arn("ecs", "task/apps/cfc385395c0064109bc68c5659806205"),
            task_definition_arn=_arn("ecs", "task-definition/api:1"),
            cluster_arn=_arn("ecs", "cluster/apps"),
        ),
        None,
    ),
    (
        _mk(
            OpenSearchResource,
            _arn("es", "domain/search"),
            domain_name="search",
            domain_arn=_arn("es", "domain/search"),
        ),
        "search",
    ),
    (
        _mk(
            ElastiCacheResource,
            _arn("elasticache", "cluster:cache-1"),
            cluster_id="cache-1",
            cluster_arn=_arn("elasticache", "cluster:cache-1"),
            engine="redis",
            node_type="cache.r5.large",
        ),
        "cache-1",
    ),
    (
        _mk(
            RedshiftResource,
            _arn("redshift", "cluster:warehouse"),
            cluster_identifier="warehouse",
            cluster_arn=_arn("redshift", "cluster:warehouse"),
            node_type="dc2.large",
        ),
        "warehouse",
    ),
    (
        _mk(
            RDSResource,
            _arn("rds", "db:orders-db"),
            db_instance_identifier="orders-db",
            db_instance_arn=_arn("rds", "db:orders-db"),
            db_instance_class="db.m5.large",
            engine="postgres",
        ),
        "orders-db",
    ),
    (
        _mk(
            S3BucketResource,
            "arn:aws:s3:::named-bucket",
            bucket_name="named-bucket",
            bucket_arn="arn:aws:s3:::named-bucket",
        ),
        "named-bucket",
    ),
    (
        _mk(
            SQSQueueResource,
            _arn("sqs", "jobs"),
            queue_name="jobs",
            queue_arn=_arn("sqs", "jobs"),
            queue_url="https://sqs.us-east-1.amazonaws.com/123456789012/jobs",
        ),
        "jobs",
    ),
    (
        _mk(
            SNSTopicResource,
            _arn("sns", "alerts"),
            topic_name="alerts",
            topic_arn=_arn("sns", "alerts"),
        ),
        "alerts",
    ),
    # NAT Gateway IDs are system-generated; there is no display name.
    (
        _mk(
            NATGatewayResource,
            "nat-0a1b2c3d4e5f",
            nat_gateway_id="nat-0a1b2c3d4e5f",
            nat_gateway_arn=_arn("ec2", "natgateway/nat-0a1b2c3d4e5f"),
            vpc_id="vpc-0123",
            subnet_id="subnet-0123",
        ),
        None,
    ),
    (
        _mk(
            CloudWatchLogsResource,
            _arn("logs", "log-group:/aws/lambda/app"),
            log_group_name="/aws/lambda/app",
            log_group_arn=_arn("logs", "log-group:/aws/lambda/app"),
        ),
        "/aws/lambda/app",
    ),
    # KMS key IDs are system-generated; an alias is not treated as a name.
    (
        _mk(
            KMSKeyResource,
            "1234abcd-12ab-34cd-56ef-1234567890ab",
            key_id="1234abcd-12ab-34cd-56ef-1234567890ab",
            key_arn=_arn("kms", "key/1234abcd-12ab-34cd-56ef-1234567890ab"),
            alias="alias/app",
        ),
        None,
    ),
    (
        _mk(
            APIGatewayResource,
            "a1b2c3d4e5",
            api_id="a1b2c3d4e5",
            api_arn=_arn("apigateway", "restapis/a1b2c3d4e5"),
            api_name="public-api",
        ),
        "public-api",
    ),
    (
        _mk(
            CloudFrontDistributionResource,
            "E1ABCDEF234567",
            distribution_id="E1ABCDEF234567",
            distribution_arn=_arn("cloudfront", "distribution/E1ABCDEF234567"),
            domain_name="d111111abcdef8.cloudfront.net",
            origin_domain="origin.example.com",
        ),
        "d111111abcdef8.cloudfront.net",
    ),
    (
        _mk(
            SecretsManagerResource,
            "secret-abc",
            secret_id="secret-abc",
            secret_arn=_arn("secretsmanager", "secret:db-password-AbCdEf"),
            secret_name="db-password",
        ),
        "db-password",
    ),
    (
        _mk(
            BedrockResource,
            _arn("bedrock", "endpoint/chat-app"),
            endpoint_name="chat-app",
            endpoint_arn=_arn("bedrock", "endpoint/chat-app"),
        ),
        "chat-app",
    ),
]


@pytest.fixture(scope="module")
def lifecycle_resources(tmp_path_factory: pytest.TempPathFactory) -> list[Resource]:
    """Run ``full_lifecycle_test.yaml`` and return the resources it created."""
    output_dir = tmp_path_factory.mktemp("focus_names_lifecycle")
    scenario = load_scenario(str(SCENARIO_PATH))
    director = FluxDirector(scenario=scenario, output_dir=output_dir)
    director.run()
    return list(director.world.resources.values())


def _model_resource_types() -> set[str]:
    """Collect ``resource_type`` defaults for every concrete Resource model."""
    types: set[str] = set()
    for name, obj in vars(models).items():
        if not name.endswith("Resource") or obj is models.Resource:
            continue
        if not inspect.isclass(obj) or not issubclass(obj, BaseModel):
            continue
        types.add(str(obj.model_fields["resource_type"].default))
    return types


def test_display_name_sources_cover_every_resource_type() -> None:
    """Every model resource type has an explicit name/no-name decision."""
    assert set(_NAME_FIELD_BY_TYPE) | _NAME_TAG_TYPES | _NO_NAME_TYPES == _model_resource_types()


@pytest.mark.parametrize(
    ("resource", "expected"),
    RESOURCE_CASES,
    ids=lambda case: case.resource_type if isinstance(case, Resource) else str(case),
)
def test_resource_display_name_per_resource_type(resource: Resource, expected: str | None) -> None:
    """Each resource class resolves to its field name, tag name, or ``None``."""
    result = resource_display_name(
        resource=resource,
        resource_id=resource.id,
        resource_type=resource.resource_type,
        tags=resource.tags,
    )
    assert result == expected
    if result is not None:
        assert result
        assert result != resource.id
        assert not result.lower().startswith("arn:")


@pytest.mark.parametrize(
    "resource",
    [case[0] for case in RESOURCE_CASES],
    ids=lambda resource: resource.resource_type,
)
def test_minimal_instances_never_duplicate_the_id(resource: Resource) -> None:
    """The duplicate guard holds even for every minimal model instance."""
    result = resource_display_name(
        resource=resource,
        resource_id=resource.id,
        resource_type=resource.resource_type,
        tags={},
    )
    assert result is None or result != resource.id


def test_ec2_name_tag() -> None:
    """EC2 uses the ``Name`` tag when present."""
    instance = _mk(
        EC2Resource,
        "i-0123456789abcdef0",
        instance_type="t3.micro",
        launch_time=T0,
        tags={"Name": "api-server"},
    )
    assert (
        resource_display_name(
            resource=instance,
            resource_id=instance.id,
            resource_type=instance.resource_type,
            tags=instance.tags,
        )
        == "api-server"
    )


def test_ec2_without_name_tag_returns_none() -> None:
    """EC2 without a ``Name`` tag has no display name; the ID is not reused."""
    instance = _mk(
        EC2Resource,
        "i-0123456789abcdef0",
        instance_type="t3.micro",
        launch_time=T0,
        tags={"Environment": "production"},
    )
    result = resource_display_name(
        resource=instance,
        resource_id=instance.id,
        resource_type=instance.resource_type,
        tags=instance.tags,
    )
    assert result is None
    assert result != instance.id


def test_ebs_without_name_tag_returns_none() -> None:
    """EBS follows the same ``Name``-tag-only rule as EC2."""
    volume = _mk(
        EBSResource,
        "vol-0123456789abcdef0",
        volume_type="gp3",
        size_gb=100,
        ebs_state="in-use",
    )
    assert (
        resource_display_name(
            resource=volume,
            resource_id=volume.id,
            resource_type=volume.resource_type,
            tags={},
        )
        is None
    )


def test_explicit_tag_mapping_wins_over_model_tags() -> None:
    """The supplied interval tags are authoritative for the ``Name`` tag."""
    instance = _mk(
        EC2Resource,
        "i-0123456789abcdef0",
        instance_type="t3.micro",
        launch_time=T0,
        tags={"Name": "model-tag-name"},
    )
    assert (
        resource_display_name(
            resource=instance,
            resource_id=instance.id,
            resource_type=instance.resource_type,
            tags={"Name": "interval-tag-name"},
        )
        == "interval-tag-name"
    )


def test_name_equal_to_id_is_rejected() -> None:
    """A field value identical to ``ResourceId`` is not a display name."""
    table = _mk(
        DynamoDBResource,
        "same-name",
        table_name="same-name",
        table_arn=_arn("dynamodb", "table/same-name"),
    )
    assert (
        resource_display_name(
            resource=table,
            resource_id=table.id,
            resource_type=table.resource_type,
            tags={},
        )
        is None
    )


def test_unknown_type_and_system_id_return_none() -> None:
    """A bare system identifier for an unknown type yields no name."""
    resource = Resource(
        id="i-0123456789abcdef0",
        resource_type="widget",
        account_id=ACCOUNT_ID,
        region=REGION,
        state=ResourceState.RUNNING,
        created_at=T0,
    )
    assert (
        resource_display_name(
            resource=resource,
            resource_id=resource.id,
            resource_type=resource.resource_type,
            tags={},
        )
        is None
    )
    assert (
        resource_display_name(
            resource=None,
            resource_id="i-0123456789abcdef0",
            resource_type="ec2",
            tags={},
        )
        is None
    )


@pytest.mark.parametrize(
    ("resource_type", "resource_id", "expected"),
    [
        ("s3", "arn:aws:s3:::fallback-bucket", "fallback-bucket"),
        ("s3", "arn:aws:s3:::fallback-bucket/path/to/object", "fallback-bucket"),
        ("sqs", _arn("sqs", "fallback-queue"), "fallback-queue"),
        ("sns", _arn("sns", "fallback-topic"), "fallback-topic"),
        ("dynamodb", _arn("dynamodb", "table/fallback-table"), "fallback-table"),
        ("lambda", _arn("lambda", "function:fallback-function:7"), "fallback-function"),
        ("cloudwatchlogs", _arn("logs", "log-group:/aws/app"), "/aws/app"),
        # No confident derivation: system IDs, bare names, and unsupported ARNs.
        ("s3", "bare-bucket-name", None),
        ("ec2", "i-0123456789abcdef0", None),
        ("ecs_task", _arn("ecs", "task/apps/cfc385395c0064109bc68c5659806205"), None),
        ("kms", _arn("kms", "key/1234abcd"), None),
        ("apigateway", _arn("apigateway", "restapis/a1b2c3d4e5"), None),
    ],
)
def test_arn_fallback_is_conservative(
    resource_type: str, resource_id: str, expected: str | None
) -> None:
    """Only ARNs whose final component is a real name fall back to a value."""
    result = resource_display_name(
        resource=None,
        resource_id=resource_id,
        resource_type=resource_type,
        tags={},
    )
    assert result == expected
    if result is not None:
        assert result != resource_id
        assert not result.lower().startswith("arn:")


def test_lifecycle_run_resolves_names_without_duplicating_ids(
    lifecycle_resources: list[Resource],
) -> None:
    """A real scenario run resolves every genuine name and nothing else."""
    resolved: dict[str, set[str]] = {}
    for resource in lifecycle_resources:
        result = resource_display_name(
            resource=resource,
            resource_id=resource.id,
            resource_type=resource.resource_type,
            tags=resource.tags,
        )
        if result is not None:
            assert result
            assert result != resource.id
            resolved.setdefault(resource.resource_type, set()).add(result)

    assert resolved.keys() == {
        "dynamodb",
        "eks_cluster",
        "eks_nodegroup",
        "elasticache",
        "elb",
        "ecs_cluster",
        "ecs_service",
        "lambda",
        "opensearch",
    }
    # The scenario's EC2/EBS resources carry no Name tag, and ECS tasks have
    # only generated IDs, so those families must stay unnamed.
    unnamed_types = {resource.resource_type for resource in lifecycle_resources}
    assert {"ec2", "ebs", "ecs_task"} <= unnamed_types


def test_lifecycle_run_named_resources_match_model_fields(
    lifecycle_resources: list[Resource],
) -> None:
    """Resolved names equal the underlying user-assigned model fields."""
    for resource in lifecycle_resources:
        field_name = _NAME_FIELD_BY_TYPE.get(resource.resource_type)
        if field_name is None:
            continue
        result = resource_display_name(
            resource=resource,
            resource_id=resource.id,
            resource_type=resource.resource_type,
            tags=resource.tags,
        )
        expected = getattr(resource, field_name)
        assert result == expected
        assert result != resource.id


def test_charge_description_is_a_region_qualified_summary() -> None:
    """The description is non-empty, includes the region, and avoids CUR words."""
    description = charge_description(
        service_name="Amazon Elastic Compute Cloud",
        meter="Compute Usage",
        region_name="US East (N. Virginia)",
    )
    assert description == ("Amazon Elastic Compute Cloud Compute Usage in US East (N. Virginia)")
    assert description.strip()
    lowered = description.lower()
    for vocabulary in _AWS_USAGE_VOCABULARY:
        assert vocabulary not in lowered


def test_charge_description_names_the_resource_when_present() -> None:
    """A display name produces a resource-specific description."""
    description = charge_description(
        service_name="Amazon Simple Storage Service",
        meter="Storage Usage",
        region_name="US West (Oregon)",
        resource_name="named-bucket",
    )
    assert "named-bucket" in description
    assert "US West (Oregon)" in description
    assert description.strip()
    lowered = description.lower()
    for vocabulary in _AWS_USAGE_VOCABULARY:
        assert vocabulary not in lowered


@pytest.mark.parametrize(
    ("service_name", "meter", "region_name", "resource_name"),
    [
        ("", "", "", None),
        ("  ", "  ", "  ", "  "),
        ("Amazon", "", "US East (N. Virginia)", None),
    ],
)
def test_charge_description_always_returns_non_empty_text(
    service_name: str, meter: str, region_name: str, resource_name: str | None
) -> None:
    """Empty inputs degrade to safe defaults instead of an empty string."""
    description = charge_description(
        service_name=service_name,
        meter=meter,
        region_name=region_name,
        resource_name=resource_name,
    )
    assert description.strip()
    lowered = description.lower()
    for vocabulary in _AWS_USAGE_VOCABULARY:
        assert vocabulary not in lowered
