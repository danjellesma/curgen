"""Tests for EC2 instance type pricing in CURGen.

This module contains unit tests for EC2 pricing calculations across
all supported instance families, plus the EC2 platform attributes (WP-16):
``operating_system`` and ``tenancy`` on resources, scenarios, selectors and
commitment allocation.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb
import jsonschema
import pytest
from pydantic import ValidationError

from curgen.billing_interval import BillingInterval, extract_billing_key
from curgen.director import FluxDirector
from curgen.expansion import get_interval_line_items
from curgen.models import EC2Resource, ResourceState
from curgen.observers.cur2 import CUR2Observer
from curgen.observers.focus import FocusObserver
from curgen.observers.ground_truth import GroundTruthObserver
from curgen.pricing import LineItem, PricingLoader, sum_line_items
from curgen.scenario import ScenarioConfig, resolve_payer_account_ids
from curgen.selector import select_resources
from curgen.world import WorldState

ACCOUNT = "123456789012"
REGION = "us-east-1"
T0 = datetime(2024, 1, 1, tzinfo=UTC)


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


def _platform_loader(
    tmp_path: Path,
    ec2_region_data: dict[str, Any],
    premiums: dict[str, Any] | None = None,
) -> PricingLoader:
    """Build a loader over a one-region schema-2.4.0 snapshot with the given EC2 entries.

    ``premiums`` is the ``platform_premiums.ec2`` map (operating system -> tenancy ->
    instance type -> USD per hour added to the Linux/Shared rate).
    """
    data: dict[str, Any] = {
        "version": "2.4.0",
        "last_updated": "2026-12-11",
        "services": {"ec2": {REGION: ec2_region_data}},
    }
    if premiums is not None:
        data["platform_premiums"] = {"ec2": premiums}
    path = tmp_path / "aws_pricing.json"
    path.write_text(json.dumps(data))
    return PricingLoader(pricing_file=path)


class TestEC2PlatformPricing:
    """``price_ec2`` adds the per-type platform premium to the Linux/Shared rate."""

    def test_linux_shared_uses_hourly_price(self, tmp_path: Path) -> None:
        loader = _platform_loader(tmp_path, {"m5.large": {"hourly_price": 0.096}})
        items = loader.price_ec2(region=REGION, instance_type="m5.large")
        assert len(items) == 1
        assert items[0].rate == Decimal("0.096")
        assert loader.fallbacks == []

    def test_windows_shared_adds_the_type_premium(self, tmp_path: Path) -> None:
        loader = _platform_loader(
            tmp_path,
            {"m5.large": {"hourly_price": 0.096}},
            {"Windows": {"Shared": {"m5.large": 0.092}}},
        )
        items = loader.price_ec2(
            region=REGION,
            instance_type="m5.large",
            operating_system="Windows",
            tenancy="Shared",
        )
        assert len(items) == 1
        item = items[0]
        assert item.rate == Decimal("0.188")  # 0.096 Linux + 0.092 premium
        assert item.usage_type == "BoxUsage:m5.large"
        assert item.operation == "RunInstances:0002"
        assert item.unit == "Hrs"
        assert loader.fallbacks == []

    def test_premium_is_the_same_in_every_region(self, tmp_path: Path) -> None:
        """The premium is per instance type, so it prices the type in any region."""
        data: dict[str, Any] = {
            "version": "2.4.0",
            "last_updated": "2026-12-11",
            "services": {
                "ec2": {
                    "us-east-1": {"m5.large": {"hourly_price": 0.096}},
                    "eu-west-1": {"m5.large": {"hourly_price": 0.1}},
                }
            },
            "platform_premiums": {"ec2": {"Windows": {"Shared": {"m5.large": 0.092}}}},
        }
        path = tmp_path / "aws_pricing.json"
        path.write_text(json.dumps(data))
        loader = PricingLoader(pricing_file=path)
        assert loader.get_hourly_price("ec2", "eu-west-1", "m5.large") == pytest.approx(0.1)
        assert loader.get_hourly_price("ec2", "eu-west-1", "m5.large", "Windows") == pytest.approx(
            0.192
        )
        assert loader.fallbacks == []

    def test_type_without_a_premium_still_prices_linux(self, tmp_path: Path) -> None:
        """A premium table that lists other types leaves this type on the Linux rate."""
        loader = _platform_loader(
            tmp_path,
            {"m5.large": {"hourly_price": 0.096}, "m6g.large": {"hourly_price": 0.077}},
            {"Windows": {"Shared": {"m5.large": 0.092}}},
        )
        assert loader.get_hourly_price("ec2", REGION, "m6g.large") == pytest.approx(0.077)
        assert loader.get_hourly_price("ec2", REGION, "m6g.large", "Windows") == pytest.approx(
            0.077
        )
        assert loader.fallbacks == [("ec2", REGION, "m6g.large.platform_premiums.Windows.Shared")]

    @pytest.mark.parametrize(
        ("operating_system", "expected_operation"),
        [
            ("Linux", "RunInstances"),
            ("Windows", "RunInstances:0002"),
            ("RHEL", "RunInstances:0010"),
            ("SUSE", "RunInstances:000g"),
        ],
    )
    def test_operation_follows_operating_system(
        self, tmp_path: Path, operating_system: str, expected_operation: str
    ) -> None:
        """The instance hour carries AWS's platform-specific operation code."""
        loader = _platform_loader(tmp_path, {"m5.large": {"hourly_price": 0.096}})
        items = loader.price_ec2(
            region=REGION,
            instance_type="m5.large",
            operating_system=operating_system,
            tenancy="Shared",
        )
        assert len(items) == 1
        assert items[0].operation == expected_operation

    def test_missing_premium_falls_back_to_linux(self, tmp_path: Path) -> None:
        loader = _platform_loader(tmp_path, {"m5.large": {"hourly_price": 0.096}})
        items = loader.price_ec2(
            region=REGION,
            instance_type="m5.large",
            operating_system="Windows",
            tenancy="Shared",
        )
        assert items[0].rate == Decimal("0.096")
        assert loader.fallbacks == [("ec2", REGION, "m5.large.platform_premiums.Windows.Shared")]

    def test_host_tenancy_always_falls_back(self, tmp_path: Path) -> None:
        loader = _platform_loader(
            tmp_path,
            {"m5.large": {"hourly_price": 0.096}},
            {"Windows": {"Shared": {"m5.large": 0.092}}},
        )
        items = loader.price_ec2(
            region=REGION,
            instance_type="m5.large",
            operating_system="Linux",
            tenancy="Host",
        )
        assert items[0].rate == Decimal("0.096")
        assert loader.fallbacks == [("ec2", REGION, "m5.large.platform_premiums.Linux.Host")]

    def test_wrappers_accept_platform_arguments(self, tmp_path: Path) -> None:
        loader = _platform_loader(
            tmp_path,
            {"m5.large": {"hourly_price": 0.096}},
            {"RHEL": {"Shared": {"m5.large": 0.104}}},
        )
        assert loader.get_hourly_price(
            "ec2", REGION, "m5.large", operating_system="RHEL", tenancy="Shared"
        ) == pytest.approx(0.2)
        assert loader.price_hourly(
            region=REGION,
            instance_type="m5.large",
            operating_system="RHEL",
            tenancy="Shared",
        )[0].rate == Decimal("0.2")

    def test_schema_platform_premium_shapes(self) -> None:
        """The premium map is top-level, keyed by OS then tenancy then instance type."""
        schema: dict[str, Any] = json.loads(
            (Path(__file__).parent.parent / "pricing" / "aws_pricing.schema.json").read_text()
        )
        validator = jsonschema.Draft202012Validator(
            {"$ref": "#/$defs/platform_premiums", "$defs": schema["$defs"]}
        )

        validator.validate({"ec2": {"Windows": {"Shared": {"m5.large": 0.092}}}})
        with pytest.raises(jsonschema.ValidationError):
            validator.validate({"ec2": {"Ubuntu": {"Shared": {"m5.large": 0.092}}}})
        with pytest.raises(jsonschema.ValidationError):
            validator.validate({"ec2": {"Windows": {"Host": {"m5.large": 0.092}}}})
        with pytest.raises(jsonschema.ValidationError):
            validator.validate({"ec2": {"Windows": {"Shared": {"M5 Large": 0.092}}}})

    def test_schema_ec2_entry_declares_only_the_linux_rate(self) -> None:
        """Per-region entries carry hourly_price alone; platforms is gone."""
        schema: dict[str, Any] = json.loads(
            (Path(__file__).parent.parent / "pricing" / "aws_pricing.schema.json").read_text()
        )
        entry = schema["$defs"]["ec2_entry"]
        assert list(entry["properties"]) == ["hourly_price"]
        assert entry["x-required"] == ["hourly_price"]

    def test_expansion_prices_windows_interval(self, tmp_path: Path) -> None:
        loader = _platform_loader(
            tmp_path,
            {"m5.large": {"hourly_price": 0.096}},
            {"Windows": {"Shared": {"m5.large": 0.092}}},
        )
        interval = BillingInterval(
            resource_id="i-windows",
            resource_type="ec2",
            account_id=ACCOUNT,
            region=REGION,
            start_time=T0,
            end_time=datetime(2024, 1, 1, 1, tzinfo=UTC),
            key=(ResourceState.RUNNING, ACCOUNT, REGION, "m5.large", "Windows", "Shared"),
            is_billable=True,
        )
        items = get_interval_line_items(interval, loader)
        assert len(items) == 1
        assert items[0].rate == Decimal("0.188")
        assert loader.fallbacks == []


