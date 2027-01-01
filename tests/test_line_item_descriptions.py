"""Tests for the AWS-style CUR 2.0 line item descriptions.

Every wording rule in :mod:`curgen.line_item_descriptions` gets at least one
case, including the region-prefixed usage types AWS emits (``USW2-``, ``EU-``,
``USE1-`` and the full region name KMS uses) and the rows that fall back to the
Marketplace or generic wording.
"""

from __future__ import annotations

from typing import Any

import pytest

from curgen.line_item_descriptions import describe_usage, format_rate


@pytest.mark.parametrize(
    ("rate", "scale", "expected"),
    [
        (0.096, 1, "$0.096"),
        (0.08, 1, "$0.08"),
        (0.0, 1, "$0.00"),
        (0.0000166667, 1, "$0.0000166667"),
        (0.0000002, 1_000_000, "$0.20"),
        (32.7726, 1, "$32.7726"),
        (1.0, 1, "$1.00"),
        (0.000003, 1000, "$0.003"),
    ],
)
def test_format_rate(rate: float, scale: int, expected: str) -> None:
    assert format_rate(rate, scale) == expected


def _case(
    product_code: str,
    usage_type: str,
    rate: float,
    expected: str,
    *,
    operation: str = "RunInstances",
    pricing_unit: str = "Hrs",
    region: str = "us-east-1",
    **extra: str,
) -> tuple[dict[str, Any], str]:
    """Build one ``describe_usage`` keyword-argument dict and its expectation."""
    kwargs: dict[str, Any] = {
        "product_code": product_code,
        "usage_type": usage_type,
        "operation": operation,
        "pricing_unit": pricing_unit,
        "rate": rate,
        "region": region,
        **extra,
    }
    return kwargs, expected


