"""Unit tests for the LineItem dataclass in curgen.pricing."""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from decimal import Decimal

import pytest

from curgen.pricing import LineItem, PricingLoader


class TestLineItemDataclass:
    """Test LineItem dataclass creation, immutability, and cost calculation."""

    def test_lineitem_creation_with_all_fields(self) -> None:
        """Verify LineItem can be constructed with all fields."""
        item = LineItem(
            usage_type="BoxUsage:t3.micro",
            operation="RunInstances",
            unit="Hrs",
            quantity=Decimal("1.0"),
            rate=Decimal("0.0104"),
            product_attributes={"instanceType": "t3.micro", "region": "us-east-1"},
        )
        assert item.usage_type == "BoxUsage:t3.micro"
        assert item.operation == "RunInstances"
        assert item.unit == "Hrs"
        assert item.quantity == Decimal("1.0")
        assert item.rate == Decimal("0.0104")
        assert item.product_attributes == {
            "instanceType": "t3.micro",
            "region": "us-east-1",
        }

    def test_lineitem_default_product_attributes(self) -> None:
        """Verify product_attributes defaults to empty dictionary."""
        item = LineItem(
            usage_type="EBS:VolumeUsage.gp3",
            operation="CreateVolume",
            unit="GB-Mo",
            quantity=Decimal("100"),
            rate=Decimal("0.08"),
        )
        assert item.product_attributes == {}

    def test_lineitem_is_frozen(self) -> None:
        """Verify LineItem is immutable (frozen dataclass)."""
        item = LineItem(
            usage_type="BoxUsage:t3.micro",
            operation="RunInstances",
            unit="Hrs",
            quantity=Decimal("1.0"),
            rate=Decimal("0.0104"),
        )
        with pytest.raises((FrozenInstanceError, AttributeError)):
            item.quantity = Decimal("2.0")  # type: ignore[misc]

        with pytest.raises((FrozenInstanceError, AttributeError)):
            item.rate = Decimal("0.02")  # type: ignore[misc]

    def test_cost_calculation_exact_decimal(self) -> None:
        """Verify cost calculation preserves Decimal precision without float inaccuracies."""
        item = LineItem(
            usage_type="BoxUsage:m5.large",
            operation="RunInstances",
            unit="Hrs",
            quantity=Decimal("3"),
            rate=Decimal("0.096"),
        )
        # 3 * 0.096 = 0.288
        assert item.cost == Decimal("0.288")
        assert isinstance(item.cost, Decimal)

    def test_cost_calculation_zero_quantity(self) -> None:
        """Verify cost calculation with zero quantity."""
        item = LineItem(
            usage_type="BoxUsage:t3.micro",
            operation="RunInstances",
            unit="Hrs",
            quantity=Decimal("0"),
            rate=Decimal("0.0104"),
        )
        assert item.cost == Decimal("0")

    def test_cost_calculation_zero_rate(self) -> None:
        """Verify cost calculation with zero rate."""
        item = LineItem(
            usage_type="DataTransfer-In-Bytes",
            operation="",
            unit="GB",
            quantity=Decimal("500"),
            rate=Decimal("0"),
        )
        assert item.cost == Decimal("0")

    def test_cost_calculation_fractional_quantity(self) -> None:
        """Verify cost calculation with fractional hours or units."""
        item = LineItem(
            usage_type="TimedStorage-ByteHrs",
            operation="StandardStorage",
            unit="GB-Mo",
            quantity=Decimal("0.0333333333"),
            rate=Decimal("0.023"),
        )
        expected = Decimal("0.0333333333") * Decimal("0.023")
        assert item.cost == expected