# --------------------------------------------------------------------------- #
# EC2 operating system and tenancy (WP-16)
# --------------------------------------------------------------------------- #


def _ec2(
    resource_id: str,
    *,
    instance_type: str = "m5.large",
    operating_system: str = "Linux",
    tenancy: str = "Shared",
) -> EC2Resource:
    """Build one running EC2 instance with an explicit platform."""
    return EC2Resource(
        id=resource_id,
        resource_type="ec2",
        account_id=ACCOUNT,
        region=REGION,
        state=ResourceState.RUNNING,
        created_at=T0,
        instance_type=instance_type,
        operating_system=operating_system,
        tenancy=tenancy,
        launch_time=T0,
    )


def _scenario(
    *,
    duration_hours: int = 2,
    baseline_resources: list[dict[str, Any]] | None = None,
    events: list[dict[str, Any]] | None = None,
    commitments: list[dict[str, Any]] | None = None,
) -> ScenarioConfig:
    """Build a scenario from the pieces an EC2 platform test varies."""
    raw: dict[str, Any] = {
        "scenario_name": "ec2-platform",
        "company": "Test Corp",
        "seed": 42,
        "simulation": {
            "start_date": "2024-01-01T00:00:00",
            "duration_hours": duration_hours,
            "accounts": [{"id": ACCOUNT, "name": "Production", "regions": [REGION]}],
        },
        "scripted_events": events or [],
        "commitments": commitments or [],
    }
    if baseline_resources:
        raw["baseline"] = {"resources": baseline_resources}
    return ScenarioConfig.model_validate(raw)


