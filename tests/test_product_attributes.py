"""Tests for the CUR 2.0 product-attribute resolver.

Expected values are hard-coded from the AWS price-list rows in
``/tmp/cid/facts/price_list_rows.json`` and the spelling contract the renderer
consumes. No test reads external evidence at runtime; the only file read is
the repository's pinned CUR 2.0 schema to prove the map never repeats a
top-level product column.
"""

from __future__ import annotations

import json
import re
from dataclasses import FrozenInstanceError, is_dataclass
from pathlib import Path

import pytest

from curgen.edge_geography import EDGE_GEOGRAPHIES, EdgeGeography
from curgen.pricing import _CLOUDFRONT_EDGE_PREFIX_BY_REGION
from curgen.product_attributes import (
    ProductAttributes,
    product_attributes,
)

_SCHEMA_PATH = Path(__file__).resolve().parents[1] / "schemas" / "cur2_columns.json"
_TOP_LEVEL_PRODUCT_COLUMNS: frozenset[str] = frozenset(
    column["column_name"]
    for column in json.loads(_SCHEMA_PATH.read_text())
    if column["column_name"].startswith("product_")
)


def _attrs(result: ProductAttributes) -> dict[str, str]:
    return dict(result.attributes)


def _check_invariants(result: ProductAttributes) -> None:
    keys = [key for key, _ in result.attributes]
    assert keys == sorted(keys)
    assert len(keys) == len(set(keys))
    for key, value in result.attributes:
        assert value, f"{key} has an empty value"
        assert re.fullmatch(r"[a-z0-9_]+", key), f"{key} is not snake_case"
        assert f"product_{key}" not in _TOP_LEVEL_PRODUCT_COLUMNS, (
            f"{key} duplicates top-level product_{key}"
        )


def test_result_is_a_frozen_dataclass_and_cached() -> None:
    assert is_dataclass(ProductAttributes)
    result = product_attributes(
        product_code="AmazonEC2",
        usage_type="BoxUsage:m5.large",
        operation="RunInstances",
        region="us-east-1",
        instance_type="m5.large",
    )
    assert isinstance(result, ProductAttributes)
    with pytest.raises(FrozenInstanceError):
        result.product_family = "x"  # type: ignore[misc]
    same = product_attributes(
        product_code="AmazonEC2",
        usage_type="BoxUsage:m5.large",
        operation="RunInstances",
        region="us-east-1",
        instance_type="m5.large",
    )
    assert same is result


def test_ec2_linux_instance_row() -> None:
    result = product_attributes(
        product_code="AmazonEC2",
        usage_type="BoxUsage:m5.large",
        operation="RunInstances",
        region="us-east-1",
        instance_type="m5.large",
    )
    _check_invariants(result)
    assert result.product_family == "Compute Instance"
    assert result.servicecode == "AmazonEC2"
    assert result.location == "US East (N. Virginia)"
    assert result.location_type == "AWS Region"
    assert result.instance_family == "General purpose"
    assert _attrs(result) == {
        "capacitystatus": "Used",
        "current_generation": "Yes",
        "instance_type_family": "m5",
        "license_model": "No License required",
        "marketoption": "OnDemand",
        "memory": "8 GiB",
        "operating_system": "Linux",
        "physical_processor": "Intel Xeon Platinum 8175",
        "pre_installed_sw": "NA",
        "processor_architecture": "64-bit",
        "processor_features": "Intel AVX; Intel AVX2; Intel AVX512; Intel Turbo",
        "product_name": "Amazon Elastic Compute Cloud",
        "region": "us-east-1",
        "servicename": "Amazon Elastic Compute Cloud",
        "storage": "EBS only",
        "tenancy": "Shared",
        "vcpu": "2",
    }


@pytest.mark.parametrize(
    ("usage_type", "operation", "region", "location", "os_name"),
    [
        ("BoxUsage:m5.large", "RunInstances", "us-east-1", "US East (N. Virginia)", "Linux"),
        (
            "USW2-BoxUsage:m5.large",
            "RunInstances:0002",
            "us-west-2",
            "US West (Oregon)",
            "Windows",
        ),
        ("EU-BoxUsage:m5.large", "RunInstances:0010", "eu-west-1", "EU (Ireland)", "RHEL"),
        ("EU-BoxUsage:m5.large", "RunInstances:000g", "eu-west-1", "EU (Ireland)", "SUSE"),
    ],
)
def test_ec2_prefixes_and_operating_systems(
    usage_type: str,
    operation: str,
    region: str,
    location: str,
    os_name: str,
) -> None:
    result = product_attributes(
        product_code="AmazonEC2",
        usage_type=usage_type,
        operation=operation,
        region=region,
        instance_type="m5.large",
    )
    _check_invariants(result)
    assert result.product_family == "Compute Instance"
    assert result.location == location
    attrs = _attrs(result)
    assert attrs["region"] == region
    assert attrs["operating_system"] == os_name
    assert attrs["license_model"] == "No License required"
    assert attrs["tenancy"] == "Shared"


def test_ec2_platform_operation_details() -> None:
    result = product_attributes(
        product_code="AmazonEC2",
        usage_type="USE2-BoxUsage:m5.large",
        operation="RunInstances:0002:box",
        region="us-east-2",
        instance_type="m5.large",
    )
    attrs = _attrs(result)
    assert attrs["operating_system"] == "Windows"
    assert attrs["pre_installed_sw"] == "NA"
    assert attrs["license_model"] == "License Included - Infrastructure"
    assert attrs["region"] == "us-east-2"