_CASES: list[tuple[dict[str, Any], str]] = [
    # AmazonEC2 - On Demand instance hours, one case per operating system.
    _case(
        "AmazonEC2",
        "USW2-BoxUsage:m6i.4xlarge",
        0.096,
        "$0.096 per On Demand Linux m6i.4xlarge Instance Hour",
        region="us-west-2",
    ),
    _case(
        "AmazonEC2",
        "USE2-BoxUsage:m5.large",
        0.192,
        "$0.192 per On Demand Windows m5.large Instance Hour",
        operation="RunInstances:0002",
        region="us-east-2",
    ),
    _case(
        "AmazonEC2",
        "USE2-BoxUsage:c6i.xlarge",
        0.17,
        "$0.17 per On Demand RHEL c6i.xlarge Instance Hour",
        operation="RunInstances:0010",
        region="us-east-2",
    ),
    _case(
        "AmazonEC2",
        "EU-BoxUsage:t3.medium",
        0.0416,
        "$0.0416 per On Demand SUSE t3.medium Instance Hour",
        operation="RunInstances:000g",
        region="eu-west-1",
    ),
    _case(
        "AmazonEC2",
        "BoxUsage:m5.large",
        0.096,
        "$0.096 per On Demand Linux m5.large Instance Hour",
        operation="RunInstances:00g0",
    ),
    _case(
        "AmazonEC2",
        "BoxUsage",
        0.096,
        "$0.096 per On Demand Linux Instance Hour",
    ),
    _case(
        "AmazonEC2",
        "USE1-DedicatedUsage:m5.xlarge",
        0.276,
        "$0.276 per Dedicated Usage Windows m5.xlarge Instance Hour",
        operation="RunInstances:0002",
    ),
    _case(
        "AmazonEC2",
        "USW2-SpotUsage:m5.large",
        0.0321,
        "$0.0321 per Spot Linux m5.large Instance Hour",
        region="us-west-2",
    ),
    # AmazonEC2 - EBS storage, IOPS, throughput and snapshots.
    _case(
        "AmazonEC2",
        "USE1-EBS:VolumeUsage.gp3",
        0.08,
        "$0.08 per GB-month of General Purpose (gp3) provisioned storage - US East (N. Virginia)",
    ),
    _case(
        "AmazonEC2",
        "EBS:VolumeUsage",
        0.05,
        "$0.05 per GB-month of Magnetic provisioned storage - US East (Northern Virginia)",
    ),
    _case(
        "AmazonEC2",
        "USE2-EBS:VolumeUsage.piops",
        0.125,
        "$0.125 per GB-month of Provisioned IOPS SSD (io1) provisioned storage - US East (Ohio)",
        region="us-east-2",
    ),
    _case(
        "AmazonEC2",
        "EBS:VolumeUsage.xyz",
        0.07,
        "$0.07 per GB-month of xyz provisioned storage - US East (Northern Virginia)",
    ),
    _case(
        "AmazonEC2",
        "EBS:VolumeP-IOPS.gp3",
        0.005,
        "$0.005 per provisioned IOPS-month of gp3 - US East (N. Virginia)",
    ),
    _case(
        "AmazonEC2",
        "EBS:VolumeP-Throughput.gp3",
        40.96,
        "$0.04 per provisioned MiBps-month of gp3 - US East (N. Virginia)",
    ),
    _case(
        "AmazonEC2",
        "EBS:SnapshotUsage",
        0.05,
        "$0.05 per GB-Month of snapshot data stored",
    ),
    _case(
        "AmazonEC2",
        "USW2-EBS:SnapshotArchiveStorage",
        0.0125,
        "$0.0125 per GB-Month of snapshot archive data stored",
        region="us-west-2",
    ),
    _case(
        "AmazonEC2",
        "EBS:SnapshotArchiveRetrieval",
        0.03,
        "$0.03 per GB of snapshot archive data retrieved",
    ),
    _case(
        "AmazonEC2",
        "EBS:SnapshotArchiveEarlyDelete",
        0.0125,
        "$0.0125 per GB-Month of snapshot archive data deleted earlier than 90 days",
    ),
    # AmazonEC2 - NAT Gateway.
    _case(
        "AmazonEC2",
        "USE1-NatGateway-Hours",
        0.045,
        "$0.045 per NAT Gateway Hour",
    ),
    _case(
        "AmazonEC2",
        "USE1-NatGateway-Bytes",
        0.045,
        "$0.045 per GB Data Processed by NAT Gateways",
    ),
    # AmazonVPC.
    _case(
        "AmazonVPC",
        "USE1-PublicIPv4:InUseAddress",
        0.25,
        "$0.25 per In-use public IPv4 address per hour",
    ),
    _case(
        "AmazonVPC",
        "EU-PublicIPv4:IdleAddress",
        0.25,
        "$0.25 per Idle public IPv4 address per hour",
    ),
    _case("AmazonVPC", "USE1-VpcEndpoint-Hours", 0.25, "$0.25 per VPC Endpoint Hour"),
    _case(
        "AmazonVPC",
        "USE1-VpcEndpoint-Bytes",
        0.25,
        "$0.25 per GB Data Processed by VPC Endpoints",
    ),
    _case(
        "AmazonVPC",
        "USE1-TransitGateway-Hours",
        0.25,
        "$0.25 per Transit Gateway VPC Attachment Hour",
    ),
    _case(
        "AmazonVPC",
        "USE1-TransitGateway-Bytes",
        0.25,
        "$0.25 per GB Data Processed by Transit Gateway VPC Attachment",
    ),
    # AWSELB.
    _case(
        "AWSELB",
        "USE2-LoadBalancerUsage",
        0.0225,
        "$0.0225 per Application LoadBalancer-hour (or partial hour)",
        lb_type="application",
        region="us-east-2",
    ),
    _case(
        "AWSELB",
        "LoadBalancerUsage",
        0.025,
        "$0.025 per LoadBalancer-hour (or partial hour)",
        lb_type="classic",
    ),
    _case(
        "AWSELB",
        "LCUUsage",
        0.008,
        "$0.008 per used Application load balancer capacity unit-hour (or partial hour)",
        operation="LoadBalancing:Application",
    ),
    _case(
        "AWSELB",
        "LCUUsage",
        0.006,
        "$0.006 per used Network load balancer capacity unit-hour (or partial hour)",
        operation="LoadBalancing:Network",
    ),
    _case(
        "AWSELB",
        "LCUUsage",
        0.004,
        "$0.004 per used Gateway load balancer capacity unit-hour (or partial hour)",
        operation="LoadBalancing:Gateway",
    ),
    # Aurora: AWS mixes "$" and "USD", and names the engine on all but Standard storage and I/O.
    _case(
        "AmazonRDS",
        "Aurora:StorageUsage",
        0.10,
        "$0.10 per GB-month of consumed storage (Aurora)",
        operation="CreateDBInstance",
    ),
    _case(
        "AmazonRDS",
        "Aurora:StorageIOUsage",
        0.0000002,
        "$0.20 per 1 million I/O requests (Aurora)",
        operation="CreateDBInstance",
    ),
    _case(
        "AmazonRDS",
        "Aurora:IO-OptimizedStorageUsage",
        0.225,
        "USD 0.225 per GB-month of I/O-Optimized consumed storage (Aurora MySQL)",
        operation="CreateDBInstance:0016",
    ),
    _case(
        "AmazonRDS",
        "Aurora:IO-OptimizedStorageUsage",
        0.225,
        "USD 0.225 per GB-month of I/O-Optimized consumed storage (Aurora PostgreSQL)",
        operation="CreateDBInstance:0021",
    ),
    _case(
        "AmazonRDS",
        "Aurora:BackupUsage",
        0.021,
        "USD 0.021 per GB-month of backup storage exceeding free allocation for Aurora MySQL",
        operation="CreateDBInstance:0016",
    ),
    _case(
        "AmazonRDS",
        "Aurora:BackupUsage",
        0.021,
        "USD 0.021 per GB-month of backup storage exceeding free allocation for Aurora PostgreSQL",
        operation="CreateDBInstance:0021",
    ),
    _case(
        "AmazonRDS",
        "Aurora:ServerlessV2Usage",
        0.12,
        "USD 0.12 per Aurora Capacity Unit hour running Aurora MySQL Serverless v2",
        operation="CreateDBInstance:0016",
    ),
    _case(
        "AmazonRDS",
        "Aurora:ServerlessV2Usage",
        0.12,
        "USD 0.12 per Aurora Capacity Unit hour running Aurora PostgreSQL Serverless v2",
        operation="CreateDBInstance:0021",
    ),
    _case(
        "AmazonRDS",
        "Aurora:ServerlessV2IOOptimizedUsage",
        0.16,
        "USD 0.16 per Aurora Capacity Unit hour running Aurora MySQL Serverless v2 IO-Optimized",
        operation="CreateDBInstance:0016",
    ),
    _case(
        "AmazonRDS",
        "Aurora:ServerlessV2IOOptimizedUsage",
        0.16,
        "USD 0.16 per Aurora Capacity Unit hour running Aurora PostgreSQL Serverless v2 IO-Optimized",
        operation="CreateDBInstance:0021",
    ),
    _case(
        "AmazonRDS",
        "InstanceUsage:db.r6g.large",
        0.26,
        "$0.26 per RDS db.r6g.large Single-AZ instance hour (or partial hour) running Aurora MySQL",
        operation="CreateDBInstance:0016",
    ),
    _case(
        "AmazonRDS",
        "InstanceUsage:db.r6g.large",
        0.26,
        "$0.26 per RDS db.r6g.large Single-AZ instance hour (or partial hour) running Aurora PostgreSQL",
        operation="CreateDBInstance:0021",
    ),
    _case(
        "AmazonRDS",
        "InstanceUsageIOOptimized:db.r6g.large",
        0.338,
        "USD 0.338 per RDS db.r6g.large IO-optimized Single-AZ instance hour (or partial hour) running Aurora MySQL.",
        operation="CreateDBInstance:0016",
    ),
    _case(
        "AmazonRDS",
        "InstanceUsageIOOptimized:db.r6g.large",
        0.338,
        "USD 0.338 per RDS db.r6g.large IO-optimized Single-AZ instance hour (or partial hour) running Aurora PostgreSQL.",
        operation="CreateDBInstance:0021",
    ),
    # AmazonRDS - instances, backups, storage and provisioned IOPS.
    _case(
        "AmazonRDS",
        "USE1-InstanceUsage:db.m5.large",
        0.24,
        "$0.24 per RDS db.m5.large Single-AZ instance hour (or partial hour)",
    ),
    _case(
        "AmazonRDS",
        "USE1-InstanceUsage:db.m5.xl",
        0.24,
        "$0.24 per RDS db.m5.large Single-AZ instance hour (or partial hour)",
        instance_type="db.m5.large",
    ),
    _case(
        "AmazonRDS",
        "USW2-Multi-AZUsage:db.m5.large",
        0.48,
        "$0.48 per RDS db.m5.large Multi-AZ instance hour (or partial hour)",
        region="us-west-2",
    ),
    _case(
        "AmazonRDS",
        "RDS:ChargedBackupUsage",
        0.095,
        "$0.095 per GB-month of backup storage exceeding free allocation - US East (N. Virginia)",
    ),
    _case(
        "AmazonRDS",
        "USE1-RDS:GP3-Storage",
        0.115,
        "$0.115 per GB-month of provisioned gp3 storage",
    ),
    _case(
        "AmazonRDS",
        "RDS:Multi-AZ-GP3-Storage",
        0.23,
        "$0.23 per GB-month of provisioned gp3 storage for Multi-AZ deployments",
    ),
    _case(
        "AmazonRDS",
        "RDS:PIOPS-Storage-IO2",
        0.125,
        "$0.125 per GB-month of provisioned io2 storage",
    ),
    _case(
        "AmazonRDS",
        "RDS:GP3-PIOPS",
        0.02,
        "$0.02 per IOPS-month of provisioned gp3 IOPS",
    ),
    _case(
        "AmazonRDS",
        "RDS:Multi-AZ-IO2-PIOPS",
        0.25,
        "$0.25 per IOPS-month of provisioned io2 IOPS for Multi-AZ deployments",
    ),
    # AmazonElastiCache.
    _case(
        "AmazonElastiCache",
        "EU-NodeUsage:cache.r6g.large",
        0.156,
        "$0.156 per cache.r6g.large node-hour (or partial hour)",
        region="eu-west-1",
    ),
    # AmazonRedshift.
    _case(
        "AmazonRedshift",
        "USE1-Node:ra3.4xlarge",
        1.086,
        "$1.086 per ra3.4xlarge node-hour (or partial hour)",
    ),
    # AmazonES.
    _case(
        "AmazonES",
        "USE1-ESInstance:m5.large",
        0.167,
        "$0.167 per m5.large.search instance hour (or partial hour)",
        instance_type="m5.large.search",
    ),
    _case(
        "AmazonES",
        "ES:GP3-Storage",
        0.122,
        "$0.122 per GB-month of gp3 storage",
    ),
    _case(
        "AmazonES",
        "ES:PIOPS-Storage",
        0.135,
        "$0.135 per GB-month of Provisioned IOPS storage",
    ),
    # AmazonEKS.
    _case(
        "AmazonEKS",
        "USE1-AmazonEKS-Hours:perCluster",
        0.10,
        "$0.10 per hour per Amazon EKS cluster",
        operation="CreateOperation",
    ),
    # AmazonECS.
    _case(
        "AmazonECS",
        "USE1-Fargate-vCPU-Hours:perCPU",
        0.04048,
        "$0.04048 per vCPU-hour for AWS Fargate",
    ),
    _case(
        "AmazonECS",
        "USE1-Fargate-GB-Hours",
        0.004445,
        "$0.004445 per GB-hour for AWS Fargate",
    ),
    _case(
        "AmazonECS",
        "USE1-Fargate-EphemeralStorage-GB-Hours",
        0.000111,
        "$0.000111 per GB-hour of ephemeral storage for AWS Fargate",
    ),
    # AWSLambda.
    _case(
        "AWSLambda",
        "USE1-Lambda-GB-Second",
        0.0000166667,
        "$0.0000166667 per GB-second for AWS Lambda compute - US East (N. Virginia)",
    ),
    _case(
        "AWSLambda",
        "Request",
        0.0000002,
        "$0.20 per 1M requests for AWS Lambda - US East (N. Virginia)",
    ),
    # AmazonS3.
    _case(
        "AmazonS3",
        "USE1-TimedStorage-INT-FA-ByteHrs",
        0.023,
        "$0.023 per GB-month of Intelligent-Tiering storage - US East (N. Virginia)",
        storage_class="Intelligent-Tiering",
    ),
    _case(
        "AmazonS3",
        "Requests-Tier1",
        0.000005,
        "$0.005 per 1,000 PUT, COPY, POST, or LIST requests",
        pricing_unit="Requests",
    ),
    _case(
        "AmazonS3",
        "Requests-Tier2",
        0.0000004,
        "$0.0004 per 1,000 GET and all other requests",
        pricing_unit="Requests",
    ),
    _case(
        "AmazonS3",
        "USE1-DataTransfer-Out-Bytes",
        0.09,
        "$0.09 per GB data transfer out to the internet - US East (N. Virginia)",
        pricing_unit="GB",
    ),
    # AmazonDynamoDB.
    _case(
        "AmazonDynamoDB",
        "ReadCapacityUnit-Hrs",
        0.00013,
        "$0.00013 per hour for a provisioned read capacity unit",
    ),
    _case(
        "AmazonDynamoDB",
        "WriteCapacityUnit-Hrs",
        0.000065,
        "$0.000065 per hour for a provisioned write capacity unit",
    ),
    _case(
        "AmazonDynamoDB",
        "ReadRequestUnits",
        0.00000025,
        "$0.25 per million read request units",
        pricing_unit="ReadRequestUnits",
    ),
    _case(
        "AmazonDynamoDB",
        "WriteRequestUnits",
        0.000000125,
        "$0.125 per million write request units",
        pricing_unit="WriteRequestUnits",
    ),
    _case(
        "AmazonDynamoDB",
        "TimedStorage-ByteHrs",
        0.25,
        "$0.25 per GB-Month of table storage",
        pricing_unit="GB-Mo",
    ),
    _case(
        "AmazonDynamoDB",
        "IA-ReadCapacityUnit-Hrs",
        0.00016,
        "$0.00016 per hour for a provisioned IA read capacity unit",
    ),
    _case(
        "AmazonDynamoDB",
        "EU-IA-WriteRequestUnits",
        0.00000078,
        "$0.78 per million IA write request units",
        pricing_unit="WriteRequestUnits",
    ),
    _case(
        "AmazonDynamoDB",
        "USW2-IA-TimedStorage-ByteHrs",
        0.1,
        "$0.10 per GB-Month of IA table storage",
        pricing_unit="GB-Mo",
    ),
    # AmazonCloudWatch.
    _case(
        "AmazonCloudWatch",
        "USE1-DataProcessing-Bytes",
        0.50,
        "$0.50 per GB of log data ingested",
        pricing_unit="GB",
    ),
    _case(
        "AmazonCloudWatch",
        "TimedStorage-ByteHrs",
        0.03,
        "$0.03 per GB-month of log data stored",
        pricing_unit="GB-Mo",
    ),
    _case(
        "AmazonCloudWatch",
        "CW:MetricMonitorUsage",
        1.5,
        "$1.50 per metric-month - US East (N. Virginia)",
        pricing_unit="Metrics",
    ),
    _case(
        "AmazonCloudWatch",
        "USW2-CW:AlarmMonitorUsage",
        1.5,
        "$1.50 per alarm metric month (standard resolution) - US West (Oregon)",
        pricing_unit="Alarms",
        region="us-west-2",
    ),
    _case(
        "AmazonCloudWatch",
        "CW:HighResAlarmMonitorUsage",
        1.5,
        "$1.50 per alarm metric month (high resolution) - US East (N. Virginia)",
        pricing_unit="Alarms",
    ),
    _case(
        "AmazonCloudWatch",
        "CW:CompositeAlarmMonitorUsage",
        1.5,
        "$1.50 per composite alarm month - US East (N. Virginia)",
        pricing_unit="Alarms",
    ),
    _case(
        "AmazonCloudWatch",
        "CW:Requests",
        0.0015,
        "$1.50 per 1,000 requests",
        pricing_unit="Requests",
    ),
    _case(
        "AmazonCloudWatch",
        "EU-CW:Requests",
        0.0015,
        "$1.50 per 1,000 requests",
        pricing_unit="Requests",
        region="eu-west-1",
    ),
    _case(
        "AmazonCloudWatch",
        "USW2-CW:GMD-Metrics",
        0.0015,
        "$1.50 per 1,000 metrics requested using GetMetricData API - US West (Oregon)",
        pricing_unit="Metrics",
        region="us-west-2",
    ),
    _case(
        "AmazonCloudWatch",
        "DashboardsUsageHour",
        1.5,
        "$1.50 per Dashboard per Month (>50 metrics)",
        pricing_unit="Dashboards",
        region="",
    ),
    _case(
        "AmazonCloudWatch",
        "DashboardsUsageHour-Basic",
        1.5,
        "$1.50 per Dashboard per Month",
        pricing_unit="Dashboards",
        region="",
    ),
    # AmazonCloudFront - the geography comes from the edge prefix, when present.
    _case(
        "AmazonCloudFront",
        "EU-DataTransfer-Out-Bytes",
        0.085,
        "$0.085 per GB data transfer out - Europe & Israel",
        pricing_unit="GB",
        region="eu-west-1",
    ),
    _case(
        "AmazonCloudFront",
        "DataTransfer-Out-Bytes",
        0.085,
        "$0.085 per GB data transfer out",
        pricing_unit="GB",
    ),
    _case(
        "AmazonCloudFront",
        "US-Requests-Tier1",
        0.00000075,
        "$0.0075 per 10,000 HTTP requests - United States, Mexico, & Canada",
        pricing_unit="Requests",
    ),
    _case(
        "AmazonCloudFront",
        "AP-Requests-Tier2-HTTPS",
        0.0000012,
        "$0.012 per 10,000 HTTPS requests - Asia Pacific",
        pricing_unit="Requests",
        region="ap-southeast-1",
    ),
    # awskms - the region prefix is the full region name.
    _case(
        "awskms",
        "us-east-1-KMS-Keys",
        1.0,
        "$1.00 per customer managed KMS key version - US East (N. Virginia)",
        pricing_unit="Keys",
    ),
    _case(
        "awskms",
        "ap-southeast-2-KMS-Requests",
        0.0000003,
        "$0.003 per 10,000 requests - Asia Pacific (Sydney)",
        pricing_unit="Requests",
        region="ap-southeast-2",
    ),
    # AWSSecretsManager.
    _case(
        "AWSSecretsManager",
        "USE1-AWSSecretsManager-Secrets",
        0.40,
        "$0.40 per Secret",
        pricing_unit="Secrets",
    ),
    _case(
        "AWSSecretsManager",
        "USE1-AWSSecretsManagerAPIRequest",
        0.000005,
        "$0.05 per 10,000 API requests",
        pricing_unit="API Requests",
    ),
    # AWSQueueService.
    _case(
        "AWSQueueService",
        "Requests-RBP",
        0.0000004,
        "$0.40 per 1,000,000 Amazon SQS standard queue requests",
        pricing_unit="Requests",
    ),
    _case(
        "AWSQueueService",
        "Requests-FIFO-RBP",
        0.0000004,
        "$0.40 per 1,000,000 Amazon SQS FIFO queue requests",
        pricing_unit="Requests",
    ),
    # AmazonSNS.
    _case(
        "AmazonSNS",
        "Requests-Tier1",
        0.0000005,
        "$0.50 per 1,000,000 Amazon SNS API requests",
        pricing_unit="Requests",
    ),
    _case(
        "AmazonSNS",
        "F-Request-Tier1",
        0.0000005,
        "$0.50 per 1,000,000 Amazon SNS FIFO API requests",
        pricing_unit="Requests",
    ),
    # AmazonApiGateway.
    _case(
        "AmazonApiGateway",
        "USE1-ApiGatewayRequest",
        0.0000035,
        "$3.50 per million REST API requests",
        pricing_unit="Requests",
    ),
    _case(
        "AmazonApiGateway",
        "USE1-ApiGatewayHttpRequest",
        0.0000035,
        "$3.50 per million HTTP API requests",
        pricing_unit="Requests",
    ),
    _case(
        "AmazonApiGateway",
        "USE1-ApiGatewayMessage",
        0.000001,
        "$1.00 per million WebSocket messages",
        pricing_unit="Messages",
    ),
    _case(
        "AmazonApiGateway",
        "USE1-ApiGatewayMinute",
        0.00000025,
        "$0.25 per million WebSocket connection minutes",
        pricing_unit="Minutes",
    ),
    # AmazonBedrock - the model name comes from ``instance_type``.
    _case(
        "AmazonBedrock",
        "USE1-MP:USE1_OutputTokenCount-Units",
        0.000003,
        "$0.003 per 1K output tokens for anthropic.claude-3-5-sonnet",
        instance_type="anthropic.claude-3-5-sonnet",
        pricing_unit="Tokens",
    ),
    _case(
        "AmazonBedrock",
        "USE1-MP:USE1_InputTokenCount-Units",
        0.00000265,
        "$0.00265 per 1K input tokens for meta.llama3-70b-instruct-v1:0",
        instance_type="meta.llama3-70b-instruct-v1:0",
        pricing_unit="Tokens",
    ),
    # AmazonAthena - AWS words the same meter differently in some regions.
    _case(
        "AmazonAthena",
        "USE1-DataScannedInTB",
        5.0,
        "5.00 USD per Terabytes for DataScannedInTB in US East (N. Virginia)",
        pricing_unit="Terabytes",
    ),
    _case(
        "AmazonAthena",
        "MXC1-DataScannedInTB",
        5.25,
        "$5.25 per terabyte scanned per query in Mexico (Central)",
        pricing_unit="Terabytes",
        region="mx-central-1",
    ),
    _case(
        "AmazonAthena",
        "EU-ReservedCapacityInDPUHours",
        0.31,
        "0.31 USD per DPU-Hour for ReservedCapacityInDPUHours in EU (Ireland)",
        pricing_unit="DPU-Hour",
        region="eu-west-1",
    ),
    _case(
        "AmazonAthena",
        "EUC1-ReservedCapacityInDPUHours",
        0.35,
        "$0.35 per DPU-Hour for Data Processing Units (DPU) in hours in EU (Frankfurt)",
        pricing_unit="DPU-Hour",
        region="eu-central-1",
    ),
    # AWSGlue - likewise worded differently in some regions.
    _case(
        "AWSGlue",
        "USE1-ETL-DPU-Hour",
        0.44,
        "$0.44 per Data Processing Unit-Hour for AWS Glue ETL job",
        pricing_unit="DPU-Hour",
    ),
    _case(
        "AWSGlue",
        "APE2-ETL-DPU-Hour",
        0.44,
        "$0.44 per Data Processing Unit-Hour for AWS Glue ETL Job",
        pricing_unit="DPU-Hour",
        region="ap-east-2",
    ),
    _case(
        "AWSGlue",
        "USE1-ETL-Flex-DPU-Hour",
        0.29,
        "$0.29 per Data Processing Unit-Hour for AWS Glue Flex ETL job",
        pricing_unit="DPU-Hour",
    ),
    _case(
        "AWSGlue",
        "USE1-Crawler-DPU-Hour",
        0.44,
        "$0.44 per Data Processing Unit-Hour for AWS Glue crawler",
        pricing_unit="DPU-Hour",
    ),
    _case(
        "AWSGlue",
        "USE1-Catalog-Storage",
        0.00001,
        "$1 per 100,000 objects per month for AWS Glue Data Catalog storage",
        pricing_unit="Obj-Month",
    ),
    _case(
        "AWSGlue",
        "MXC1-Catalog-Storage",
        0.00001,
        "$1.00 per 100000 objects per month for AWS Glue Data catalog storage",
        pricing_unit="Obj-Month",
        region="mx-central-1",
    ),
    _case(
        "AWSGlue",
        "USE1-Catalog-Request",
        0.000001,
        "$1 per 1,000,000 requests for AWS Glue Data Catalog request",
        pricing_unit="Request",
    ),
    _case(
        "AWSGlue",
        "MEC1-Catalog-Request",
        0.000001,
        "USD1.0E-6 per Request for Catalog-Request:Request in Middle East (UAE)",
        operation="Request",
        pricing_unit="Request",
        region="me-central-1",
    ),
    # Marketplace - opaque product code plus a listing name.
    _case(
        "a1b2c3d4e5f6g7h8i9j0k1l2m",
        "MP:MonthlySubscription",
        29.0,
        "$29.00 per month for Acme Observability Pro",
        pricing_unit="Mo",
        product_name="Acme Observability Pro",
    ),
    _case(
        "x9y8z7w6v5",
        "USE1-MP:SoftwareUsage-Hrs",
        0.0123,
        "$0.0123 per hour for Example Vulnerability Scanner",
        product_name="Example Vulnerability Scanner",
    ),
    # Fallbacks - an unknown product code and an unrecognised usage type.
    _case(
        "MarsTelemetry",
        "MarsTelemetry-Requests",
        0.123,
        "$0.123 per Requests for MarsTelemetry-Requests - mars-north-1",
        pricing_unit="Requests",
        region="mars-north-1",
    ),
    _case(
        "AmazonEC2",
        "SomeUnsupportedUsage",
        0.05,
        "$0.05 per Hrs for SomeUnsupportedUsage - US East (N. Virginia)",
    ),
    _case(
        "AmazonEC2",
        "EBS:VolumeUsage.gp3",
        0.08,
        "$0.08 per GB-month of General Purpose (gp3) provisioned storage - mars-north-1",
        region="mars-north-1",
    ),
]

