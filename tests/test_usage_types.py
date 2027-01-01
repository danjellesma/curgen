"""CUR 2.0 usage types: AWS's own spellings, and the region prefix each service uses."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from curgen.billing_interval import BillingInterval
from curgen.expansion import get_interval_cur_metadata
from curgen.models import S3StorageClass
from curgen.pricing import PricingLoader
from curgen.usage_types import (
    REGION_PREFIX,
    S3_STORAGE_USAGE,
    always_short,
    ebs_operation,
    elasticache_operation,
    elb_operation,
    rds_extended_support,
    rds_instance_class,
    rds_operation,
    region_name,
    regional,
    savings_plan_usage_type,
)

PROJECT_ROOT = Path(__file__).parent.parent
PRICING_PATH = PROJECT_ROOT / "pricing" / "aws_pricing.json"


def test_region_prefix_covers_every_priced_region() -> None:
    """Every region in the bundled pricing artifact has a prefix entry."""
    pricing = json.loads(PRICING_PATH.read_text(encoding="utf-8"))
    priced_regions = set(pricing["services"]["ec2"])
    assert priced_regions == set(REGION_PREFIX)


@pytest.mark.parametrize(
    ("region", "expected"),
    [
        ("us-east-1", "BoxUsage:m5.large"),
        ("us-west-2", "USW2-BoxUsage:m5.large"),
        ("eu-west-1", "EU-BoxUsage:m5.large"),
        ("eu-central-1", "EUC1-BoxUsage:m5.large"),
        ("ap-south-1", "APS3-BoxUsage:m5.large"),
        ("ap-southeast-1", "APS1-BoxUsage:m5.large"),
        ("af-south-1", "AFS1-BoxUsage:m5.large"),
        ("sa-east-1", "SAE1-BoxUsage:m5.large"),
        ("us-gov-west-1", "UGW1-BoxUsage:m5.large"),
    ],
)
def test_regional_prefixes_known_regions(region: str, expected: str) -> None:
    assert regional("BoxUsage:m5.large", region) == expected


def test_api_gateway_and_secrets_prefix_us_east_1() -> None:
    assert always_short("ApiGatewayRequest", "us-east-1") == "USE1-ApiGatewayRequest"
    assert always_short("DataScannedInTB", "us-east-1") == "USE1-DataScannedInTB"
    assert always_short("ETL-DPU-Hour", "us-east-1") == "USE1-ETL-DPU-Hour"
    assert always_short("AWSSecretsManager-Secrets", "eu-west-1") == "EU-AWSSecretsManager-Secrets"


@pytest.mark.parametrize(
    ("offering_type", "term", "payment_option", "region", "family", "expected"),
    [
        (
            "ComputeSavingsPlans",
            "1yr",
            "Partial Upfront",
            "us-east-1",
            "",
            "ComputeSP:1yrPartialUpfront",
        ),
        (
            "ComputeSavingsPlans",
            "3yr",
            "No Upfront",
            "us-east-2",
            "",
            "ComputeSP:3yrNoUpfront",
        ),
        (
            "ComputeSavingsPlans",
            "1yr",
            "All Upfront",
            "eu-west-1",
            "",
            "ComputeSP:1yrAllUpfront",
        ),
        (
            "EC2InstanceSavingsPlans",
            "1yr",
            "Partial Upfront",
            "us-east-2",
            "t3",
            "USE2-EC2SP:t3.1yrPartialUpfront",
        ),
        (
            "EC2InstanceSavingsPlans",
            "3yr",
            "No Upfront",
            "us-east-1",
            "m5",
            "EC2SP:m5.3yrNoUpfront",
        ),
        (
            "EC2InstanceSavingsPlans",
            "1yr",
            "All Upfront",
            "eu-west-1",
            "c5",
            "EU-EC2SP:c5.1yrAllUpfront",
        ),
    ],
)
def test_savings_plan_usage_types(
    offering_type: str,
    term: str,
    payment_option: str,
    region: str,
    family: str,
    expected: str,
) -> None:
    """Savings Plan usage types name offering, term and payment option, plus EC2 scope."""
    assert (
        savings_plan_usage_type(
            offering_type,
            term,
            payment_option,
            region=region,
            instance_type_family=family,
        )
        == expected
    )


def test_kms_uses_the_full_region_name() -> None:
    assert region_name("KMS-Keys", "us-east-1") == "us-east-1-KMS-Keys"
    assert region_name("KMS-Keys", "eu-west-1") == "eu-west-1-KMS-Keys"


def test_pricing_uses_the_region_prefix() -> None:
    """Representative services use the regional, short and full-name styles."""
    loader = PricingLoader()

    dynamodb = loader.price_dynamodb(
        billing_mode="PAY_PER_REQUEST", storage_gb=10.0, region="eu-west-1"
    )
    assert dynamodb[0].usage_type == "EU-ReadRequestUnits"

    kms = loader.price_kms(key_spec="SYMMETRIC_DEFAULT", monthly_requests=1000, region="eu-west-1")
    assert kms[0].usage_type == "eu-west-1-KMS-Keys"
    assert kms[1].usage_type == "eu-west-1-KMS-Requests"

    apigateway = loader.price_apigateway(api_type="REST", monthly_requests=1000, region="us-east-1")
    assert apigateway[0].usage_type == "USE1-ApiGatewayRequest"

    sqs = loader.price_sqs(fifo_queue=False, monthly_requests=1000, region="us-west-2")
    assert sqs[0].usage_type == "USW2-Requests-Tier1"

    sns = loader.price_sns(monthly_notifications=1000, region="eu-west-1")
    assert sns[0].usage_type == "EU-Requests-Tier1"

    elb = loader.price_elb(lb_type="application", region="us-west-2", lcu_hours=1.0)
    assert elb[0].usage_type == "USW2-LoadBalancerUsage"


def test_cloudfront_uses_the_edge_price_class_prefix() -> None:
    """CloudFront usage types carry the edge-geography prefix, not the region code."""
    loader = PricingLoader()
    items = loader.price_cloudfront(
        monthly_requests=1_000_000, data_transfer_gb=100.0, region="eu-west-1"
    )
    assert items[0].usage_type == "EU-Requests-Tier2-HTTPS"
    assert items[0].operation == "GET"
    assert items[1].usage_type == "EU-DataTransfer-Out-Bytes"
    assert items[1].operation == "GET"


def test_eks_nodegroup_bills_as_ec2_box_usage() -> None:
    """Node-group instances are EC2 BoxUsage, not an EKS-specific usage type."""
    loader = PricingLoader()
    items = loader.price_eks_nodegroup(
        instance_types=["m5.large"], desired_size=2, region="us-west-2"
    )
    assert [item.usage_type for item in items] == ["USW2-BoxUsage:m5.large"]
    assert items[0].operation == "RunInstances"


def test_rds_class_spelling_shortens_xlarge_except_the_kept_families() -> None:
    """AWS spells db.r6g.2xlarge as db.r6g.2xl but keeps legacy families in full."""
    assert rds_instance_class("db.r6g.2xlarge") == "db.r6g.2xl"
    assert rds_instance_class("db.m5.24xlarge") == "db.m5.24xl"
    assert rds_instance_class("db.t3.xlarge") == "db.t3.xl"
    assert rds_instance_class("db.m4.4xlarge") == "db.m4.4xlarge"
    assert rds_instance_class("db.r4.xlarge") == "db.r4.xlarge"
    assert rds_instance_class("db.t4g.xlarge") == "db.t4g.xlarge"
    assert rds_instance_class("db.x2g.xlarge") == "db.x2g.xlarge"
    assert rds_instance_class("db.x1e.xlarge") == "db.x1e.xlarge"
    assert rds_instance_class("db.x1e.2xlarge") == "db.x1e.2xl"


def test_rds_operations_are_keyed_by_engine() -> None:
    """RDS instance hours carry the engine's CreateDBInstance operation code."""
    assert rds_operation("mysql") == "CreateDBInstance:0002"
    assert rds_operation("postgres") == "CreateDBInstance:0014"
    assert rds_operation("mariadb") == "CreateDBInstance:0018"
    assert rds_operation("sqlserver-ee") == "CreateDBInstance:0015"
    assert rds_operation("oracle-ee") == "CreateDBInstance:0005"
    assert rds_operation("aurora-mysql") == "CreateDBInstance:0016"
    assert rds_operation("aurora-postgresql") == "CreateDBInstance:0021"
    assert rds_operation("unknown") == "CreateDBInstance"