@pytest.mark.parametrize(
    ("usage_type", "gpu"),
    [
        ("BoxUsage:g5.12xlarge", "4"),
        ("EUW1-SpotUsage:g6f.large", "0.125"),
        ("BoxUsage:p5.48xlarge", "8"),
        ("BoxUsage:m5.large", None),
    ],
)
def test_ec2_gpu_count(usage_type: str, gpu: str | None) -> None:
    result = product_attributes(
        product_code="AmazonEC2",
        usage_type=usage_type,
        operation="RunInstances",
        region="us-east-1",
        instance_type=usage_type.split(":")[1],
    )
    assert _attrs(result).get("gpu") == gpu


def test_ec2_t3_medium_burstable_vcpu_and_memory() -> None:
    result = product_attributes(
        product_code="AmazonEC2",
        usage_type="EU-SpotUsage:t3.medium",
        operation="RunInstances:0010:SV006",
        region="eu-west-1",
        instance_type="t3.medium",
    )
    attrs = _attrs(result)
    assert attrs["vcpu"] == "2"
    assert attrs["memory"] == "4 GiB"
    assert attrs["operating_system"] == "RHEL"
    assert attrs["instance_type_family"] == "t3"


def test_ec2_ebs_storage_iops_and_throughput() -> None:
    volume = product_attributes(
        product_code="AmazonEC2",
        usage_type="EU-EBS:VolumeUsage.gp3",
        operation="CreateVolume-Gp3",
        region="eu-west-1",
        volume_type="gp3",
    )
    _check_invariants(volume)
    assert volume.product_family == "Storage"
    assert volume.location == "EU (Ireland)"
    assert _attrs(volume) == {
        "group": "EBS Storage",
        "product_name": "Amazon Elastic Compute Cloud",
        "region": "eu-west-1",
        "servicename": "Amazon Elastic Compute Cloud",
        "storage_media": "SSD-backed",
        "volume_api_name": "gp3",
        "volume_type": "General Purpose",
    }

    iops = product_attributes(
        product_code="AmazonEC2",
        usage_type="EBS:VolumeP-IOPS.gp3",
        operation="CreateVolume-Gp3",
        region="us-east-1",
        volume_type="gp3",
    )
    assert iops.product_family == "System Operation"
    assert _attrs(iops) == {
        "group": "EBS IOPS",
        "group_description": "IOPS",
        "product_name": "Amazon Elastic Compute Cloud",
        "region": "us-east-1",
        "servicename": "Amazon Elastic Compute Cloud",
        "volume_api_name": "gp3",
    }

    throughput = product_attributes(
        product_code="AmazonEC2",
        usage_type="EBS:VolumeP-Throughput.gp3",
        operation="CreateVolume-Gp3",
        region="us-east-1",
        volume_type="gp3",
    )
    assert throughput.product_family == "Provisioned Throughput"
    attrs = _attrs(throughput)
    assert attrs["group"] == "EBS Throughput"
    assert attrs["group_description"] == "Charge per Provisioned mbps"
    assert attrs["volume_api_name"] == "gp3"

    standard = product_attributes(
        product_code="AmazonEC2",
        usage_type="EBS:VolumeUsage",
        operation="CreateVolume",
        region="us-east-1",
        volume_type="",
    )
    assert _attrs(standard)["volume_type"] == "Magnetic"
    assert _attrs(standard)["volume_api_name"] == "standard"
    assert _attrs(standard)["storage_media"] == "HDD-backed"


@pytest.mark.parametrize(
    ("usage_type", "family", "group"),
    [
        ("USE1-PublicIPv4:IdleAddress", None, "VPCPublicIPv4Address"),
        ("USW2-VpcEndpoint-Hours", "VpcEndpoint", "VPCE:VpcEndpoint"),
        ("USE1-TransitGateway-Bytes", None, "AWSTransitGateway"),
    ],
)
def test_vpc_rows_have_a_group_but_not_always_a_family(
    usage_type: str, family: str | None, group: str
) -> None:
    """AWS's offer has no product family for addresses and Transit Gateway."""
    result = product_attributes(
        product_code="AmazonVPC", usage_type=usage_type, operation="", region="us-east-1"
    )
    _check_invariants(result)
    assert (result.product_family, _attrs(result)["group"]) == (family, group)
    assert _attrs(result)["product_name"] == "Amazon Virtual Private Cloud"