_CASE_IDS = [
    f"{kwargs['product_code']}-{kwargs['usage_type']}-{kwargs['operation']}"
    for kwargs, _expected in _CASES
]


@pytest.mark.parametrize(("kwargs", "expected"), _CASES, ids=_CASE_IDS)
def test_describe_usage(kwargs: dict[str, Any], expected: str) -> None:
    assert describe_usage(**kwargs) == expected


@pytest.mark.parametrize(
    "product_code",
    [
        "AWSELB",
        "AmazonRDS",
        "AmazonElastiCache",
        "AmazonRedshift",
        "AmazonES",
        "AmazonEKS",
        "AmazonECS",
        "AWSLambda",
        "AmazonS3",
        "AmazonDynamoDB",
        "AmazonCloudWatch",
        "AmazonCloudFront",
        "awskms",
        "AWSSecretsManager",
        "AWSQueueService",
        "AmazonSNS",
        "AmazonApiGateway",
        "AmazonBedrock",
        "AmazonAthena",
        "AWSGlue",
    ],
)
def test_unrecognised_usage_type_gets_the_generic_wording(product_code: str) -> None:
    """No product's rules may claim a meter they do not know, or drop the description."""
    description = describe_usage(
        product_code=product_code,
        usage_type="NewMeter",
        operation="",
        pricing_unit="Units",
        rate=0.05,
        region="us-east-1",
    )
    assert description == "$0.05 per Units for NewMeter - US East (N. Virginia)"


