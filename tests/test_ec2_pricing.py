"""Tests for EC2 instance type pricing in CURGen.

This module contains unit tests for EC2 pricing calculations across
all supported instance families.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from curgen.pricing import LineItem, PricingLoader, sum_line_items


@pytest.fixture
def pricing_loader() -> PricingLoader:
    """Create a PricingLoader instance."""
    return PricingLoader()


class TestBurstableInstances:
    """Tests for T3 and T3a burstable instance pricing."""

    def test_t3_nano(self, pricing_loader: PricingLoader) -> None:
        """Test t3.nano pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "t3.nano")
        assert price == pytest.approx(0.0052, rel=0.01)

    def test_t3_micro(self, pricing_loader: PricingLoader) -> None:
        """Test t3.micro pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "t3.micro")
        assert price == pytest.approx(0.0104, rel=0.01)

    def test_t3_small(self, pricing_loader: PricingLoader) -> None:
        """Test t3.small pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "t3.small")
        assert price == pytest.approx(0.0208, rel=0.01)

    def test_t3_medium(self, pricing_loader: PricingLoader) -> None:
        """Test t3.medium pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "t3.medium")
        assert price == pytest.approx(0.0416, rel=0.01)

    def test_t3_large(self, pricing_loader: PricingLoader) -> None:
        """Test t3.large pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "t3.large")
        assert price == pytest.approx(0.0832, rel=0.01)

    def test_t3_xlarge(self, pricing_loader: PricingLoader) -> None:
        """Test t3.xlarge pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "t3.xlarge")
        assert price == pytest.approx(0.1664, rel=0.01)

    def test_t3_2xlarge(self, pricing_loader: PricingLoader) -> None:
        """Test t3.2xlarge pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "t3.2xlarge")
        assert price == pytest.approx(0.3328, rel=0.01)

    def test_t3a_micro(self, pricing_loader: PricingLoader) -> None:
        """Test t3a.micro AMD pricing is cheaper than t3.micro."""
        t3_price = pricing_loader.get_hourly_price("ec2", "us-east-1", "t3.micro")
        t3a_price = pricing_loader.get_hourly_price("ec2", "us-east-1", "t3a.micro")
        assert t3a_price < t3_price

    def test_t3a_large(self, pricing_loader: PricingLoader) -> None:
        """Test t3a.large pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "t3a.large")
        assert price == pytest.approx(0.0752, rel=0.01)


class TestGeneralPurposeInstances:
    """Tests for M5, M5a, M6i, and M7i general purpose instance pricing."""

    def test_m5_large(self, pricing_loader: PricingLoader) -> None:
        """Test m5.large pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "m5.large")
        assert price == pytest.approx(0.096, rel=0.01)

    def test_m5_xlarge(self, pricing_loader: PricingLoader) -> None:
        """Test m5.xlarge pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "m5.xlarge")
        assert price == pytest.approx(0.192, rel=0.01)

    def test_m5_24xlarge(self, pricing_loader: PricingLoader) -> None:
        """Test m5.24xlarge pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "m5.24xlarge")
        assert price == pytest.approx(4.608, rel=0.01)

    def test_m5a_cheaper_than_m5(self, pricing_loader: PricingLoader) -> None:
        """Test that M5a AMD instances are cheaper than M5."""
        m5_price = pricing_loader.get_hourly_price("ec2", "us-east-1", "m5.large")
        m5a_price = pricing_loader.get_hourly_price("ec2", "us-east-1", "m5a.large")
        assert m5a_price < m5_price

    def test_m6i_large(self, pricing_loader: PricingLoader) -> None:
        """Test m6i.large 6th gen pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "m6i.large")
        assert price == pytest.approx(0.096, rel=0.01)

    def test_m6i_32xlarge(self, pricing_loader: PricingLoader) -> None:
        """Test m6i.32xlarge pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "m6i.32xlarge")
        assert price == pytest.approx(6.144, rel=0.01)

    def test_m7i_large(self, pricing_loader: PricingLoader) -> None:
        """Test m7i.large 7th gen pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "m7i.large")
        assert price == pytest.approx(0.1008, rel=0.01)

    def test_m7i_48xlarge(self, pricing_loader: PricingLoader) -> None:
        """Test m7i.48xlarge pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "m7i.48xlarge")
        assert price == pytest.approx(9.6768, rel=0.01)