def test_nat_gateway_and_ec2_data_transfer() -> None:
    hours = product_attributes(
        product_code="AmazonEC2",
        usage_type="USW2-NatGateway-Hours",
        operation="NatGateway",
        region="us-west-2",
    )
    _check_invariants(hours)
    assert hours.product_family == "NAT Gateway"
    assert _attrs(hours)["group"] == "NGW:NatGateway"
    assert _attrs(hours)["group_description"] == "Hourly charge for NAT Gateways"

    bytes_row = product_attributes(
        product_code="AmazonEC2",
        usage_type="NatGateway-Bytes",
        operation="NatGateway",
        region="us-east-1",
    )
    assert bytes_row.product_family == "NAT Gateway"
    assert (
        _attrs(bytes_row)["group_description"] == "Charge for per GB data processed by NatGateways"
    )

    regional = product_attributes(
        product_code="AmazonEC2",
        usage_type="DataTransfer-Regional-Bytes",
        operation="DataTransfer-Regional",
        region="us-east-1",
    )
    assert regional.product_family == "Data Transfer"
    assert regional.servicecode == "AWSDataTransfer"
    assert regional.location is None
    assert regional.location_type is None
    assert _attrs(regional)["servicename"] == "AWS Data Transfer"
    assert _attrs(regional)["transfer_type"] == "IntraRegion"

    inter_region = product_attributes(
        product_code="AmazonEC2",
        usage_type="USE1-USE2-AWS-Out-Bytes",
        operation="",
        region="us-east-1",
    )
    assert inter_region.servicecode == "AWSDataTransfer"
    assert inter_region.location is None
    assert inter_region.location_type is None
    assert _attrs(inter_region)["transfer_type"] == "InterRegion Outbound"
    assert _attrs(inter_region)["servicename"] == "AWS Data Transfer"


def test_rds_instance_row_and_derived_engine_and_multi_az() -> None:
    result = product_attributes(
        product_code="AmazonRDS",
        usage_type="InstanceUsage:db.r6g.2xl",
        operation="CreateDBInstance:0014",
        region="us-east-1",
        instance_type="db.r6g.2xlarge",
    )
    _check_invariants(result)
    assert result.product_family == "Database Instance"
    assert result.servicecode == "AmazonRDS"
    assert result.instance_family == "Memory optimized"
    assert _attrs(result) == {
        "current_generation": "Yes",
        "database_engine": "PostgreSQL",
        "deployment_option": "Single-AZ",
        "engine_code": "14",
        "instance_type_family": "r6g",
        "license_model": "No license required",
        "memory": "64 GiB",
        "physical_processor": "AWS Graviton2",
        "product_name": "Amazon Relational Database Service",
        "region": "us-east-1",
        "servicename": "Amazon Relational Database Service",
        "storage": "EBS Only",
        "vcpu": "8",
    }

    multi_az = product_attributes(
        product_code="AmazonRDS",
        usage_type="Multi-AZUsage:db.r6g.xl",
        operation="CreateDBInstance:0015",
        region="us-east-1",
        instance_type="db.r6g.xlarge",
    )
    attrs = _attrs(multi_az)
    assert attrs["deployment_option"] == "Multi-AZ"
    assert attrs["database_engine"] == "SQL Server"
    assert attrs["database_edition"] == "Enterprise"
    assert attrs["license_model"] == "License included"
    assert attrs["engine_code"] == "15"
    assert attrs["vcpu"] == "4"
    assert attrs["memory"] == "32 GiB"

    # The optional engine argument overrides an operation-derived engine.
    override = product_attributes(
        product_code="AmazonRDS",
        usage_type="InstanceUsage:db.m5.large",
        operation="CreateDBInstance:0014",
        region="us-east-1",
        instance_type="db.m5.large",
        engine="mariadb",
    )
    attrs = _attrs(override)
    assert attrs["database_engine"] == "MariaDB"
    assert attrs["engine_code"] == "18"
    assert "database_edition" not in attrs
    assert attrs["vcpu"] == "2"
    assert attrs["memory"] == "8 GiB"


def test_rds_storage_iops_and_backup_rows() -> None:
    storage = product_attributes(
        product_code="AmazonRDS",
        usage_type="RDS:GP3-Storage",
        operation="CreateDBInstance:0015",
        region="us-east-1",
        volume_type="gp3",
    )
    _check_invariants(storage)
    assert storage.product_family == "Database Storage"
    assert _attrs(storage) == {
        "database_edition": "Enterprise",
        "database_engine": "SQL Server",
        "deployment_option": "Single-AZ",
        "engine_code": "15",
        "license_model": "License included",
        "product_name": "Amazon Relational Database Service",
        "region": "us-east-1",
        "servicename": "Amazon Relational Database Service",
        "storage_media": "SSD",
        "volume_api_name": "gp3",
        "volume_type": "General Purpose-GP3",
    }

    iops = product_attributes(
        product_code="AmazonRDS",
        usage_type="RDS:GP3-PIOPS",
        operation="CreateDBInstance:0015",
        region="us-east-1",
        volume_type="gp3",
    )
    assert iops.product_family == "Provisioned IOPS"
    attrs = _attrs(iops)
    assert attrs["group"] == "RDS-PIOPS"
    assert attrs["group_description"] == "RDS Provisioned GP3 IOPS"
    assert attrs["volume_type"] == "General Purpose-GP3"
    assert attrs["volume_api_name"] == "gp3"

    backup = product_attributes(
        product_code="AmazonRDS",
        usage_type="RDS:ChargedBackupUsage",
        operation="Not Applicable",
        region="us-east-1",
        engine="postgres",
    )
    assert backup.product_family == "Storage Snapshot"
    attrs = _attrs(backup)
    assert attrs["storage_media"] == "AmazonS3"
    assert attrs["database_engine"] == "PostgreSQL"
    assert attrs["engine_code"] == "14"
    assert attrs["deployment_option"] == "Single-AZ"