@pytest.mark.parametrize(
    ("usage_type", "rate", "expected"),
    [
        (
            "EBS:VolumeUsage.gp3",
            0.08,
            "$0.08 per GB-month of General Purpose (gp3) provisioned storage "
            "- US East (N. Virginia)",
        ),
        (
            "EBS:VolumeUsage.gp2",
            0.10,
            "$0.10 per GB-month of General Purpose SSD (gp2) provisioned storage "
            "- US East (Northern Virginia)",
        ),
        (
            "EBS:VolumeUsage.io1",
            0.125,
            "$0.125 per GB-month of Provisioned IOPS SSD (io1) provisioned storage "
            "- US East (Northern Virginia)",
        ),
        (
            "EBS:VolumeUsage.piops",
            0.125,
            "$0.125 per GB-month of Provisioned IOPS SSD (io1) provisioned storage "
            "- US East (Northern Virginia)",
        ),
        (
            "EBS:VolumeUsage.io2",
            0.125,
            "$0.125 per GB-month of Provisioned IOPS SSD (io2) provisioned storage "
            "- US East (Northern Virginia)",
        ),
        (
            "EBS:VolumeUsage.st1",
            0.045,
            "$0.045 per GB-month of Throughput Optimized HDD (st1) provisioned storage "
            "- US East (Northern Virginia)",
        ),
        (
            "EBS:VolumeUsage.sc1",
            0.015,
            "$0.015 per GB-month of Cold HDD (sc1) provisioned storage "
            "- US East (Northern Virginia)",
        ),
        (
            "EBS:VolumeUsage",
            0.05,
            "$0.05 per GB-month of Magnetic provisioned storage - US East (Northern Virginia)",
        ),
        (
            "EBS:VolumeP-IOPS.gp3",
            0.005,
            "$0.005 per provisioned IOPS-month of gp3 - US East (N. Virginia)",
        ),
        (
            "EBS:VolumeP-IOPS.piops",
            0.065,
            "$0.065 per IOPS-month provisioned - US East (Northern Virginia)",
        ),
        (
            "EBS:VolumeP-IOPS.io1",
            0.065,
            "$0.065 per IOPS-month provisioned - US East (Northern Virginia)",
        ),
        (
            "EBS:VolumeP-IOPS.io2",
            0.065,
            "$0.065 per IOPS-month provisioned (io2) - US East (Northern Virginia)",
        ),
    ],
)
def test_ebs_description_matches_aws_wording_for_every_volume_type(
    usage_type: str, rate: float, expected: str
) -> None:
    """Storage and IOPS wordings match AWS's published PriceDescription text."""
    assert (
        describe_usage(
            product_code="AmazonEC2",
            usage_type=usage_type,
            operation="CreateVolume",
            pricing_unit="GB-Mo",
            rate=rate,
            region="us-east-1",
        )
        == expected
    )