def _run_dir(tmp_path: Path) -> Path:
    return tmp_path / "run"


class TestEC2ResourcePlatformDefaults:
    """``operating_system`` and ``tenancy`` are backward compatible on the model."""

    def test_defaults_are_linux_shared(self) -> None:
        resource = _ec2("i-default")
        assert resource.operating_system == "Linux"
        assert resource.tenancy == "Shared"

    def test_custom_platform_round_trips(self) -> None:
        resource = _ec2("i-custom", operating_system="Windows", tenancy="Dedicated")
        assert resource.operating_system == "Windows"
        assert resource.tenancy == "Dedicated"

    def test_billing_key_carries_the_platform(self) -> None:
        resource = _ec2("i-key", operating_system="RHEL", tenancy="Host")
        assert extract_billing_key(resource) == (
            ResourceState.RUNNING,
            ACCOUNT,
            REGION,
            "m5.large",
            "RHEL",
            "Host",
        )


class TestScenarioPlatformValidation:
    """Scenario YAML validates and wires the EC2 platform into resources."""

    def test_baseline_platform_is_wired_into_the_resource(self, tmp_path: Path) -> None:
        scenario = _scenario(
            baseline_resources=[
                {
                    "service": "ec2",
                    "instance_type": "m5.large",
                    "operating_system": "Windows",
                    "tenancy": "Dedicated",
                }
            ]
        )
        director = FluxDirector(scenario=scenario, output_dir=_run_dir(tmp_path))
        director._initialize_baseline()

        resources = [
            resource
            for resource in director.world.get_all_resources()
            if isinstance(resource, EC2Resource)
        ]
        assert len(resources) == 1
        assert resources[0].operating_system == "Windows"
        assert resources[0].tenancy == "Dedicated"

    def test_baseline_defaults_to_linux_shared(self, tmp_path: Path) -> None:
        scenario = _scenario(baseline_resources=[{"service": "ec2", "instance_type": "m5.large"}])
        director = FluxDirector(scenario=scenario, output_dir=_run_dir(tmp_path))
        director._initialize_baseline()

        resource = next(
            resource
            for resource in director.world.get_all_resources()
            if isinstance(resource, EC2Resource)
        )
        assert resource.operating_system == "Linux"
        assert resource.tenancy == "Shared"

    def test_scripted_launch_platform_is_wired_into_the_resource(self, tmp_path: Path) -> None:
        scenario = _scenario(
            events=[
                {
                    "hour": 0,
                    "action": "launch_instances",
                    "count": 1,
                    "instance_type": "m5.large",
                    "operating_system": "Windows",
                    "tenancy": "Dedicated",
                }
            ]
        )
        director = FluxDirector(scenario=scenario, output_dir=_run_dir(tmp_path))
        director._execute_scripted_event(scenario.scripted_events[0])

        resource = next(
            resource
            for resource in director.world.get_all_resources()
            if isinstance(resource, EC2Resource)
        )
        assert resource.operating_system == "Windows"
        assert resource.tenancy == "Dedicated"

    @pytest.mark.parametrize(
        "event",
        [
            {"operating_system": "Ubuntu"},
            {"operating_system": "windows"},
            {"tenancy": "Dedicated Host"},
            {"tenancy": "shared"},
        ],
    )
    def test_invalid_scripted_platform_is_rejected(self, event: dict[str, Any]) -> None:
        with pytest.raises(ValidationError):
            _scenario(
                events=[
                    {"hour": 0, "action": "launch_instances", "instance_type": "m5.large", **event}
                ]
            )

    @pytest.mark.parametrize(
        "event",
        [
            {"operating_system": "Ubuntu"},
            {"tenancy": "shared"},
        ],
    )
    def test_invalid_baseline_platform_is_rejected(self, event: dict[str, Any]) -> None:
        with pytest.raises(ValidationError):
            _scenario(baseline_resources=[{"service": "ec2", "instance_type": "m5.large", **event}])

    @pytest.mark.parametrize(
        "overrides",
        [
            {"operating_system": "Ubuntu"},
            {"tenancy": "dedicated"},
        ],
    )
    def test_invalid_reserved_instance_platform_is_rejected(
        self, overrides: dict[str, Any]
    ) -> None:
        with pytest.raises(ValidationError):
            _scenario(
                commitments=[
                    {
                        "type": "reserved_instance",
                        "region": REGION,
                        "instance_type": "m5.large",
                        **overrides,
                    }
                ]
            )

    @pytest.mark.parametrize("selector", ["operating_system=Windows", "tenancy=Dedicated"])
    def test_platform_selectors_are_recognized_at_load_time(self, selector: str) -> None:
        scenario = _scenario(
            events=[
                {
                    "hour": 0,
                    "action": "stop_instances",
                    "count": 1,
                    "selector": selector,
                }
            ]
        )
        assert scenario.scripted_events[0].selector == selector


