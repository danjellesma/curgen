"""Tests for vendor-neutral FOCUS meter labels on priced line items.

Phase 1 wave 1B: every ``LineItem`` that
comes out of a ``price_*`` method must expose a FOCUS meter label so the
renderer can build ``SkuMeter``, ``SkuId`` and ``SkuPriceId`` without reading
AWS ``usage_type`` or ``operation`` (decision D0).
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from curgen.pricing import LineItem, PricingLoader, default_focus_meter

# Every distinct ``unit=`` spelling currently emitted by src/curgen/pricing.py.
# The mapping table below must exercise all of them.
ALL_UNITS = {
    "GB",
    "GB-Hours",
    "GB-Hrs",
    "GB-Mo",
    "GB-Second",
    "Hrs",
    "IOPS-Mo",
    "LCU-Hrs",
    "MBps-Mo",
    "Minutes",
    "ReadCapacityUnit-Hrs",
    "ReadRequestUnits",
    "Requests",
    "Tokens",
    "WriteCapacityUnit-Hrs",
    "WriteRequestUnits",
    "vCPU-Hours",
}

# Representative usage types from all priced services, grouped by service.
# Region prefixes are included where AWS varies the spelling by region.
METER_CASES: list[tuple[str, str, str]] = [
    # EC2 (and EKS node groups, which bill as EC2).
    ("BoxUsage:m5.large", "Compute Usage", "Hrs"),
    ("USW2-BoxUsage:m5.large", "Compute Usage", "Hrs"),
    # Lambda.
    ("Request", "API Requests", "Requests"),
    ("Lambda-GB-Second", "Compute Usage", "GB-Second"),
    # DynamoDB.
    ("ReadCapacityUnit-Hrs", "Read Capacity Units", "ReadCapacityUnit-Hrs"),
    ("WriteCapacityUnit-Hrs", "Write Capacity Units", "WriteCapacityUnit-Hrs"),
    ("ReadRequestUnits", "Read Request Units", "ReadRequestUnits"),
    ("WriteRequestUnits", "Write Request Units", "WriteRequestUnits"),
    ("TimedStorage-ByteHrs", "Object Storage", "GB-Hrs"),
    # EBS.
    ("EBS:VolumeUsage.gp3", "Block Volume Usage", "GB-Mo"),
    ("EBS:VolumeP-IOPS.gp3", "Provisioned IOPS", "IOPS-Mo"),
    ("EBS:VolumeP-Throughput.gp3", "Provisioned Throughput", "MBps-Mo"),
    # ELB.
    ("LoadBalancerUsage", "Load Balancer Usage", "Hrs"),
    ("LCUUsage", "Load Balancer Capacity Units", "LCU-Hrs"),
    ("EU-NLCUUsage", "Load Balancer Capacity Units", "LCU-Hrs"),
    ("EU-GLCUUsage", "Load Balancer Capacity Units", "LCU-Hrs"),
    # EKS control plane.
    ("AmazonEKS-Hours:perCluster", "Cluster Usage", "Hrs"),
    # ECS Fargate.
    ("Fargate-vCPU-Hours:perCPU", "vCPU Usage", "vCPU-Hours"),
    ("Fargate-GB-Hours", "Memory Usage", "GB-Hours"),
    # OpenSearch.
    ("ESInstance:m5.large.search", "Compute Usage", "Hrs"),
    ("ES:GP3-Storage", "Storage", "GB-Mo"),
    ("ES:PIOPS-Storage", "Storage", "GB-Mo"),
    # ElastiCache.
    ("NodeUsage:cache.t3.micro", "Compute Usage", "Hrs"),
    # Redshift.
    ("Node:dc2.large", "Compute Usage", "Hrs"),
    # RDS.
    ("InstanceUsage:db.m5.large", "Compute Usage", "Hrs"),
    ("Multi-AZUsage:db.m5.large", "Compute Usage", "Hrs"),
    ("RDS:GP3-Storage", "Storage", "GB-Mo"),
    ("RDS:PIOPS-Storage", "Storage", "GB-Mo"),
    ("RDS:GP3-PIOPS", "Provisioned IOPS", "IOPS-Mo"),
    ("RDS:ChargedBackupUsage", "Backup Storage", "GB-Mo"),
    # SQS.
    ("Requests-RBP", "API Requests", "Requests"),
    ("Requests-FIFO-Tier1", "API Requests", "Requests"),
    # S3.
    ("TimedStorage-SIA-ByteHrs", "Object Storage", "GB-Mo"),
    ("Requests-Tier1", "API Requests", "Requests"),
    ("DataTransfer-Out-Bytes", "Data Transfer", "GB"),
    # SNS.
    ("F-Request-Tier1", "API Requests", "Requests"),
    # NAT Gateway.
    ("NatGateway-Hours", "Network Connectivity", "Hrs"),
    ("NatGateway-Bytes", "Data Transfer", "GB"),
    # CloudWatch Logs. The storage meter is passed explicitly at construction
    # because TimedStorage-ByteHrs is shared with S3 and DynamoDB.
    ("DataProcessing-Bytes", "Log Ingestion", "GB"),
    # CloudFront.
    ("Requests-Tier2-HTTPS", "API Requests", "Requests"),
    # KMS.
    ("us-east-1-KMS-Keys", "Key Storage", "Hrs"),
    ("us-east-1-KMS-Requests", "API Requests", "Requests"),
    ("us-east-1-KMS-Requests-Asymmetric", "API Requests", "Requests"),
    # API Gateway.
    ("USE1-ApiGatewayMessage", "Message Units", "Requests"),
    ("USE1-ApiGatewayMinute", "Connection Minutes", "Minutes"),
    ("USE1-ApiGatewayRequest", "API Requests", "Requests"),
    ("USE1-ApiGatewayHttpRequest", "API Requests", "Requests"),
    # Secrets Manager.
    ("USE1-AWSSecretsManager-Secrets", "Secret Storage", "Hrs"),
    ("USE1-AWSSecretsManagerAPIRequest", "API Requests", "Requests"),
    # Bedrock. The offers spell these as hyphen, underscore and camel case.
    ("USE1-Nova20Lite-input-tokens", "Input Tokens", "Tokens"),
    ("USE1-Nova20Lite-output-tokens", "Output Tokens", "Tokens"),
    ("USE1-Nova20Lite-cache-read-tokens", "Cache Read Tokens", "Tokens"),
    ("USE1-Nova20Lite-cache-write-tokens", "Cache Write Tokens", "Tokens"),
    (
        "USE1-Nova2.0Lite-cache-read-input-token-count",
        "Cache Read Tokens",
        "Tokens",
    ),
    (
        "APN1-MP:APN1_CacheWriteInputTokenCount-Units",
        "Cache Write Tokens",
        "Tokens",
    ),
    ("USE1-X_input_tokens_standard-Units", "Input Tokens", "Tokens"),
    ("USE1-X_OutputTokenCount-Units", "Output Tokens", "Tokens"),
    ("USE1-X-MillionBatchOutputTokens-Units", "Output Tokens", "Tokens"),
    ("USE1-X_output_tokens_global_standard-Units", "Output Tokens", "Tokens"),
]


@pytest.fixture(scope="module")
def pricing_loader() -> PricingLoader:
    """One loader; all tests only read the pinned pricing snapshot."""
    return PricingLoader()


class TestDefaultFocusMeter:
    """The usage-type-to-meter mapping itself."""

    @pytest.mark.parametrize(("usage_type", "expected", "unit"), METER_CASES)
    def test_usage_type_maps_to_focus_meter(
        self, usage_type: str, expected: str, unit: str
    ) -> None:
        """Every service family gets a stable, vendor-neutral label."""
        assert default_focus_meter(usage_type) == expected
        assert unit in ALL_UNITS
        item = LineItem(
            usage_type=usage_type,
            operation="Test",
            unit=unit,
            quantity=Decimal("1"),
            rate=Decimal("0.01"),
        )
        assert item.meter == expected

    def test_meter_table_covers_every_emitted_unit(self) -> None:
        """The table exercises every distinct unit spelling in pricing.py."""
        assert {unit for _, _, unit in METER_CASES} == ALL_UNITS

    def test_region_prefix_does_not_change_the_meter(self) -> None:
        """USW2-/EU-/USE1- prefixes are AWS spelling, not a different meter."""
        assert default_focus_meter("BoxUsage:m5.large") == default_focus_meter(
            "USW2-BoxUsage:m5.large"
        )
        assert default_focus_meter("Requests-Tier1") == default_focus_meter("EU-Requests-Tier1")

    def test_unknown_usage_type_is_non_empty_and_stable(self) -> None:
        """Unknown or empty usage types still get a usable meter label."""
        for usage_type in ("", "TotallyNewUsageType", "future-service-hours"):
            meter = default_focus_meter(usage_type)
            assert meter == "Usage"
            assert default_focus_meter(usage_type) == meter

    def test_explicit_meter_wins(self) -> None:
        """An explicit meter is preserved instead of being derived."""
        item = LineItem(
            usage_type="BoxUsage:m5.large",
            operation="RunInstances",
            unit="Hrs",
            quantity=Decimal("1"),
            rate=Decimal("0.096"),
            meter="Custom Compute Meter",
        )
        assert item.meter == "Custom Compute Meter"

    def test_old_positional_and_keyword_shapes_still_work(self) -> None:
        """Adding meter after product_attributes keeps existing call sites valid."""
        positional = LineItem(
            "BoxUsage:m5.large",
            "RunInstances",
            "Hrs",
            Decimal("1"),
            Decimal("0.096"),
            {"region": "us-east-1"},
        )
        assert positional.meter == "Compute Usage"
        assert positional.product_attributes == {"region": "us-east-1"}

        keyword = LineItem(
            usage_type="EBS:VolumeUsage.gp3",
            operation="CreateVolume",
            unit="GB-Mo",
            quantity=Decimal("100"),
            rate=Decimal("0.08"),
        )
        assert keyword.meter == "Block Volume Usage"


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
        ("price_cloudwatchlogs", loader.price_cloudwatchlogs(50.0, 10.0, "us-east-1")),
        ("price_cloudfront", loader.price_cloudfront(100_000, 50.0, "us-east-1")),
        ("price_kms", loader.price_kms("SYMMETRIC_DEFAULT", 50_000, "us-east-1")),
        ("price_apigateway_rest", loader.price_apigateway("REST", 100_000, "us-east-1")),
        (
            "price_apigateway_websocket",
            loader.price_apigateway("WEBSOCKET", 100_000, "us-east-1"),
        ),
        ("price_secretsmanager", loader.price_secretsmanager(10_000, "us-east-1")),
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
        assert len(calls) == 26, f"Expected all price_* entry points, got {len(calls)}"

        for name, items in calls:
            assert items, f"{name}: expected at least one line item"
            for item in items:
                assert isinstance(item.meter, str), f"{name}: meter must be a string"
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
