"""Tests for vendor-neutral FOCUS meter labels on priced line items.

``SkuMeter``, ``SkuId`` and ``SkuPriceId`` are built from the meter, so every
``LineItem`` a ``price_*`` method returns must carry one, and two services that
share an AWS usage type must not share it.
"""

from __future__ import annotations

import pytest

from curgen.pricing import LineItem, PricingLoader, default_focus_meter

# Representative usage types from all priced services, grouped by service.
# Region prefixes are included where AWS varies the spelling by region.
METER_CASES: list[tuple[str, str]] = [
    # EC2 (and EKS node groups, which bill as EC2).
    ("BoxUsage:m5.large", "Compute Usage"),
    ("USW2-BoxUsage:m5.large", "Compute Usage"),
    # Lambda.
    ("Request", "API Requests"),
    ("Lambda-GB-Second", "Compute Usage"),
    # DynamoDB.
    ("ReadCapacityUnit-Hrs", "Read Capacity Units"),
    ("WriteCapacityUnit-Hrs", "Write Capacity Units"),
    ("ReadRequestUnits", "Read Request Units"),
    ("WriteRequestUnits", "Write Request Units"),
    ("TimedStorage-ByteHrs", "Object Storage"),
    # EBS.
    ("EBS:VolumeUsage.gp3", "Block Volume Usage"),
    ("EBS:VolumeP-IOPS.gp3", "Provisioned IOPS"),
    ("EBS:VolumeP-Throughput.gp3", "Provisioned Throughput"),
    # ELB.
    ("LoadBalancerUsage", "Load Balancer Usage"),
    ("LCUUsage", "Load Balancer Capacity Units"),
    ("EU-LCUUsage", "Load Balancer Capacity Units"),
    ("EU-BoxUsage:m5.large", "Compute Usage"),
    # EKS control plane.
    ("USE1-AmazonEKS-Hours:perCluster", "Cluster Usage"),
    # ECS Fargate.
    ("USE1-Fargate-vCPU-Hours:perCPU", "vCPU Usage"),
    ("USE1-Fargate-GB-Hours", "Memory Usage"),
    # OpenSearch.
    ("ESInstance:m5.large", "Compute Usage"),
    ("ES:GP3-Storage", "Storage"),
    ("ES:PIOPS-Storage", "Storage"),
    # ElastiCache.
    ("NodeUsage:cache.t3.micro", "Compute Usage"),
    # Redshift.
    ("Node:dc2.large", "Compute Usage"),
    # RDS.
    ("InstanceUsage:db.m5.large", "Compute Usage"),
    ("Multi-AZUsage:db.m5.large", "Compute Usage"),
    ("RDS:GP3-Storage", "Storage"),
    ("RDS:PIOPS-Storage", "Storage"),
    ("RDS:GP3-PIOPS", "Provisioned IOPS"),
    ("RDS:ChargedBackupUsage", "Backup Storage"),
    # SQS.
    ("Requests-RBP", "API Requests"),
    ("Requests-FIFO-Tier1", "API Requests"),
    # S3.
    ("TimedStorage-SIA-ByteHrs", "Object Storage"),
    ("Requests-Tier1", "API Requests"),
    ("DataTransfer-Out-Bytes", "Data Transfer"),
    # SNS.
    ("F-Request-Tier1", "API Requests"),
    # NAT Gateway.
    ("NatGateway-Hours", "Network Connectivity"),
    ("NatGateway-Bytes", "Data Transfer"),
    # Amazon VPC.
    ("USE1-PublicIPv4:InUseAddress", "Public IPv4 Address"),
    ("USE1-PublicIPv4:IdleAddress", "Public IPv4 Address"),
    ("USE1-VpcEndpoint-Hours", "Network Connectivity"),
    ("USE1-VpcEndpoint-Bytes", "Data Transfer"),
    ("USE1-TransitGateway-Hours", "Network Connectivity"),
    ("USE1-TransitGateway-Bytes", "Data Transfer"),
    # CloudWatch Logs. The storage meter is passed explicitly at construction
    # because TimedStorage-ByteHrs is shared with S3 and DynamoDB.
    ("DataProcessing-Bytes", "Log Ingestion"),
    # CloudFront.
    ("Requests-Tier2-HTTPS", "API Requests"),
    # KMS.
    ("us-east-1-KMS-Keys", "Key Storage"),
    ("us-east-1-KMS-Requests", "API Requests"),
    ("us-east-1-KMS-Requests-Asymmetric", "API Requests"),
    # API Gateway.
    ("USE1-ApiGatewayMessage", "Message Units"),
    ("USE1-ApiGatewayMinute", "Connection Minutes"),
    ("USE1-ApiGatewayRequest", "API Requests"),
    ("USE1-ApiGatewayHttpRequest", "API Requests"),
    ("USE1-ApiGatewayHttpApi", "API Requests"),
    # Secrets Manager.
    ("USE1-AWSSecretsManager-Secrets", "Secret Storage"),
    ("USE1-AWSSecretsManagerAPIRequest", "API Requests"),
    # Bedrock. The offers spell these as hyphen, underscore and camel case.
    ("USE1-Nova20Lite-input-tokens", "Input Tokens"),
    ("USE1-Nova20Lite-output-tokens", "Output Tokens"),
    ("USE1-Nova20Lite-cache-read-tokens", "Cache Read Input Tokens"),
    ("USE1-Nova20Lite-cache-write-tokens", "Cache Write Input Tokens"),
    ("USE1-Nova2.0Lite-cache-read-input-token-count", "Cache Read Input Tokens"),
    ("APN1-MP:APN1_CacheWriteInputTokenCount-Units", "Cache Write Input Tokens"),
    ("USE1-X_input_tokens_standard-Units", "Input Tokens"),
    ("USE1-X_OutputTokenCount-Units", "Output Tokens"),
    ("USE1-X-MillionBatchOutputTokens-Units", "Output Tokens"),
    ("USE1-X_output_tokens_global_standard-Units", "Output Tokens"),
]