def test_operation_helpers_match_the_aws_offer() -> None:
    """ElastiCache, EBS and ELB operations follow AWS's published names."""
    assert elasticache_operation("memcached") == "CreateCacheCluster:0001"
    assert elasticache_operation("redis") == "CreateCacheCluster:0002"
    assert elasticache_operation("valkey") == "CreateCacheCluster:Valkey"
    assert ebs_operation("gp2") == "CreateVolume-Gp2"
    assert ebs_operation("gp3") == "CreateVolume-Gp3"
    assert ebs_operation("io1") == "CreateVolume-Io1"
    assert ebs_operation("io2") == "CreateVolume-Io2"
    assert ebs_operation("st1") == "CreateVolume-St1"
    assert ebs_operation("sc1") == "CreateVolume-Sc1"
    assert ebs_operation("standard") == "CreateVolume"
    assert elb_operation("application") == "LoadBalancing:Application"
    assert elb_operation("network") == "LoadBalancing:Network"
    assert elb_operation("gateway") == "LoadBalancing:Gateway"
    assert elb_operation("classic") == "LoadBalancing"


def test_eks_and_fargate_usage_types_prefix_us_east_1() -> None:
    """The us-east-1 price list spells EKS and Fargate usage types with USE1-."""
    loader = PricingLoader()
    assert [item.usage_type for item in loader.price_eks_cluster()] == [
        "USE1-AmazonEKS-Hours:perCluster"
    ]
    assert [item.usage_type for item in loader.price_ecs_fargate("256", "512")] == [
        "USE1-Fargate-vCPU-Hours:perCPU",
        "USE1-Fargate-GB-Hours",
    ]