def test_elasticache_engines_and_family_facts() -> None:
    redis = product_attributes(
        product_code="AmazonElastiCache",
        usage_type="NodeUsage:cache.r6g.large",
        operation="CreateCacheCluster:0002",
        region="us-east-1",
        instance_type="cache.r6g.large",
    )
    _check_invariants(redis)
    assert redis.product_family == "Cache Instance"
    assert redis.instance_family == "Memory optimized"
    assert _attrs(redis) == {
        "cache_engine": "Redis",
        "current_generation": "Yes",
        "instance_type_family": "r6g",
        "product_name": "Amazon ElastiCache",
        "region": "us-east-1",
        "servicename": "Amazon ElastiCache",
        "vcpu": "2",
    }

    memcached = product_attributes(
        product_code="AmazonElastiCache",
        usage_type="NodeUsage:cache.r6g.large",
        operation="CreateCacheCluster:0001",
        region="us-east-1",
        instance_type="cache.r6g.large",
    )
    assert _attrs(memcached)["cache_engine"] == "Memcached"

    valkey = product_attributes(
        product_code="AmazonElastiCache",
        usage_type="NodeUsage:cache.r6g.large",
        operation="CreateCacheCluster:Valkey",
        region="us-east-1",
        instance_type="cache.r6g.large",
    )
    assert _attrs(valkey)["cache_engine"] == "Valkey"

    t3 = product_attributes(
        product_code="AmazonElastiCache",
        usage_type="NodeUsage:cache.t3.micro",
        operation="CreateCacheCluster:0002",
        region="us-east-1",
        instance_type="cache.t3.micro",
        engine="redis",
    )
    attrs = _attrs(t3)
    assert attrs["cache_engine"] == "Redis"
    assert attrs["vcpu"] == "2"
    assert attrs["instance_type_family"] == "t3"


def test_opensearch_instance_and_volume_rows() -> None:
    instance = product_attributes(
        product_code="AmazonES",
        usage_type="ESInstance:r6g.large",
        operation="ESDomain",
        region="us-east-1",
        instance_type="r6g.large.search",
    )
    _check_invariants(instance)
    assert instance.product_family == "Amazon OpenSearch Service Instance"
    assert instance.instance_family == "Memory optimized"
    assert _attrs(instance) == {
        "current_generation": "Yes",
        "instance_type_family": "r6g",
        "memory": "16 GiB",
        "product_name": "Amazon OpenSearch Service",
        "region": "us-east-1",
        "servicename": "Amazon OpenSearch Service",
        "storage": "EBS Only",
        "vcpu": "2",
    }

    volume = product_attributes(
        product_code="AmazonES",
        usage_type="ES:GP3-Storage",
        operation="ESDomain",
        region="us-east-1",
    )
    assert volume.product_family == "Amazon OpenSearch Service Volume"
    assert _attrs(volume) == {
        "product_name": "Amazon OpenSearch Service",
        "region": "us-east-1",
        "servicename": "Amazon OpenSearch Service",
        "storage_media": "GP3",
    }

    or1 = product_attributes(
        product_code="AmazonES",
        usage_type="ESInstance:or1.large",
        operation="ESDomain",
        region="us-east-1",
        instance_type="or1.large.search",
    )
    assert or1.instance_family == "OR1"
    assert _attrs(or1)["memory"] == "16 GiB"


def test_redshift_node_row() -> None:
    result = product_attributes(
        product_code="AmazonRedshift",
        usage_type="Node:ra3.4xlarge",
        operation="RunComputeNode:0001",
        region="us-east-1",
        instance_type="ra3.4xlarge",
    )
    _check_invariants(result)
    assert result.product_family == "Compute Instance"
    assert result.instance_family is None
    assert _attrs(result) == {
        "current_generation": "Yes",
        "instance_type_family": "ra3",
        "memory": "96 GiB",
        "product_name": "Amazon Redshift",
        "region": "us-east-1",
        "servicename": "Amazon Redshift",
        "vcpu": "12",
    }


def test_dynamodb_capacity_requests_and_storage() -> None:
    provisioned = product_attributes(
        product_code="AmazonDynamoDB",
        usage_type="ReadCapacityUnit-Hrs",
        operation="CommittedThroughput",
        region="us-east-1",
    )
    _check_invariants(provisioned)
    assert provisioned.product_family == "Provisioned IOPS"
    assert _attrs(provisioned)["group"] == "DDB-ReadUnits"
    assert _attrs(provisioned)["group_description"] == "DynamoDB Provisioned Read Units"

    on_demand = product_attributes(
        product_code="AmazonDynamoDB",
        usage_type="WriteRequestUnits",
        operation="PayPerRequestThroughput",
        region="us-east-1",
    )
    assert on_demand.product_family == "Amazon DynamoDB PayPerRequest Throughput"
    assert _attrs(on_demand)["group"] == "DDB-WriteUnits"
    assert _attrs(on_demand)["group_description"] == "DynamoDB PayPerRequest Write Request Units"

    storage = product_attributes(
        product_code="AmazonDynamoDB",
        usage_type="TimedStorage-ByteHrs",
        operation="StandardStorage",
        region="us-east-1",
    )
    assert storage.product_family == "Database Storage"
    assert _attrs(storage)["volume_type"] == "Amazon DynamoDB - Indexed DataStore"