@pytest.mark.parametrize(
    ("region", "non_gp3_name", "gp3_name"),
    [
        ("us-east-1", "US East (Northern Virginia)", "US East (N. Virginia)"),
        ("us-east-2", "US East (Ohio)", "US East (Ohio)"),
        ("us-west-2", "US West (Oregon)", "US West (Oregon)"),
        ("eu-west-1", "EU (Ireland)", "EU (Ireland)"),
        ("eu-central-1", "EU (Frankfurt)", "EU (Frankfurt)"),
        ("ap-southeast-1", "Asia Pacific (Singapore)", "Asia Pacific (Singapore)"),
        ("ap-northeast-1", "Asia Pacific (Tokyo)", "Asia Pacific (Tokyo)"),
        ("sa-east-1", "South America (Sao Paulo)", "South America (Sao Paulo)"),
    ],
)
def test_ebs_region_spellings_for_required_regions(
    region: str, non_gp3_name: str, gp3_name: str
) -> None:
    """gp2 storage, gp3 storage and io1 IOPS use each required region's AWS spelling."""
    gp2 = describe_usage(
        product_code="AmazonEC2",
        usage_type="EBS:VolumeUsage.gp2",
        operation="CreateVolume",
        pricing_unit="GB-Mo",
        rate=0.10,
        region=region,
    )
    assert gp2 == (
        f"$0.10 per GB-month of General Purpose SSD (gp2) provisioned storage - {non_gp3_name}"
    )
    gp3 = describe_usage(
        product_code="AmazonEC2",
        usage_type="EBS:VolumeUsage.gp3",
        operation="CreateVolume",
        pricing_unit="GB-Mo",
        rate=0.08,
        region=region,
    )
    assert gp3 == (f"$0.08 per GB-month of General Purpose (gp3) provisioned storage - {gp3_name}")
    io1 = describe_usage(
        product_code="AmazonEC2",
        usage_type="EBS:VolumeP-IOPS.piops",
        operation="CreateVolume",
        pricing_unit="IOPS-Mo",
        rate=0.065,
        region=region,
    )
    assert io1 == f"$0.065 per IOPS-month provisioned - {non_gp3_name}"