class TestSummingWrappers:
    """Verify all 22 price_* methods and their get_*_hourly_price wrappers."""

    @pytest.fixture
    def pricing_loader(self) -> PricingLoader:
        return PricingLoader()

    def test_22_wrappers_delegate_to_price_methods(self, pricing_loader: PricingLoader) -> None:
        """Assert that all 22 get_* methods match _sum_line_items(price_*)."""
        calls: list[tuple[str, list[LineItem], float]] = [
            (
                "ec2",
                pricing_loader.price_ec2("ec2", "us-east-1", "m5.large"),
                pricing_loader.get_hourly_price("ec2", "us-east-1", "m5.large"),
            ),
            (
                "lambda",
                pricing_loader.price_lambda(128, "us-east-1"),
                pricing_loader.get_lambda_hourly_price(128, "us-east-1"),
            ),
            (
                "dynamodb",
                pricing_loader.price_dynamodb("PROVISIONED", 5, 5, 1.0, "us-east-1"),
                pricing_loader.get_dynamodb_hourly_price("PROVISIONED", 5, 5, 1.0, "us-east-1"),
            ),
            (
                "ebs",
                pricing_loader.price_ebs("gp3", 100, 3000, 125, "us-east-1"),
                pricing_loader.get_ebs_hourly_price("gp3", 100, 3000, 125, "us-east-1"),
            ),
            (
                "elb",
                pricing_loader.price_elb("application", "us-east-1"),
                pricing_loader.get_elb_hourly_price("application", "us-east-1"),
            ),
            (
                "eks_cluster",
                pricing_loader.price_eks_cluster("us-east-1"),
                pricing_loader.get_eks_cluster_hourly_price("us-east-1"),
            ),
            (
                "eks_nodegroup",
                pricing_loader.price_eks_nodegroup("m5.large", 3, "us-east-1"),
                pricing_loader.get_eks_nodegroup_hourly_price("m5.large", 3, "us-east-1"),
            ),
            (
                "ecs_fargate",
                pricing_loader.price_ecs_fargate(1.0, 2.0, "us-east-1"),
                pricing_loader.get_ecs_fargate_hourly_price(1.0, 2.0, "us-east-1"),
            ),
            (
                "ecs_service",
                pricing_loader.price_ecs_service("256", "512", 2, "FARGATE", "us-east-1"),
                pricing_loader.get_ecs_service_hourly_price(
                    "256", "512", 2, "FARGATE", "us-east-1"
                ),
            ),
            (
                "opensearch",
                pricing_loader.price_opensearch("m5.large.search", 2, 100, "us-east-1"),
                pricing_loader.get_opensearch_hourly_price("m5.large.search", 2, 100, "us-east-1"),
            ),
            (
                "elasticache",
                pricing_loader.price_elasticache("cache.t3.micro", "redis", 2, "us-east-1"),
                pricing_loader.get_elasticache_hourly_price(
                    "cache.t3.micro", "redis", 2, "us-east-1"
                ),
            ),
            (
                "redshift",
                pricing_loader.price_redshift("dc2.large", 2, "us-east-1"),
                pricing_loader.get_redshift_hourly_price("dc2.large", 2, "us-east-1"),
            ),
            (
                "rds",
                pricing_loader.price_rds(
                    "postgres", "db.m5.large", 100, "gp3", multi_az=True, region="us-east-1"
                ),
                pricing_loader.get_rds_hourly_price(
                    "postgres", "db.m5.large", 100, "gp3", multi_az=True, region="us-east-1"
                ),
            ),
            (
                "sqs",
                pricing_loader.price_sqs(True, 1_000_000, "us-east-1"),
                pricing_loader.get_sqs_hourly_price(True, 1_000_000, "us-east-1"),
            ),
            (
                "s3",
                pricing_loader.price_s3("STANDARD", 500.0, "us-east-1"),
                pricing_loader.get_s3_hourly_price("STANDARD", 500.0, "us-east-1"),
            ),
            (
                "sns",
                pricing_loader.price_sns(500_000, "us-east-1", fifo_topic=False),
                pricing_loader.get_sns_hourly_price(500_000, "us-east-1", fifo_topic=False),
            ),
            (
                "natgateway",
                pricing_loader.price_natgateway(10.0, "us-east-1"),
                pricing_loader.get_natgateway_hourly_price(10.0, "us-east-1"),
            ),
            (
                "cloudwatchlogs",
                pricing_loader.price_cloudwatchlogs(50.0, 10.0, "us-east-1"),
                pricing_loader.get_cloudwatchlogs_hourly_price(50.0, 10.0, "us-east-1"),
            ),
            (
                "cloudfront",
                pricing_loader.price_cloudfront(100_000, 50.0, "us-east-1"),
                pricing_loader.get_cloudfront_hourly_price(100_000, 50.0, "us-east-1"),
            ),
            (
                "kms",
                pricing_loader.price_kms("SYMMETRIC_DEFAULT", 50_000, "us-east-1"),
                pricing_loader.get_kms_hourly_price("SYMMETRIC_DEFAULT", 50_000, "us-east-1"),
            ),
            (
                "apigateway",
                pricing_loader.price_apigateway("REST", 100_000, "us-east-1"),
                pricing_loader.get_apigateway_hourly_price("REST", 100_000, "us-east-1"),
            ),
            (
                "secretsmanager",
                pricing_loader.price_secretsmanager(10_000, "us-east-1"),
                pricing_loader.get_secretsmanager_hourly_price(10_000, "us-east-1"),
            ),
        ]

        assert len(calls) == 22, f"Expected 22 methods, got {len(calls)}"

        for name, items, float_val in calls:
            assert isinstance(items, list), f"{name}: expected list"
            assert len(items) >= 1, f"{name}: expected at least one line item"
            for it in items:
                assert isinstance(it, LineItem), f"{name}: expected LineItem"
                assert isinstance(it.quantity, Decimal)
                assert isinstance(it.rate, Decimal)
                assert isinstance(it.cost, Decimal)
            summed_float = float(sum((it.cost for it in items), Decimal("0")))
            assert summed_float == float_val, (
                f"{name}: sum {summed_float} != get_* value {float_val}"
            )

    def test_price_hourly_alias(self, pricing_loader: PricingLoader) -> None:
        """Assert price_hourly is an alias for price_ec2."""
        items1 = pricing_loader.price_ec2("ec2", "us-east-1", "m5.large")
        items2 = pricing_loader.price_hourly("ec2", "us-east-1", "m5.large")
        assert items1 == items2