def test_rds_usage_types_and_operations() -> None:
    """RDS usage types shorten xlarge and instance hours carry the engine operation."""
    loader = PricingLoader()
    items = loader.price_rds("postgres", "db.r6g.2xlarge", 100, "gp3", iops=3000)
    by_type = {item.usage_type.removeprefix("USE1-"): item for item in items}
    instance = by_type["InstanceUsage:db.r6g.2xl"]
    assert instance.operation == "CreateDBInstance:0014"
    assert by_type["RDS:GP3-Storage"].operation == "CreateDBInstance"
    assert by_type["RDS:GP3-PIOPS"].operation == "CreateDBInstance"
    assert by_type["RDS:ChargedBackupUsage"].operation == "Not Applicable"


def test_dynamodb_operations_and_storage_unit() -> None:
    """DynamoDB capacities, requests and storage carry distinct operations."""
    loader = PricingLoader()
    provisioned = loader.price_dynamodb("PROVISIONED", 10, 20, 20.0)
    assert [item.operation for item in provisioned] == [
        "CommittedThroughput",
        "CommittedThroughput",
        "StandardStorage",
    ]
    assert provisioned[2].unit == "GB-Mo"
    on_demand = loader.price_dynamodb("PAY_PER_REQUEST", 10, 20, 20.0)
    assert [item.operation for item in on_demand] == [
        "PayPerRequestThroughput",
        "PayPerRequestThroughput",
        "StandardStorage",
    ]


def test_elb_and_ebs_operations() -> None:
    assert [item.operation for item in PricingLoader().price_elb("network", lcu_hours=1)] == [
        "LoadBalancing:Network",
        "LoadBalancing:Network",
    ]
    assert [item.operation for item in PricingLoader().price_elb("gateway", lcu_hours=1)] == [
        "LoadBalancing:Gateway",
        "LoadBalancing:Gateway",
    ]
    ebs = PricingLoader().price_ebs("gp3", 100, iops=5000, throughput=200)
    assert {item.operation for item in ebs} == {"CreateVolume-Gp3"}


def test_apigateway_http_operation_is_the_http_api_spelling() -> None:
    loader = PricingLoader()
    http = loader.price_apigateway("HTTP", 1_000_000)
    rest = loader.price_apigateway("REST", 1_000_000)
    assert http[0].operation == "ApiGatewayHttpApi"
    assert rest[0].operation == "ApiGatewayRequest"


def test_opensearch_redshift_elasticache_operations() -> None:
    loader = PricingLoader()
    opensearch = loader.price_opensearch("m5.large.search", 1, 20)
    assert {item.operation for item in opensearch} == {"ESDomain"}
    redshift = loader.price_redshift("ra3.4xlarge", 1)
    assert redshift[0].operation == "RunComputeNode:0001"
    elasticache = loader.price_elasticache("cache.m5.large", "redis", 1)
    assert elasticache[0].operation == "CreateCacheCluster:0002"