@pytest.fixture(scope="module")
def pricing_loader() -> PricingLoader:
    """One loader; all tests only read the pinned pricing snapshot."""
    return PricingLoader()


class TestDefaultFocusMeter:
    """The usage-type-to-meter mapping itself."""

    @pytest.mark.parametrize(("usage_type", "expected"), METER_CASES)
    def test_usage_type_maps_to_focus_meter(self, usage_type: str, expected: str) -> None:
        """Every service family gets a stable, vendor-neutral label."""
        assert default_focus_meter(usage_type) == expected

    def test_unknown_usage_type_is_non_empty_and_stable(self) -> None:
        """Unknown or empty usage types still get a usable meter label."""
        for usage_type in ("", "TotallyNewUsageType", "future-service-hours"):
            assert default_focus_meter(usage_type) == "Usage"


def _price_calls(loader: PricingLoader) -> list[tuple[str, list[LineItem]]]:
    """Invoke every public ``price_*`` method with minimal valid arguments."""
    return [
        ("price_ec2", loader.price_ec2("ec2", "us-east-1", "m5.large")),
        ("price_hourly", loader.price_hourly("ec2", "us-east-1", "m5.large")),
        ("price_lambda", loader.price_lambda(128, "us-east-1")),
        (
            "price_dynamodb_provisioned",
            loader.price_dynamodb("PROVISIONED", 5, 5, 1.0, "us-east-1"),
        ),
        (
            "price_dynamodb_on_demand",
            loader.price_dynamodb("PAY_PER_REQUEST", 5, 5, 1.0, "us-east-1"),
        ),
        ("price_ebs", loader.price_ebs("gp3", 100, 3000, 125, "us-east-1")),
        ("price_elb", loader.price_elb("application", "us-east-1", 10.0)),
        ("price_eks_cluster", loader.price_eks_cluster("us-east-1")),
        ("price_eks_nodegroup", loader.price_eks_nodegroup(["m5.large"], 3, "us-east-1")),
        ("price_ecs_fargate", loader.price_ecs_fargate("1024", "2048", "us-east-1")),
        ("price_ecs_service", loader.price_ecs_service("256", "512", 2, "FARGATE", "us-east-1")),
        (
            "price_opensearch",
            loader.price_opensearch("m5.large.search", 2, 100, "us-east-1"),
        ),
        (
            "price_elasticache",
            loader.price_elasticache("cache.t3.micro", "redis", 2, "us-east-1"),
        ),
        ("price_redshift", loader.price_redshift("dc2.large", 2, "us-east-1")),
        (
            "price_rds",
            loader.price_rds(
                "postgres",
                "db.m5.large",
                100,
                "gp3",
                iops=4000,
                multi_az=True,
                region="us-east-1",
                backup_storage_gb=25.0,
            ),
        ),
        ("price_sqs", loader.price_sqs(True, 1_000_000, "us-east-1")),
        (
            "price_s3",
            loader.price_s3(
                "STANDARD",
                500.0,
                "us-east-1",
                put_requests=1_000,
                get_requests=2_000,
                data_transfer_gb=10.0,
            ),
        ),
        ("price_sns", loader.price_sns(500_000, "us-east-1", fifo_topic=False)),
        ("price_natgateway", loader.price_natgateway(10.0, "us-east-1")),
        ("price_public_ipv4", loader.price_public_ipv4("idle", "us-east-1")),
        ("price_vpc_endpoint", loader.price_vpc_endpoint(2, 10.0, "us-east-1")),
        (
            "price_transit_gateway_attachment",
            loader.price_transit_gateway_attachment(10.0, "us-east-1"),
        ),
        ("price_cloudwatchlogs", loader.price_cloudwatchlogs(50.0, 10.0, "us-east-1")),
        ("price_cloudwatch_metrics", loader.price_cloudwatch_metrics(50, 1_000, 2_000)),
        ("price_cloudwatch_alarm", loader.price_cloudwatch_alarm("standard", 2)),
        ("price_cloudwatch_dashboard", loader.price_cloudwatch_dashboard(60)),
        ("price_cloudfront", loader.price_cloudfront(100_000, 50.0, "us-east-1")),
        ("price_kms", loader.price_kms("SYMMETRIC_DEFAULT", 50_000, "us-east-1")),
        ("price_apigateway_rest", loader.price_apigateway("REST", 100_000, "us-east-1")),
        (
            "price_apigateway_websocket",
            loader.price_apigateway("WEBSOCKET", 100_000, "us-east-1"),
        ),
        ("price_secretsmanager", loader.price_secretsmanager(10_000, "us-east-1")),
        ("price_athena_workgroup", loader.price_athena_workgroup(10.0, "us-east-1")),
        (
            "price_athena_capacity_reservation",
            loader.price_athena_capacity_reservation(4, "us-east-1"),
        ),
        ("price_glue_job", loader.price_glue_job("FLEX", 600, "us-east-1")),
        ("price_glue_crawler", loader.price_glue_crawler(20, "us-east-1")),
        ("price_glue_catalog", loader.price_glue_catalog(1_000, 1_000, "us-east-1")),
        (
            "price_bedrock",
            loader.price_bedrock(
                "Amazon",
                "Nova 2.0 Lite",
                input_tokens_per_hour=1_000,
                output_tokens_per_hour=500,
                cache_read_tokens_per_hour=100,
                cache_write_tokens_per_hour=100,
                region="us-east-1",
            ),
        ),
    ]