def test_s3_storage_requests_and_transfer() -> None:
    standard = product_attributes(
        product_code="AmazonS3",
        usage_type="TimedStorage-ByteHrs",
        operation="StandardStorage",
        region="us-east-1",
        volume_type="STANDARD",
    )
    _check_invariants(standard)
    assert standard.product_family == "Storage"
    assert _attrs(standard) == {
        "availability": "99.99%",
        "durability": "99.999999999%",
        "product_name": "Amazon Simple Storage Service",
        "region": "us-east-1",
        "servicename": "Amazon Simple Storage Service",
        "storage_class": "General Purpose",
        "volume_type": "Standard",
    }

    sia = product_attributes(
        product_code="AmazonS3",
        usage_type="TimedStorage-SIA-ByteHrs",
        operation="StandardStorage",
        region="us-east-1",
    )
    attrs = _attrs(sia)
    assert attrs["storage_class"] == "Infrequent Access"
    assert attrs["volume_type"] == "Standard - Infrequent Access"
    assert attrs["availability"] == "99.9%"

    request = product_attributes(
        product_code="AmazonS3",
        usage_type="Requests-Tier1",
        operation="PutObject",
        region="us-east-1",
    )
    assert request.product_family == "API Request"
    assert _attrs(request)["group"] == "S3-API-Tier1"
    assert _attrs(request)["group_description"] == "PUT/COPY/POST or LIST requests"

    transfer = product_attributes(
        product_code="AmazonS3",
        usage_type="USW2-DataTransfer-Out-Bytes",
        operation="GetObject",
        region="us-west-2",
    )
    assert transfer.product_family == "Data Transfer"
    assert transfer.servicecode == "AWSDataTransfer"
    assert transfer.location is None
    assert transfer.location_type is None
    assert _attrs(transfer)["servicename"] == "AWS Data Transfer"
    assert _attrs(transfer)["transfer_type"] == "AWS Outbound"

    inbound = product_attributes(
        product_code="AmazonS3",
        usage_type="USE1-APN1-AWS-In-Bytes",
        operation="PutObject",
        region="us-east-1",
    )
    assert inbound.servicecode == "AWSDataTransfer"
    assert _attrs(inbound)["transfer_type"] == "InterRegion Inbound"


def test_sqs_and_sns_requests() -> None:
    sqs = product_attributes(
        product_code="AWSQueueService",
        usage_type="Requests-FIFO-RBP",
        operation="SendMessage",
        region="us-east-1",
    )
    _check_invariants(sqs)
    assert sqs.product_family == "API Request"
    assert _attrs(sqs) == {
        "group": "SQS-APIRequest-Tier1",
        "group_description": "Amazon SQS Requests",
        "product_name": "Amazon Simple Queue Service",
        "region": "us-east-1",
        "servicename": "Amazon Simple Queue Service",
    }

    sns = product_attributes(
        product_code="AmazonSNS",
        usage_type="Requests-Tier1",
        operation="Publish",
        region="us-east-1",
    )
    assert sns.product_family == "API Request"
    assert _attrs(sns)["group"] == "SNS-Requests-Tier1"
    assert _attrs(sns)["group_description"] == "Amazon SNS API Requests"

    fifo = product_attributes(
        product_code="AmazonSNS",
        usage_type="F-Request-Tier1",
        operation="Publish",
        region="us-east-1",
    )
    assert fifo.product_family == "API Request"
    assert _attrs(fifo)["group"] == "SNS-FIFO-Requests"
    assert _attrs(fifo)["group_description"] == "Amazon SNS FIFO API Requests"


def test_lambda_rows() -> None:
    duration = product_attributes(
        product_code="AWSLambda",
        usage_type="Lambda-GB-Second",
        operation="Invoke",
        region="us-east-1",
    )
    _check_invariants(duration)
    assert duration.product_family == "Serverless"
    assert _attrs(duration)["group"] == "AWS-Lambda-Duration"
    assert _attrs(duration)["group_description"].startswith("Invocation duration weighted")

    requests = product_attributes(
        product_code="AWSLambda",
        usage_type="USW2-Request",
        operation="Invoke",
        region="us-west-2",
    )
    assert requests.product_family == "Serverless"
    assert _attrs(requests)["group"] == "AWS-Lambda-Requests"
    assert _attrs(requests)["group_description"] == "Invocation call for a Lambda function"


def test_elb_application_and_network_families() -> None:
    alb_hours = product_attributes(
        product_code="AWSELB",
        usage_type="LoadBalancerUsage",
        operation="LoadBalancing:Application",
        region="us-east-1",
        lb_type="application",
    )
    _check_invariants(alb_hours)
    assert alb_hours.product_family == "Load Balancer-Application"
    assert _attrs(alb_hours) == {
        "group": "ELB:Balancing",
        "group_description": "LoadBalancer hourly usage by Application Load Balancer",
        "product_name": "Elastic Load Balancing",
        "region": "us-east-1",
        "servicename": "Elastic Load Balancing",
    }

    nlb_lcu = product_attributes(
        product_code="AWSELB",
        usage_type="EU-LCUUsage",
        operation="LoadBalancing:Network",
        region="eu-west-1",
        lb_type="network",
    )
    assert nlb_lcu.product_family == "Load Balancer-Network"
    assert nlb_lcu.location == "EU (Ireland)"
    assert _attrs(nlb_lcu)["group_description"] == ("Used Network Load Balancer capacity units-hr")

    classic = product_attributes(
        product_code="AWSELB",
        usage_type="LoadBalancerUsage",
        operation="LoadBalancing",
        region="us-east-1",
        lb_type="classic",
    )
    assert classic.product_family == "Load Balancer"
    assert _attrs(classic)["group_description"] == (
        "LoadBalancer hourly usage by Classic Load Balancer"
    )