def test_eks_nodegroup_interval_metadata_is_an_ec2_product() -> None:
    """The interval's product code follows the usage type: AmazonEC2, not AmazonEKS."""
    interval = BillingInterval(
        resource_id="eks-ng-1",
        resource_type="eks_nodegroup",
        account_id="123456789012",
        region="us-east-1",
        start_time=datetime(2026, 1, 1, tzinfo=UTC),
        end_time=datetime(2026, 1, 2, tzinfo=UTC),
        key=("ACTIVE", "123456789012", "us-east-1", "eks_nodegroup", ("m5.large",), 2),
        is_billable=True,
    )
    meta = get_interval_cur_metadata(interval, PricingLoader())
    assert meta.product_code == "AmazonEC2"
    assert meta.usage_type == "BoxUsage:m5.large"


def test_ecs_ec2_launch_type_emits_no_ecs_line() -> None:
    """EC2-backed ECS services have no ECS charge and no service-level usage type."""
    loader = PricingLoader()
    for launch_type in ("EC2", "EXTERNAL"):
        assert (
            loader.price_ecs_service(
                cpu="256", memory="512", desired_count=2, launch_type=launch_type
            )
            == []
        )


@pytest.mark.parametrize(
    ("storage_class", "usage_type", "attribute"),
    [
        ("STANDARD", "TimedStorage-ByteHrs", "General Purpose"),
        ("STANDARD_IA", "TimedStorage-SIA-ByteHrs", "Infrequent Access"),
        ("ONEZONE_IA", "TimedStorage-ZIA-ByteHrs", "Infrequent Access"),
        ("GLACIER", "TimedStorage-GlacierByteHrs", "Archive"),
        ("GLACIER_IR", "TimedStorage-GIR-ByteHrs", "Archive Instant Retrieval"),
        ("INTELLIGENT_TIERING", "TimedStorage-INT-FA-ByteHrs", "Intelligent-Tiering"),
    ],
)
def test_s3_storage_class_names_the_usage_type_and_the_attribute(
    storage_class: str, usage_type: str, attribute: str
) -> None:
    """The class selects the AWS base name; no ``:CLASS`` suffix remains."""
    loader = PricingLoader()
    items = loader.price_s3(storage_class=storage_class, storage_gb=10.0, region="us-east-1")
    assert items[0].usage_type == usage_type
    assert items[0].product_attributes["storageClass"] == attribute

    eu = loader.price_s3(storage_class=storage_class, storage_gb=10.0, region="eu-west-1")
    assert eu[0].usage_type == f"EU-{usage_type}"


def test_s3_covers_every_modeled_storage_class() -> None:
    """Every S3 storage class CURGen models has a usage-type mapping."""
    assert {member.value for member in S3StorageClass} <= set(S3_STORAGE_USAGE)


def test_opensearch_uses_instance_and_gp_storage_usage_types() -> None:
    loader = PricingLoader()
    items = loader.price_opensearch(
        instance_type="m5.large.search",
        instance_count=2,
        ebs_volume_size=100,
        region="eu-west-1",
        ebs_volume_type="gp2",
        dedicated_master_enabled=True,
        dedicated_master_type="r5.large.search",
        dedicated_master_count=3,
    )
    assert [item.usage_type for item in items] == [
        "EU-ESInstance:m5.large",
        "EU-ES:GP2-Storage",
        "EU-ESInstance:r5.large",
    ]


def test_opensearch_masters_of_the_data_node_type_fold_into_one_line() -> None:
    """AWS reports one ESInstance line per node type, so equal types merge."""
    loader = PricingLoader()
    items = loader.price_opensearch(
        instance_type="m5.large.search",
        instance_count=2,
        ebs_volume_size=100,
        dedicated_master_enabled=True,
        dedicated_master_type="m5.large.search",
        dedicated_master_count=3,
    )
    assert [item.usage_type for item in items] == ["ESInstance:m5.large", "ES:GP3-Storage"]
    assert items[0].quantity == 5


@pytest.mark.parametrize(
    ("volume_type", "storage", "iops", "throughput"),
    [
        ("gp3", "EBS:VolumeUsage.gp3", "EBS:VolumeP-IOPS.gp3", "EBS:VolumeP-Throughput.gp3"),
        ("io1", "EBS:VolumeUsage.piops", "EBS:VolumeP-IOPS.piops", None),
        ("io2", "EBS:VolumeUsage.io2", "EBS:VolumeP-IOPS.io2", None),
        ("gp2", "EBS:VolumeUsage.gp2", None, None),
        ("st1", "EBS:VolumeUsage.st1", None, None),
        ("sc1", "EBS:VolumeUsage.sc1", None, None),
    ],
)
def test_ebs_emits_only_the_components_the_volume_type_bills(
    volume_type: str, storage: str, iops: str | None, throughput: str | None
) -> None:
    items = PricingLoader().price_ebs(
        volume_type=volume_type, size_gb=100, iops=5000, throughput=200
    )
    assert [item.usage_type for item in items] == [
        usage for usage in (storage, iops, throughput) if usage is not None
    ]