class TestPricedLineItemMeters:
    """Every priced line item exposes a meter for FOCUS SKU identity."""

    def test_every_price_method_returns_metered_line_items(
        self, pricing_loader: PricingLoader
    ) -> None:
        calls = _price_calls(pricing_loader)
        assert len(calls) == 37, f"Expected all price_* entry points, got {len(calls)}"

        for name, items in calls:
            assert items, f"{name}: expected at least one line item"
            for item in items:
                assert item.meter.strip(), f"{name}: {item.usage_type!r} has an empty meter"
                assert item.meter == item.meter.strip(), f"{name}: meter must not be padded"

    def test_shared_usage_types_get_service_specific_meters(
        self, pricing_loader: PricingLoader
    ) -> None:
        """TimedStorage-ByteHrs is service-specific, not one global default."""
        dynamodb = pricing_loader.price_dynamodb("PROVISIONED", 5, 5, 1.0, "us-east-1")
        cloudwatch = pricing_loader.price_cloudwatchlogs(50.0, 10.0, "us-east-1")
        s3 = pricing_loader.price_s3("STANDARD", 500.0, "us-east-1")

        storage_items = [
            item for item in dynamodb if item.usage_type.endswith("TimedStorage-ByteHrs")
        ]
        assert len(storage_items) == 1
        assert storage_items[0].meter == "Storage"

        log_storage = [
            item for item in cloudwatch if item.usage_type.endswith("TimedStorage-ByteHrs")
        ]
        assert len(log_storage) == 1
        assert log_storage[0].meter == "Log Storage"

        object_storage = [item for item in s3 if item.usage_type.endswith("TimedStorage-ByteHrs")]
        assert len(object_storage) == 1
        assert object_storage[0].meter == "Object Storage"

    def test_ecs_service_preserves_task_meters(self, pricing_loader: PricingLoader) -> None:
        """Scaling Fargate task quantities keeps the vCPU and memory meters."""
        tasks = pricing_loader.price_ecs_fargate("1024", "2048", "us-east-1")
        service = pricing_loader.price_ecs_service("1024", "2048", 2, "FARGATE", "us-east-1")
        assert [item.meter for item in service] == [item.meter for item in tasks]
        assert {item.meter for item in service} == {"vCPU Usage", "Memory Usage"}