def test_cloudfront_requests_and_transfer() -> None:
    requests = product_attributes(
        product_code="AmazonCloudFront",
        usage_type="US-Requests-Tier2-HTTPS",
        operation="GET",
        region="us-east-1",
    )
    _check_invariants(requests)
    assert requests.product_family == "Request"
    assert requests.servicecode == "AmazonCloudFront"
    assert (requests.location, requests.location_type) == ("United States", "AWS Edge Location")
    assert "region" not in _attrs(requests)
    assert _attrs(requests)["product_name"] == "Amazon CloudFront"

    transfer = product_attributes(
        product_code="AmazonCloudFront",
        usage_type="EU-DataTransfer-Out-Bytes",
        operation="GET",
        region="eu-west-1",
    )
    assert transfer.product_family == "Data Transfer"
    assert transfer.servicecode == "AmazonCloudFront"
    assert (transfer.location, transfer.location_type) == (None, None)
    assert "region" not in _attrs(transfer)
    assert _attrs(transfer)["transfer_type"] == "CloudFront Outbound"
    _check_invariants(transfer)


@pytest.mark.parametrize(("prefix", "geography"), sorted(EDGE_GEOGRAPHIES.items()))
def test_cloudfront_requests_are_located_by_usage_type_prefix(
    prefix: str, geography: EdgeGeography
) -> None:
    """The prefix decides the location, whatever region the caller passes."""
    for base in ("Requests-Tier1", "Requests-Tier2-HTTPS"):
        result = product_attributes(
            product_code="AmazonCloudFront",
            usage_type=f"{prefix}-{base}",
            operation="GET",
            region="us-east-1",
        )
        assert (result.location, result.location_type) == (geography.name, "AWS Edge Location")
        assert "region" not in _attrs(result)


def test_cloudfront_with_an_unknown_geography_has_no_location() -> None:
    """A prefix AWS does not publish is left blank, not guessed from the region."""
    result = product_attributes(
        product_code="AmazonCloudFront",
        usage_type="XX-Requests-Tier2-HTTPS",
        operation="GET",
        region="us-east-1",
    )
    assert (result.location, result.location_type) == (None, None)
    assert "region" not in _attrs(result)


def test_cloudwatch_logs_ingestion_and_storage() -> None:
    ingest = product_attributes(
        product_code="AmazonCloudWatch",
        usage_type="USW2-DataProcessing-Bytes",
        operation="PutLogEvents",
        region="us-west-2",
    )
    _check_invariants(ingest)
    assert ingest.product_family == "Data Payload"
    assert _attrs(ingest) == {
        "group": "Ingested Logs",
        "group_description": "Existing system, application, and custom log files",
        "product_name": "AmazonCloudWatch",
        "region": "us-west-2",
        "servicename": "AmazonCloudWatch",
    }

    storage = product_attributes(
        product_code="AmazonCloudWatch",
        usage_type="TimedStorage-ByteHrs",
        operation="",
        region="us-east-1",
    )
    assert storage.product_family == "Storage Snapshot"
    attrs = _attrs(storage)
    assert attrs["storage_media"] == "Amazon S3"
    assert attrs["group"] == "Amazon CloudWatch Standard Storage pricing legacy"
    assert attrs["group_description"] == "Amazon CloudWatch Logs Storage Legacy version"

    current = product_attributes(
        product_code="AmazonCloudWatch",
        usage_type="USE1-TimedStorage-ByteHrs",
        operation="",
        region="us-east-1",
    )
    assert _attrs(current)["group"] == "Amazon CloudWatch Standard Storage pricing current"


@pytest.mark.parametrize(
    ("usage_type", "family", "group", "alarm_type"),
    [
        ("EU-CW:MetricMonitorUsage", "Metric", "Metric", None),
        ("EU-CW:AlarmMonitorUsage", "Alarm", "Alarm", "Standard"),
        ("EU-CW:HighResAlarmMonitorUsage", "Alarm", "Alarm", "High Resolution"),
        ("EU-CW:CompositeAlarmMonitorUsage", "Alarm", "Alarm", "Composite"),
        ("EU-CW:Requests", "API Request", "CW-Requests", None),
        ("EU-CW:GMD-Metrics", "API Request", "CW-Requests", None),
    ],
)
def test_cloudwatch_metrics_alarms_and_requests(
    usage_type: str, family: str, group: str, alarm_type: str | None
) -> None:
    result = product_attributes(
        product_code="AmazonCloudWatch", usage_type=usage_type, operation="", region="eu-west-1"
    )
    _check_invariants(result)
    assert (result.product_family, result.location) == (family, "EU (Ireland)")
    attrs = _attrs(result)
    assert (attrs["group"], attrs.get("alarm_type")) == (group, alarm_type)


@pytest.mark.parametrize("usage_type", ["DashboardsUsageHour", "DashboardsUsageHour-Basic"])
def test_cloudwatch_dashboards_have_no_region(usage_type: str) -> None:
    result = product_attributes(
        product_code="AmazonCloudWatch", usage_type=usage_type, operation="DashboardHour", region=""
    )
    _check_invariants(result)
    assert result.product_family == "Dashboard"
    assert (result.location, result.location_type) == ("Any", "AWS Region")
    assert "region" not in _attrs(result)