class TestPlatformSelectors:
    """Selectors can target the EC2 platform directly."""

    def test_select_by_operating_system(self) -> None:
        world = WorldState(seed=42)
        world.add_resource(_ec2("i-linux", operating_system="Linux"))
        world.add_resource(_ec2("i-windows", operating_system="Windows"))
        world.add_resource(_ec2("i-rhel", operating_system="RHEL"))

        selected = select_resources(world, "operating_system=Windows", 10, EC2Resource)
        assert [resource.id for resource in selected] == ["i-windows"]

    def test_select_by_tenancy(self) -> None:
        world = WorldState(seed=42)
        world.add_resource(_ec2("i-shared"))
        world.add_resource(_ec2("i-dedicated", tenancy="Dedicated"))
        world.add_resource(_ec2("i-host", tenancy="Host"))

        selected = select_resources(world, "tenancy=Dedicated", 10, EC2Resource)
        assert [resource.id for resource in selected] == ["i-dedicated"]

    def test_platform_selector_is_scoped_to_ec2(self) -> None:
        world = WorldState(seed=42)
        world.add_resource(_ec2("i-linux"))
        assert select_resources(world, "operating_system=Windows", 10, EC2Resource) == []


def _cur2_rows(out: Path, sql: str) -> list[tuple[Any, ...]]:
    """Run one query over a run's CUR 2.0 partitions."""
    con = duckdb.connect()
    con.execute("SET TimeZone='UTC'")
    glob = str(out / "cur2" / "data" / "BILLING_PERIOD=*" / "*.parquet")
    try:
        return con.execute(sql.format(p=glob)).fetchall()
    finally:
        con.close()


