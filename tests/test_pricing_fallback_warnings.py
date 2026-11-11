"""Tests that pricing fallbacks produce warning logs."""

import logging

import pytest

from curgen.pricing import PricingLoader


@pytest.fixture
def pricing_loader() -> PricingLoader:
    return PricingLoader()


class TestPricingFallbackWarnings:
    """Verify that every pricing fallback path emits a warning log."""

    def test_unknown_ec2_instance_type_warns(
        self, pricing_loader: PricingLoader, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.WARNING):
            price = pricing_loader.get_hourly_price("ec2", "us-east-1", "x99.nonexistent")
        assert price == 0.10
        assert "fallback" in caplog.text.lower() or "default" in caplog.text.lower()

    def test_unknown_region_warns(
        self, pricing_loader: PricingLoader, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.WARNING):
            price = pricing_loader.get_hourly_price("ec2", "xx-nowhere-1", "t3.micro")
        assert price == 0.10
        assert "fallback" in caplog.text.lower() or "default" in caplog.text.lower()

    def test_known_instance_type_no_warning(
        self, pricing_loader: PricingLoader, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.WARNING):
            price = pricing_loader.get_hourly_price("ec2", "us-east-1", "t3.micro")
        assert price > 0
        assert "fallback" not in caplog.text.lower()

    def test_ebs_fallback_warns(
        self, pricing_loader: PricingLoader, caplog: pytest.LogCaptureFixture
    ) -> None:
        """EBS fallback after exception should warn."""
        # Set gb_month_price to a non-numeric string so float conversion fails
        original = pricing_loader.pricing_data
        pricing_loader.pricing_data = {
            "services": {
                "ebs": {
                    "us-east-1": {
                        "gp3": {"gb_month_price": "bad"},
                    },
                },
            },
        }
        with caplog.at_level(logging.WARNING):
            price = pricing_loader.get_ebs_hourly_price("gp3", 100, region="us-east-1")
        assert price > 0
        assert "fallback" in caplog.text.lower() or "default" in caplog.text.lower()
        assert pricing_loader.fallback_count == 1
        pricing_loader.pricing_data = original

    def test_lambda_invalid_price_is_recorded(
        self, pricing_loader: PricingLoader, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Lambda's exception-path fallback (invalid request price) should
        warn AND be counted -- previously it warned via a generic "Using base
        rate" message that never touched fallback recording.
        """
        original = pricing_loader.pricing_data
        pricing_loader.pricing_data = {
            "services": {
                "lambda": {
                    "us-east-1": {
                        "pricing": {"request_price_per_request": "bad"},
                    },
                },
            },
        }
        with caplog.at_level(logging.WARNING):
            price = pricing_loader.get_lambda_hourly_price(memory_mb=128, region="us-east-1")
        assert price > 0
        assert "fallback" in caplog.text.lower() or "default" in caplog.text.lower()
        assert pricing_loader.fallback_count == 1
        pricing_loader.pricing_data = original

    def test_rds_instance_price_fallback_warns(
        self, pricing_loader: PricingLoader, caplog: pytest.LogCaptureFixture
    ) -> None:
        """RDS with unknown instance class should warn about fallback."""
        with caplog.at_level(logging.WARNING):
            price = pricing_loader.get_rds_hourly_price(
                engine="mysql",
                db_instance_class="db.x99.nonexistent",
                allocated_storage=100,
                storage_type="gp2",
                region="us-east-1",
            )
        assert price > 0
        assert "fallback" in caplog.text.lower() or "default" in caplog.text.lower()

    def test_eks_nodegroup_fallback_warns(
        self, pricing_loader: PricingLoader, caplog: pytest.LogCaptureFixture
    ) -> None:
        """EKS node groups price from EC2; a bad EC2 row must still warn."""
        original = pricing_loader.pricing_data
        pricing_loader.pricing_data = {
            "services": {
                "ec2": {
                    "us-east-1": {
                        "t3.medium": {"hourly_price": "bad"},
                    },
                },
            },
        }
        with caplog.at_level(logging.WARNING):
            price = pricing_loader.get_eks_nodegroup_hourly_price(
                instance_types=["t3.medium"],
                desired_size=2,
                region="us-east-1",
            )
        assert price > 0
        assert "fallback" in caplog.text.lower() or "default" in caplog.text.lower()
        assert pricing_loader.fallback_count == 1
        assert pricing_loader.fallbacks == [("ec2", "us-east-1", "t3.medium.hourly_price")]
        pricing_loader.pricing_data = original

    def test_opensearch_fallback_warns(
        self, pricing_loader: PricingLoader, caplog: pytest.LogCaptureFixture
    ) -> None:
        """OpenSearch exception fallback should warn."""
        original = pricing_loader.pricing_data
        # Set hourly_price to a non-numeric string so float() raises ValueError
        pricing_loader.pricing_data = {
            "services": {
                "opensearch": {
                    "us-east-1": {
                        "instance": {
                            "m5.large.search": {"hourly_price": "bad"},
                        },
                        "storage": {},
                    },
                },
            },
        }
        with caplog.at_level(logging.WARNING):
            price = pricing_loader.get_opensearch_hourly_price(
                instance_type="m5.large.search",
                instance_count=2,
                ebs_volume_size=100,
                region="us-east-1",
            )
        assert price > 0
        assert "fallback" in caplog.text.lower() or "default" in caplog.text.lower()
        assert pricing_loader.fallback_count == 1
        pricing_loader.pricing_data = original

    def test_elasticache_fallback_warns(
        self, pricing_loader: PricingLoader, caplog: pytest.LogCaptureFixture
    ) -> None:
        """ElastiCache with unknown node type should warn."""
        with caplog.at_level(logging.WARNING):
            price = pricing_loader.get_elasticache_hourly_price(
                node_type="cache.x99.nonexistent",
                engine="redis",
                num_nodes=1,
                region="us-east-1",
            )
        assert price > 0
        assert "fallback" in caplog.text.lower() or "default" in caplog.text.lower()

    def test_redshift_fallback_warns(
        self, pricing_loader: PricingLoader, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Redshift with unknown node type should warn."""
        with caplog.at_level(logging.WARNING):
            price = pricing_loader.get_redshift_hourly_price(
                node_type="xx99.nonexistent",
                number_of_nodes=2,
                region="us-east-1",
            )
        assert price > 0
        assert "fallback" in caplog.text.lower() or "default" in caplog.text.lower()

    def test_elb_fallback_warns(
        self, pricing_loader: PricingLoader, caplog: pytest.LogCaptureFixture
    ) -> None:
        """ELB with unknown type should warn."""
        with caplog.at_level(logging.WARNING):
            price = pricing_loader.get_elb_hourly_price(
                lb_type="nonexistent",
                region="xx-nowhere-1",
            )
        assert price > 0
        assert "fallback" in caplog.text.lower() or "default" in caplog.text.lower()