def test_kms_keys_and_requests_with_full_region_prefix() -> None:
    keys = product_attributes(
        product_code="awskms",
        usage_type="us-east-1-KMS-Keys",
        operation="GenerateDataKey",
        region="us-east-1",
    )
    _check_invariants(keys)
    assert keys.product_family == "Encryption Key"
    assert keys.servicecode == "awskms"
    assert _attrs(keys) == {
        "product_name": "AWS Key Management Service",
        "region": "us-east-1",
        "servicename": "AWS Key Management Service",
    }

    requests = product_attributes(
        product_code="awskms",
        usage_type="eu-west-1-KMS-Requests",
        operation="GenerateDataKey",
        region="eu-west-1",
    )
    assert requests.product_family == "API Request"
    assert requests.location == "EU (Ireland)"
    assert _attrs(requests)["group"] == "awskms-APIRequest-All"
    assert _attrs(requests)["group_description"] == "All AWS KMS API requests"

    asymmetric = product_attributes(
        product_code="awskms",
        usage_type="us-east-1-KMS-Requests-Asymmetric",
        operation="GenerateDataKey",
        region="us-east-1",
    )
    assert asymmetric.servicecode == "awskms"
    assert _attrs(asymmetric)["group"] == "awskms-Requests-Asymmetric"
    assert (
        _attrs(asymmetric)["group_description"] == "AWS KMS Asymmetric Requests except RSA_2048API"
    )


def test_api_gateway_rows() -> None:
    rest = product_attributes(
        product_code="AmazonApiGateway",
        usage_type="USE1-ApiGatewayRequest",
        operation="ApiGatewayRequest",
        region="us-east-1",
    )
    _check_invariants(rest)
    assert rest.product_family == "API Calls"

    http = product_attributes(
        product_code="AmazonApiGateway",
        usage_type="USE1-ApiGatewayHttpRequest",
        operation="ApiGatewayHttpApi",
        region="us-east-1",
    )
    assert http.product_family == "API Calls"

    websocket = product_attributes(
        product_code="AmazonApiGateway",
        usage_type="USE1-ApiGatewayMinute",
        operation="ApiGatewayWebSocket",
        region="us-east-1",
    )
    assert websocket.product_family == "WebSocket"


def test_secrets_manager_and_containers() -> None:
    secret = product_attributes(
        product_code="AWSSecretsManager",
        usage_type="USE1-AWSSecretsManager-Secrets",
        operation="GetSecretValue",
        region="us-east-1",
    )
    _check_invariants(secret)
    assert secret.product_family == "Secret"
    assert _attrs(secret) == {
        "group": "AWSSecretsManager-Secret",
        "product_name": "AWS Secrets Manager",
        "region": "us-east-1",
        "servicename": "AWS Secrets Manager",
    }

    api = product_attributes(
        product_code="AWSSecretsManager",
        usage_type="USE1-AWSSecretsManagerAPIRequest",
        operation="GetSecretValue",
        region="us-east-1",
    )
    assert api.product_family == "API Request"
    assert _attrs(api)["group"] == "AWSSecretsManager-APIRequest"

    eks = product_attributes(
        product_code="AmazonEKS",
        usage_type="USE1-AmazonEKS-Hours:perCluster",
        operation="CreateOperation",
        region="us-east-1",
    )
    _check_invariants(eks)
    assert eks.product_family == "Compute"

    fargate = product_attributes(
        product_code="AmazonECS",
        usage_type="USE1-Fargate-GB-Hours",
        operation="FargateTask",
        region="us-east-1",
    )
    assert fargate.product_family == "Compute"
    assert _attrs(fargate)["tenancy"] == "Shared"

    split = product_attributes(
        product_code="AmazonECS",
        usage_type="ECS-EC2-vCPU-Hours",
        operation="ECSTask-EC2",
        region="us-east-1",
    )
    assert split.product_family == "Compute"


def test_bedrock_support_savings_plan_and_marketplace() -> None:
    bedrock = product_attributes(
        product_code="AmazonBedrock",
        usage_type="USE1-Nova2.0Lite-input-tokens",
        operation="InvokeModel",
        region="us-east-1",
    )
    _check_invariants(bedrock)
    assert bedrock.product_family == "Amazon Bedrock"

    athena = product_attributes(
        product_code="AmazonAthena",
        usage_type="USE1-DataScannedInTB",
        operation="",
        region="us-east-1",
    )
    _check_invariants(athena)
    assert athena.product_family == "Athena Queries"
    assert _attrs(athena)["servicename"] == "Amazon Athena"

    glue = product_attributes(
        product_code="AWSGlue",
        usage_type="USE1-ETL-Flex-DPU-Hour",
        operation="FlexJobrun",
        region="us-east-1",
    )
    _check_invariants(glue)
    assert glue.product_family == "AWS Glue"
    assert _attrs(glue)["servicename"] == "AWS Glue"
    assert _attrs(glue)["group"] == "ETL Flex Job Run"

    support = product_attributes(
        product_code="AWSSupportBusiness",
        usage_type="Dollar",
        operation="Support",
        region="us-east-1",
    )
    assert support.product_family == "Support"

    savings = product_attributes(
        product_code="ComputeSavingsPlans",
        usage_type="ComputeSP:1yrNoUpfront",
        operation="",
        region="",
    )
    assert savings.product_family == "Savings Plan"
    assert savings.location is None
    assert savings.location_type is None
    assert "region" not in _attrs(savings)

    marketplace = product_attributes(
        product_code="AcmeObservability12345",
        usage_type="MP:SoftwareUsage-Hrs",
        operation="",
        region="us-east-1",
        product_name="Acme Observability Pro",
    )
    _check_invariants(marketplace)
    assert marketplace.product_family is None
    assert marketplace.servicecode == "AcmeObservability12345"
    assert _attrs(marketplace) == {
        "product_name": "Acme Observability Pro",
        "region": "us-east-1",
    }