def _focus_rows(out: Path, sql: str) -> list[tuple[Any, ...]]:
    """Run one query over a run's FOCUS partitions."""
    con = duckdb.connect()
    con.execute("SET TimeZone='UTC'")
    glob = str(out / "focus" / "data" / "BILLING_PERIOD=*" / "*.parquet")
    try:
        return con.execute(sql.format(f=glob)).fetchall()
    finally:
        con.close()


def _ground_truth_checkpoints(out: Path) -> list[dict[str, Any]]:
    """Read every hourly checkpoint of a run's ground truth output."""
    records: list[dict[str, Any]] = []
    for path in sorted((out / "ground_truth").glob("*.jsonl")):
        for line in path.read_text().splitlines():
            if line.strip():
                records.append(json.loads(line))
    return [record for record in records if record.get("event_type") == "hourly_checkpoint"]


#: Six baseline EC2 instances covering the platform matrix the allocator must
#: separate: Linux/Shared, Windows/Shared and Linux/Dedicated, each at
#: ``m5.large`` and ``m5.xlarge``.
_PLATFORM_BASELINE: list[dict[str, Any]] = [
    {
        "service": "ec2",
        "instance_type": "m5.large",
        "operating_system": "Linux",
        "tenancy": "Shared",
    },
    {
        "service": "ec2",
        "instance_type": "m5.xlarge",
        "operating_system": "Linux",
        "tenancy": "Shared",
    },
    {
        "service": "ec2",
        "instance_type": "m5.large",
        "operating_system": "Windows",
        "tenancy": "Shared",
    },
    {
        "service": "ec2",
        "instance_type": "m5.xlarge",
        "operating_system": "Windows",
        "tenancy": "Shared",
    },
    {
        "service": "ec2",
        "instance_type": "m5.large",
        "operating_system": "Linux",
        "tenancy": "Dedicated",
    },
    {
        "service": "ec2",
        "instance_type": "m5.xlarge",
        "operating_system": "Linux",
        "tenancy": "Dedicated",
    },
]


def _platform_ri(name: str, *, operating_system: str, tenancy: str, count: int) -> dict[str, Any]:
    """Build a baseline Reserved Instance with a synthetic discount override."""
    return {
        "type": "reserved_instance",
        "name": name,
        "region": REGION,
        "instance_type": "m5.large",
        "count": count,
        "operating_system": operating_system,
        "tenancy": tenancy,
        "discount_rate": "0.25",
    }