class TestComputeOptimizedInstances:
    """Tests for C5, C5a, C6i, and C7i compute optimized instance pricing."""

    def test_c5_large(self, pricing_loader: PricingLoader) -> None:
        """Test c5.large pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "c5.large")
        assert price == pytest.approx(0.085, rel=0.01)

    def test_c5_24xlarge(self, pricing_loader: PricingLoader) -> None:
        """Test c5.24xlarge pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "c5.24xlarge")
        assert price == pytest.approx(4.08, rel=0.01)

    def test_c5a_cheaper_than_c5(self, pricing_loader: PricingLoader) -> None:
        """Test that C5a AMD instances are cheaper than C5."""
        c5_price = pricing_loader.get_hourly_price("ec2", "us-east-1", "c5.large")
        c5a_price = pricing_loader.get_hourly_price("ec2", "us-east-1", "c5a.large")
        assert c5a_price < c5_price

    def test_c6i_large(self, pricing_loader: PricingLoader) -> None:
        """Test c6i.large 6th gen pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "c6i.large")
        assert price == pytest.approx(0.085, rel=0.01)

    def test_c7i_large(self, pricing_loader: PricingLoader) -> None:
        """Test c7i.large 7th gen pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "c7i.large")
        assert price == pytest.approx(0.0893, rel=0.01)

    def test_c7i_48xlarge(self, pricing_loader: PricingLoader) -> None:
        """Test c7i.48xlarge pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "c7i.48xlarge")
        assert price == pytest.approx(8.568, rel=0.01)


class TestMemoryOptimizedInstances:
    """Tests for R5, R5a, R6i, and R7i memory optimized instance pricing."""

    def test_r5_large(self, pricing_loader: PricingLoader) -> None:
        """Test r5.large pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "r5.large")
        assert price == pytest.approx(0.126, rel=0.01)

    def test_r5_24xlarge(self, pricing_loader: PricingLoader) -> None:
        """Test r5.24xlarge pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "r5.24xlarge")
        assert price == pytest.approx(6.048, rel=0.01)

    def test_r5a_cheaper_than_r5(self, pricing_loader: PricingLoader) -> None:
        """Test that R5a AMD instances are cheaper than R5."""
        r5_price = pricing_loader.get_hourly_price("ec2", "us-east-1", "r5.large")
        r5a_price = pricing_loader.get_hourly_price("ec2", "us-east-1", "r5a.large")
        assert r5a_price < r5_price

    def test_r6i_large(self, pricing_loader: PricingLoader) -> None:
        """Test r6i.large 6th gen pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "r6i.large")
        assert price == pytest.approx(0.126, rel=0.01)

    def test_r7i_large(self, pricing_loader: PricingLoader) -> None:
        """Test r7i.large 7th gen pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "r7i.large")
        assert price == pytest.approx(0.1323, rel=0.01)

    def test_r7i_48xlarge(self, pricing_loader: PricingLoader) -> None:
        """Test r7i.48xlarge pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "r7i.48xlarge")
        assert price == pytest.approx(12.7008, rel=0.01)


class TestStorageOptimizedInstances:
    """Tests for I3, I4i, D2, and D3 storage optimized instance pricing."""

    def test_i3_large(self, pricing_loader: PricingLoader) -> None:
        """Test i3.large NVMe pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "i3.large")
        assert price == pytest.approx(0.156, rel=0.01)

    def test_i3_16xlarge(self, pricing_loader: PricingLoader) -> None:
        """Test i3.16xlarge pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "i3.16xlarge")
        assert price == pytest.approx(4.992, rel=0.01)

    def test_i4i_large(self, pricing_loader: PricingLoader) -> None:
        """Test i4i.large 4th gen pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "i4i.large")
        assert price == pytest.approx(0.172, rel=0.01)

    def test_i4i_32xlarge(self, pricing_loader: PricingLoader) -> None:
        """Test i4i.32xlarge pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "i4i.32xlarge")
        assert price == pytest.approx(10.9824, rel=0.01)

    def test_d2_xlarge(self, pricing_loader: PricingLoader) -> None:
        """Test d2.xlarge dense HDD pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "d2.xlarge")
        assert price == pytest.approx(0.69, rel=0.01)

    def test_d3_8xlarge(self, pricing_loader: PricingLoader) -> None:
        """Test d3.8xlarge pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "d3.8xlarge")
        assert price == pytest.approx(3.996, rel=0.01)