@pytest.mark.parametrize(
    ("region", "non_gp3_name", "gp3_name"),
    [
        ("us-west-1", "US West (Northern California)", "US West (N. California)"),
        ("us-gov-east-1", "AWS GovCloud (US)", "AWS GovCloud (US-East)"),
        ("us-gov-west-1", "AWS GovCloud (US)", "AWS GovCloud (US-West)"),
        ("eu-central-2", "EU (Zurich)", "EU (Zurich)"),
    ],
)
def test_ebs_region_spelling_overrides(region: str, non_gp3_name: str, gp3_name: str) -> None:
    """AWS's legacy US, GovCloud and Zurich spellings differ between gp3 and other rows."""
    gp2 = describe_usage(
        product_code="AmazonEC2",
        usage_type="EBS:VolumeUsage.gp2",
        operation="CreateVolume",
        pricing_unit="GB-Mo",
        rate=0.10,
        region=region,
    )
    assert gp2.endswith(f" - {non_gp3_name}")
    gp3 = describe_usage(
        product_code="AmazonEC2",
        usage_type="EBS:VolumeUsage.gp3",
        operation="CreateVolume",
        pricing_unit="GB-Mo",
        rate=0.08,
        region=region,
    )
    assert gp3.endswith(f" - {gp3_name}")
    io1 = describe_usage(
        product_code="AmazonEC2",
        usage_type="EBS:VolumeP-IOPS.piops",
        operation="CreateVolume",
        pricing_unit="IOPS-Mo",
        rate=0.065,
        region=region,
    )
    assert io1.endswith(f" - {non_gp3_name}")


@pytest.mark.parametrize(
    ("region", "expected_name"),
    [
        ("eu-north-1", "EU (Stockholm)"),
        ("eu-south-1", "EU (Milan)"),
        ("eu-west-2", "EU (London)"),
        ("eu-west-3", "EU (Paris)"),
    ],
)
def test_ebs_base_region_names_match_aws_price_list(region: str, expected_name: str) -> None:
    """The remaining EBS base names use AWS's EU spelling for gp3 and non-gp3 rows."""
    for usage_type, rate in (("EBS:VolumeUsage.gp3", 0.08), ("EBS:VolumeUsage.gp2", 0.10)):
        description = describe_usage(
            product_code="AmazonEC2",
            usage_type=usage_type,
            operation="CreateVolume",
            pricing_unit="GB-Mo",
            rate=rate,
            region=region,
        )
        assert description.endswith(f" - {expected_name}")