def test_unknown_instance_families_and_usages_are_safe() -> None:
    unknown_type = product_attributes(
        product_code="AmazonEC2",
        usage_type="BoxUsage:z9.huge",
        operation="RunInstances",
        region="us-east-1",
        instance_type="z9.huge",
    )
    _check_invariants(unknown_type)
    assert unknown_type.product_family == "Compute Instance"
    assert unknown_type.instance_family is None
    attrs = _attrs(unknown_type)
    assert attrs["instance_type_family"] == "z9"
    assert "physical_processor" not in attrs
    assert "vcpu" not in attrs
    assert "memory" not in attrs
    assert "storage" not in attrs

    unknown_usage = product_attributes(
        product_code="AmazonS3",
        usage_type="SomethingNew-Bytes",
        operation="Whatever",
        region="us-east-1",
    )
    _check_invariants(unknown_usage)
    assert unknown_usage.product_family is None
    assert _attrs(unknown_usage) == {
        "product_name": "Amazon Simple Storage Service",
        "region": "us-east-1",
        "servicename": "Amazon Simple Storage Service",
    }

    unknown_product = product_attributes(
        product_code="UnknownService",
        usage_type="Whatever",
        operation="",
        region="us-east-1",
    )
    _check_invariants(unknown_product)
    assert unknown_product.product_family is None
    assert unknown_product.servicecode == "UnknownService"


def test_rds_missing_engine_and_unknown_region_are_safe() -> None:
    result = product_attributes(
        product_code="AmazonRDS",
        usage_type="RDS:GP3-Storage",
        operation="CreateDBInstance",
        region="",
        volume_type="gp3",
    )
    _check_invariants(result)
    assert result.product_family == "Database Storage"
    assert result.location is None
    assert result.location_type is None
    attrs = _attrs(result)
    assert "database_engine" not in attrs
    assert "engine_code" not in attrs
    assert attrs["volume_type"] == "General Purpose-GP3"


@pytest.mark.parametrize(
    ("product_code", "usage_type", "region", "source"),
    [
        (
            "AmazonS3",
            "DataTransfer-Out-Bytes",
            "us-east-1",
            ("US East (N. Virginia)", "AWS Region", "us-east-1"),
        ),
        (
            "AmazonS3",
            "EU-DataTransfer-Out-Bytes",
            "eu-west-1",
            ("EU (Ireland)", "AWS Region", "eu-west-1"),
        ),
        *(
            (
                "AmazonCloudFront",
                f"{prefix}-DataTransfer-Out-Bytes",
                "us-east-1",
                (geography, "AWS Edge Location", None),
            )
            for prefix, geography in (
                ("AP", "Asia Pacific"),
                ("AU", "Australia"),
                ("CA", "Canada"),
                ("EU", "Europe"),
                ("IN", "India"),
                ("JP", "Japan"),
                ("ME", "Middle East"),
                ("SA", "South America"),
                ("US", "United States"),
                ("ZA", "South Africa"),
            )
        ),
    ],
)
def test_internet_egress_endpoints(
    product_code: str, usage_type: str, region: str, source: tuple[str, str, str | None]
) -> None:
    """Internet transfer goes from a region, or a CloudFront edge geography, to External."""
    result = product_attributes(
        product_code=product_code, usage_type=usage_type, operation="", region=region
    )
    assert result.internet_egress == (*source, "External", "Other", None)


def test_every_cloudfront_geography_has_an_egress_location() -> None:
    """A geography CURGen can bill must have a price-list name, or its rows lose their source."""
    assert {"US", *_CLOUDFRONT_EDGE_PREFIX_BY_REGION.values()} <= set(EDGE_GEOGRAPHIES)


@pytest.mark.parametrize(
    ("product_code", "usage_type", "region"),
    [
        ("AmazonEC2", "DataTransfer-Regional-Bytes", "us-east-1"),
        ("AmazonEC2", "USE1-USE2-AWS-Out-Bytes", "us-east-1"),
        ("AmazonEC2", "USE2-USE1-AWS-In-Bytes", "us-east-2"),
        ("AmazonS3", "TimedStorage-ByteHrs", "us-east-1"),
        ("AmazonCloudFront", "US-Requests-Tier2-HTTPS", "us-east-1"),
        # An unknown geography or a missing region is left blank rather than guessed.
        ("AmazonCloudFront", "XX-DataTransfer-Out-Bytes", "us-east-1"),
        ("AmazonS3", "DataTransfer-Out-Bytes", ""),
    ],
)
def test_other_usage_has_no_internet_endpoints(
    product_code: str, usage_type: str, region: str
) -> None:
    result = product_attributes(
        product_code=product_code, usage_type=usage_type, operation="", region=region
    )
    assert result.internet_egress is None