class TestGPUInstances:
    """Tests for P3, P4d, P5, G4dn, and G5 GPU instance pricing."""

    def test_p3_2xlarge(self, pricing_loader: PricingLoader) -> None:
        """Test p3.2xlarge V100 GPU pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "p3.2xlarge")
        assert price == pytest.approx(3.06, rel=0.01)

    def test_p3_16xlarge(self, pricing_loader: PricingLoader) -> None:
        """Test p3.16xlarge 8x V100 pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "p3.16xlarge")
        assert price == pytest.approx(24.48, rel=0.01)

    def test_p4d_24xlarge(self, pricing_loader: PricingLoader) -> None:
        """Test p4d.24xlarge A100 GPU pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "p4d.24xlarge")
        assert price == pytest.approx(21.957642, rel=0.01)

    def test_p5_48xlarge(self, pricing_loader: PricingLoader) -> None:
        """Test p5.48xlarge H100 GPU pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "p5.48xlarge")
        assert price == pytest.approx(55.04, rel=0.01)

    def test_g4dn_xlarge(self, pricing_loader: PricingLoader) -> None:
        """Test g4dn.xlarge T4 GPU pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "g4dn.xlarge")
        assert price == pytest.approx(0.526, rel=0.01)

    def test_g5_xlarge(self, pricing_loader: PricingLoader) -> None:
        """Test g5.xlarge A10G GPU pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "g5.xlarge")
        assert price == pytest.approx(1.006, rel=0.01)

    def test_g5_48xlarge(self, pricing_loader: PricingLoader) -> None:
        """Test g5.48xlarge 8x A10G pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "g5.48xlarge")
        assert price == pytest.approx(16.288, rel=0.01)


class TestMLInstances:
    """Tests for Inf1, Inf2, and Trn1 ML accelerator instance pricing."""

    def test_inf1_xlarge(self, pricing_loader: PricingLoader) -> None:
        """Test inf1.xlarge Inferentia pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "inf1.xlarge")
        assert price == pytest.approx(0.228, rel=0.01)

    def test_inf1_24xlarge(self, pricing_loader: PricingLoader) -> None:
        """Test inf1.24xlarge 16x Inferentia pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "inf1.24xlarge")
        assert price == pytest.approx(4.721, rel=0.01)

    def test_inf2_xlarge(self, pricing_loader: PricingLoader) -> None:
        """Test inf2.xlarge Inferentia2 pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "inf2.xlarge")
        assert price == pytest.approx(0.7582, rel=0.01)

    def test_inf2_48xlarge(self, pricing_loader: PricingLoader) -> None:
        """Test inf2.48xlarge 12x Inferentia2 pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "inf2.48xlarge")
        assert price == pytest.approx(12.9812, rel=0.01)

    def test_trn1_2xlarge(self, pricing_loader: PricingLoader) -> None:
        """Test trn1.2xlarge Trainium pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "trn1.2xlarge")
        assert price == pytest.approx(1.3438, rel=0.01)

    def test_trn1_32xlarge(self, pricing_loader: PricingLoader) -> None:
        """Test trn1.32xlarge 16x Trainium pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "trn1.32xlarge")
        assert price == pytest.approx(21.5, rel=0.01)

    def test_trn1n_32xlarge(self, pricing_loader: PricingLoader) -> None:
        """Test trn1n.32xlarge enhanced networking pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "trn1n.32xlarge")
        assert price == pytest.approx(24.78, rel=0.01)


class TestHighMemoryInstances:
    """Tests for X1, X1e, X2idn, and X2iedn high memory instance pricing."""

    def test_x1_16xlarge(self, pricing_loader: PricingLoader) -> None:
        """Test x1.16xlarge high memory pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "x1.16xlarge")
        assert price == pytest.approx(6.669, rel=0.01)

    def test_x1e_32xlarge(self, pricing_loader: PricingLoader) -> None:
        """Test x1e.32xlarge pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "x1e.32xlarge")
        assert price == pytest.approx(26.688, rel=0.01)

    def test_x2idn_32xlarge(self, pricing_loader: PricingLoader) -> None:
        """Test x2idn.32xlarge pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "x2idn.32xlarge")
        assert price == pytest.approx(13.338, rel=0.01)

    def test_x2iedn_32xlarge(self, pricing_loader: PricingLoader) -> None:
        """Test x2iedn.32xlarge pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "x2iedn.32xlarge")
        assert price == pytest.approx(26.68, rel=0.01)


class TestHighFrequencyInstances:
    """Tests for Z1d high frequency instance pricing."""

    def test_z1d_large(self, pricing_loader: PricingLoader) -> None:
        """Test z1d.large pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "z1d.large")
        assert price == pytest.approx(0.186, rel=0.01)

    def test_z1d_12xlarge(self, pricing_loader: PricingLoader) -> None:
        """Test z1d.12xlarge pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "z1d.12xlarge")
        assert price == pytest.approx(4.464, rel=0.01)


class TestHPCInstances:
    """Tests for HPC6a and HPC7a instance pricing."""

    def test_hpc7g_4xlarge(self, pricing_loader: PricingLoader) -> None:
        """Test hpc7g.4xlarge pricing (the HPC family the offer still carries)."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "hpc7g.4xlarge")
        assert price == pytest.approx(1.6832, rel=0.01)

    def test_hpc7g_16xlarge(self, pricing_loader: PricingLoader) -> None:
        """Test hpc7g.16xlarge pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "hpc7g.16xlarge")
        assert price == pytest.approx(1.6832, rel=0.01)