#: Expected RDS storage and IOPS spellings per deployment option.
_RDS_SPELLINGS: dict[bool, dict[str, tuple[str, str | None]]] = {
    False: {
        "gp2": ("RDS:GP2-Storage", None),
        "gp3": ("RDS:GP3-Storage", "RDS:GP3-PIOPS"),
        "io1": ("RDS:PIOPS-Storage", "RDS:PIOPS"),
        "io2": ("RDS:PIOPS-Storage-IO2", "RDS:IO2-PIOPS"),
    },
    True: {
        "gp2": ("RDS:Multi-AZ-GP2-Storage", None),
        "gp3": ("RDS:Multi-AZ-GP3-Storage", "RDS:Multi-AZ-GP3-PIOPS"),
        "io1": ("RDS:Multi-AZ-PIOPS-Storage", "RDS:Multi-AZ-PIOPS"),
        "io2": ("RDS:Multi-AZ-PIOPS-Storage-IO2", "RDS:Multi-AZ-IO2-PIOPS"),
    },
}


@pytest.mark.parametrize("multi_az", [False, True], ids=["single-az", "multi-az"])
@pytest.mark.parametrize("storage_type", ["gp2", "gp3", "io1", "io2"])
def test_rds_storage_and_iops_use_the_offer_spelling(storage_type: str, multi_az: bool) -> None:
    storage, iops = _RDS_SPELLINGS[multi_az][storage_type]
    items = PricingLoader().price_rds(
        engine="mysql",
        db_instance_class="db.m5.large",
        allocated_storage=100,
        storage_type=storage_type,
        iops=4000,
        multi_az=multi_az,
    )
    instance = "Multi-AZUsage:db.m5.large" if multi_az else "InstanceUsage:db.m5.large"
    expected = [
        instance,
        storage,
        *([iops] if iops else []),
        "RDS:ChargedBackupUsage",
    ]
    assert [item.usage_type for item in items] == expected


def test_rds_multi_az_usage_types_carry_the_region_prefix() -> None:
    """Multi-AZ spellings take the same region prefix as single-AZ spellings."""
    items = PricingLoader().price_rds(
        engine="mysql",
        db_instance_class="db.m5.large",
        allocated_storage=100,
        storage_type="gp2",
        multi_az=True,
        region="eu-west-1",
    )
    usage_types = [item.usage_type for item in items]
    assert "EU-Multi-AZUsage:db.m5.large" in usage_types
    assert "EU-RDS:Multi-AZ-GP2-Storage" in usage_types
    assert all(usage_type.startswith("EU-") for usage_type in usage_types)


@pytest.mark.parametrize(
    ("engine", "engine_version", "tier", "region", "usage_type"),
    [
        ("mysql", "5.7.44", "yr1_yr2", "us-east-1", "ExtendedSupport:Yr1-Yr2:MySQL5.7"),
        ("mysql", "8.0.36", "yr1_yr2", "us-east-1", "ExtendedSupport:Yr1-Yr2:MySQL8.0"),
        ("postgres", "11.22", "yr3", "eu-west-1", "EU-ExtendedSupport:Yr3:PostgreSQL11"),
    ],
)
def test_rds_extended_support_names_the_major_version_and_tier(
    engine: str, engine_version: str, tier: str, region: str, usage_type: str
) -> None:
    """AWS names the surcharge after the major version, with the regional prefix."""
    assert rds_extended_support(engine, engine_version, tier, region) == usage_type


def test_sqs_us_east_1_uses_rbp_and_other_regions_tier1() -> None:
    """The offer prices us-east-1 requests as ``-RBP`` and other regions as ``-Tier1``."""
    loader = PricingLoader()
    assert loader.price_sqs(fifo_queue=False, monthly_requests=1000)[0].usage_type == "Requests-RBP"
    assert (
        loader.price_sqs(fifo_queue=True, monthly_requests=1000)[0].usage_type
        == "Requests-FIFO-RBP"
    )
    assert (
        loader.price_sqs(fifo_queue=True, monthly_requests=1000, region="eu-west-1")[0].usage_type
        == "EU-Requests-FIFO-Tier1"
    )