class TestPlatformReservedInstanceMatching:
    """RIs match the platform end to end across CUR 2.0, FOCUS and ground truth."""

    def test_windows_dedicated_and_linux_ri_matching(self, tmp_path: Path) -> None:
        scenario = _scenario(
            baseline_resources=_PLATFORM_BASELINE,
            commitments=[
                # Four Linux/Shared reservations give enough normalized units to
                # cover one m5.large (4) plus one m5.xlarge (8) with headroom.
                _platform_ri("linux", operating_system="Linux", tenancy="Shared", count=4),
                _platform_ri("windows", operating_system="Windows", tenancy="Shared", count=1),
                _platform_ri("dedicated", operating_system="Linux", tenancy="Dedicated", count=1),
            ],
        )
        out = _run_dir(tmp_path)
        director = FluxDirector(scenario=scenario, output_dir=out)
        director.add_observer(
            CUR2Observer(
                out,
                director.world,
                director.pricing_loader,
                director.interval_ledger,
                scenario,
                commitment_ledger=director.commitment_ledger,
            )
        )
        director.add_observer(
            FocusObserver(
                out,
                director.world,
                director.pricing_loader,
                director.interval_ledger,
                scenario,
                commitment_ledger=director.commitment_ledger,
            )
        )
        ground_truth = GroundTruthObserver(
            out,
            director.world,
            director.pricing_loader,
            commitment_ledger=director.commitment_ledger,
            payer_account_ids=resolve_payer_account_ids(scenario.simulation.accounts),
        )
        director.add_observer(ground_truth)
        director.run()

        resources = {
            (resource.operating_system, resource.tenancy, resource.instance_type): resource.id
            for resource in director.world.get_all_resources()
            if isinstance(resource, EC2Resource)
        }
        ris = {commitment.name: commitment for commitment in director.commitment_ledger.commitments}
        assert set(ris) == {"linux", "windows", "dedicated"}

        def cur2_coverage(resource_id: str) -> set[tuple[Any, ...]]:
            return set(
                _cur2_rows(
                    out,
                    f"SELECT DISTINCT line_item_line_item_type, reservation_reservation_a_r_n "
                    f"FROM read_parquet('{{p}}') "
                    f"WHERE line_item_resource_id = '{resource_id}' "
                    f"AND line_item_line_item_type IN ('Usage', 'DiscountedUsage')",
                )
            )

        def focus_coverage(resource_id: str) -> set[tuple[Any, ...]]:
            return set(
                _focus_rows(
                    out,
                    f"SELECT DISTINCT PricingCategory, CommitmentDiscountId "
                    f"FROM read_parquet('{{f}}') "
                    f"WHERE ResourceId = '{resource_id}' AND ChargeCategory = 'Usage'",
                )
            )

        # Linux/Shared: the RI size-flexes from m5.large to m5.xlarge.
        linux_large = resources[("Linux", "Shared", "m5.large")]
        linux_xlarge = resources[("Linux", "Shared", "m5.xlarge")]
        assert cur2_coverage(linux_large) == {("DiscountedUsage", ris["linux"].arn)}
        assert cur2_coverage(linux_xlarge) == {("DiscountedUsage", ris["linux"].arn)}
        assert focus_coverage(linux_large) == {("Committed", ris["linux"].arn)}
        assert focus_coverage(linux_xlarge) == {("Committed", ris["linux"].arn)}

        # Windows: the RI covers only the same size, never xlarge or Linux.
        windows_large = resources[("Windows", "Shared", "m5.large")]
        windows_xlarge = resources[("Windows", "Shared", "m5.xlarge")]
        assert cur2_coverage(windows_large) == {("DiscountedUsage", ris["windows"].arn)}
        assert cur2_coverage(windows_xlarge) == {("Usage", None)}
        assert focus_coverage(windows_large) == {("Committed", ris["windows"].arn)}
        assert focus_coverage(windows_xlarge) == {("Standard", None)}

        # Dedicated: the RI covers only the same size, never xlarge or Shared.
        dedicated_large = resources[("Linux", "Dedicated", "m5.large")]
        dedicated_xlarge = resources[("Linux", "Dedicated", "m5.xlarge")]
        assert cur2_coverage(dedicated_large) == {("DiscountedUsage", ris["dedicated"].arn)}
        assert cur2_coverage(dedicated_xlarge) == {("Usage", None)}
        assert focus_coverage(dedicated_large) == {("Committed", ris["dedicated"].arn)}
        assert focus_coverage(dedicated_xlarge) == {("Standard", None)}

        # Ground truth sees the same platform on every row it allocates.
        gt_rows = {
            row.resource_id: row for row in ground_truth._hourly_usage_rows(T0, T0.replace(hour=1))
        }
        assert gt_rows[windows_large].operating_system == "Windows"
        assert gt_rows[windows_large].tenancy == "Shared"
        assert gt_rows[dedicated_large].tenancy == "Dedicated"
        assert gt_rows[linux_large].operating_system == "Linux"
        assert gt_rows[linux_large].tenancy == "Shared"

        # And its amortized totals reconcile with CUR 2.0's platform-aware
        # allocation, so a regression in either renderer shows up here.
        gt_amortized = sum(
            float(checkpoint["total_amortized_cost"])
            for checkpoint in _ground_truth_checkpoints(out)
        )
        cur_amortized = _cur2_rows(
            out,
            """
            SELECT coalesce(sum(CASE line_item_line_item_type
                                  WHEN 'Usage' THEN line_item_unblended_cost
                                  WHEN 'DiscountedUsage' THEN reservation_effective_cost
                                  WHEN 'RIFee' THEN reservation_unused_recurring_fee
                                                    + reservation_unused_amortized_upfront_fee_for_billing_period
                                  ELSE 0 END), 0)
            FROM read_parquet('{p}')
            """,
        )[0][0]
        assert abs(gt_amortized - float(cur_amortized)) < 1e-6