class TestGravitonInstances:
    """Tests for ARM-based Graviton instance pricing."""

    def test_a1_large(self, pricing_loader: PricingLoader) -> None:
        """Test a1.large Graviton pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "a1.large")
        assert price == pytest.approx(0.051, rel=0.01)

    def test_c6g_large(self, pricing_loader: PricingLoader) -> None:
        """Test c6g.large Graviton2 compute pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "c6g.large")
        assert price == pytest.approx(0.068, rel=0.01)

    def test_c7g_large(self, pricing_loader: PricingLoader) -> None:
        """Test c7g.large Graviton3 compute pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "c7g.large")
        assert price == pytest.approx(0.0725, rel=0.01)

    def test_m6g_large(self, pricing_loader: PricingLoader) -> None:
        """Test m6g.large Graviton2 general purpose pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "m6g.large")
        assert price == pytest.approx(0.077, rel=0.01)

    def test_m7g_large(self, pricing_loader: PricingLoader) -> None:
        """Test m7g.large Graviton3 general purpose pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "m7g.large")
        assert price == pytest.approx(0.0816, rel=0.01)

    def test_r6g_large(self, pricing_loader: PricingLoader) -> None:
        """Test r6g.large Graviton2 memory optimized pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "r6g.large")
        assert price == pytest.approx(0.1008, rel=0.01)

    def test_r7g_large(self, pricing_loader: PricingLoader) -> None:
        """Test r7g.large Graviton3 memory optimized pricing."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "r7g.large")
        assert price == pytest.approx(0.107, rel=0.01)

    def test_graviton_cheaper_than_intel(self, pricing_loader: PricingLoader) -> None:
        """Test that Graviton instances are generally cheaper than Intel equivalents."""
        # Compare m6g (Graviton2) vs m6i (Intel)
        m6g_price = pricing_loader.get_hourly_price("ec2", "us-east-1", "m6g.large")
        m6i_price = pricing_loader.get_hourly_price("ec2", "us-east-1", "m6i.large")
        assert m6g_price < m6i_price


class TestUnknownInstanceType:
    """Tests for unknown instance type fallback behavior."""

    def test_unknown_instance_type_returns_default(self, pricing_loader: PricingLoader) -> None:
        """Test that unknown instance types return a sensible default."""
        price = pricing_loader.get_hourly_price("ec2", "us-east-1", "z99.super-mega")
        # Should return default price, not raise an error
        assert price > 0
        assert price == pytest.approx(0.10, rel=0.5)  # Default is $0.10/hr


class TestEC2Decomposition:
    """Tests for EC2 price decomposition into structured LineItems."""

    def test_price_ec2_structured_line_item(self, pricing_loader: PricingLoader) -> None:
        """Test that price_ec2 returns a structured LineItem with unit quantity and cost == rate."""
        items = pricing_loader.price_ec2(
            service="ec2",
            region="us-east-1",
            instance_type="m5.large",
        )
        assert len(items) == 1
        item = items[0]
        assert isinstance(item, LineItem)
        assert item.usage_type == "BoxUsage:m5.large"
        assert item.operation == "RunInstances"
        assert item.unit == "Hrs"
        assert item.quantity == Decimal("1")
        assert item.rate == Decimal("0.096")
        assert item.cost == item.rate
        assert item.product_attributes == {
            "instanceType": "m5.large",
            "region": "us-east-1",
            "service": "ec2",
        }

    def test_price_ec2_matches_summing_wrapper(self, pricing_loader: PricingLoader) -> None:
        """Test that sum_line_items(price_ec2(...)) equals get_hourly_price(...)."""
        items = pricing_loader.price_ec2(
            service="ec2",
            region="us-east-1",
            instance_type="c5.xlarge",
        )
        wrapper_price = pricing_loader.get_hourly_price("ec2", "us-east-1", "c5.xlarge")
        assert abs(sum_line_items(items) - wrapper_price) < 1e-9

    def test_price_ec2_fallback(self, pricing_loader: PricingLoader) -> None:
        """Test that price_ec2 handles unknown instance types with fallback."""
        items = pricing_loader.price_ec2(
            service="ec2",
            region="us-east-1",
            instance_type="z99.super-mega",
        )
        assert len(items) == 1
        wrapper_price = pricing_loader.get_hourly_price("ec2", "us-east-1", "z99.super-mega")
        assert abs(sum_line_items(items) - wrapper_price) < 1e-9
