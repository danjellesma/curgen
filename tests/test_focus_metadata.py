"""Tests for the vendor-neutral FOCUS metadata tables.

Service identity, region display names, the zonal/regional split and the unit
mapping live in :mod:`curgen.focus_metadata`. These tests pin them to FOCUS's
allowed values and to the actual contents of the price snapshot and pricing code.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from curgen.billing_interval import IntervalLedger
from curgen.expansion import get_interval_focus_metadata
from curgen.focus_metadata import (
    FOCUS_SERVICE_INFO,
    FOCUS_UNIT_MAP,
    REGION_DISPLAY_NAMES,
    ZONAL_RESOURCE_TYPES,
    focus_availability_zone,
    focus_region_name,
    focus_service_info,
    focus_unit,
)
from curgen.models import EC2Resource, ResourceState
from curgen.pricing import PricingLoader
from curgen.support import SUPPORT_SCHEDULES
from curgen.zones import region_availability_zones, resolve_availability_zone
from tests.focus_helpers import SERVICE_CATEGORIES, SERVICE_SUBCATEGORIES

REPO_ROOT = Path(__file__).resolve().parents[1]
PRICING_JSON = REPO_ROOT / "pricing" / "aws_pricing.json"
PRICING_SOURCE = REPO_ROOT / "src" / "curgen" / "pricing.py"
EXPANSION_SOURCE = REPO_ROOT / "src" / "curgen" / "expansion.py"

# AWS CUR unit spellings with no FOCUS-valid equivalent: none may survive.
AWS_ONLY_UNIT_SPELLINGS = frozenset({"Hrs", "GB-Mo", "IOPS-Mo", "LCU-Hrs", "GB-Second", "GB-Hrs"})


def _pricing_regions() -> set[str]:
    """Return every region code covered by the price snapshot."""
    services = json.loads(PRICING_JSON.read_text())["services"]
    regions: set[str] = set()
    for service_rates in services.values():
        if isinstance(service_rates, dict):
            regions.update(service_rates)
    return regions


def _pricing_unit_spellings() -> set[str]:
    """Return every ``unit=`` spelling literal in ``pricing.py``."""
    return set(re.findall(r'unit="([^"]+)"', PRICING_SOURCE.read_text()))


class TestServiceIdentity:
    """Every AWS product code resolves to a valid, non-empty FOCUS identity."""

    def test_keys_cover_the_product_codes_cur_2_0_emits(self) -> None:
        """The table is keyed by the product codes CUR 2.0 emits from expansion or support."""
        emitted = set(re.findall(r'product_code="([^"]+)"', EXPANSION_SOURCE.read_text()))
        support_codes = {schedule.product_code for schedule in SUPPORT_SCHEDULES.values()}
        assert frozenset(FOCUS_SERVICE_INFO) == frozenset(emitted) | support_codes

    def test_support_product_codes_resolve_to_support_service(self) -> None:
        """Every AWS Support product code maps to Management and Governance / Support."""
        support_codes = {schedule.product_code for schedule in SUPPORT_SCHEDULES.values()}
        assert support_codes
        for code in support_codes:
            info = focus_service_info(code)
            assert info.category == "Management and Governance", code
            assert info.subcategory == "Support", code
            assert info.name.startswith("AWS Support"), code

    def test_every_category_and_subcategory_pair_is_allowed(self) -> None:
        """Both values come from the FOCUS v1.4 allowed sets, and belong together."""
        assert {info.category for info in FOCUS_SERVICE_INFO.values()} <= SERVICE_CATEGORIES
        offending: list[tuple[str, str, str]] = []
        for key, info in FOCUS_SERVICE_INFO.items():
            allowed = SERVICE_SUBCATEGORIES.get(info.category)
            if allowed is None or info.subcategory not in allowed:
                offending.append((key, info.category, info.subcategory))
        assert not offending, offending

    def test_every_amazon_ec2_product_line_is_one_service(self) -> None:
        """EBS, NAT Gateway and EKS nodes bill as EC2, so they name EC2."""
        info = focus_service_info("AmazonEC2")
        assert (info.name, info.category, info.subcategory) == (
            "Amazon Elastic Compute Cloud",
            "Compute",
            "Virtual Machines",
        )

    def test_unknown_product_code_falls_back_conformantly(self) -> None:
        """An unknown code gets the Other / Other (Other) identity, not an error."""
        info = focus_service_info("QuantumWidget")
        assert info.name
        assert info.category == "Other"
        assert info.subcategory == "Other (Other)"

    def test_lookup_is_case_insensitive(self) -> None:
        """A product code spelled with different capitalisation resolves the same."""
        assert focus_service_info("AmazonECS") == focus_service_info("amazonecs")


class TestRegionDisplayNames:
    """RegionName is human-readable and never duplicates RegionId."""

    def test_every_priced_region_has_a_display_name(self) -> None:
        """The map covers every region in pricing/aws_pricing.json."""
        missing = _pricing_regions() - set(REGION_DISPLAY_NAMES)
        assert not missing, sorted(missing)

    def test_display_name_differs_from_region_code(self) -> None:
        """Every display name is non-empty and not the bare region code."""
        bad = {
            region: name
            for region, name in REGION_DISPLAY_NAMES.items()
            if not name.strip() or name == region
        }
        assert not bad, bad

    def test_focus_region_name_uses_the_map(self) -> None:
        """A known region resolves to its AWS human-readable name."""
        assert focus_region_name("us-east-1") == "US East (N. Virginia)"
        assert focus_region_name("eu-west-2") == "Europe (London)"

    def test_unknown_region_falls_back_to_a_readable_name(self) -> None:
        """An unknown code still gets a non-null name that differs from the code."""
        name = focus_region_name("xx-nowhere-9")
        assert name != "xx-nowhere-9"
        assert "xx-nowhere-9" in name


class TestAvailabilityZone:
    """AvailabilityZone is non-null exactly for zonal resource types."""

    def test_zonal_types_resolve_the_resource_zone(self) -> None:
        """Every zonal type reports the zone the shared resolver picks."""
        assert (
            frozenset(
                {
                    "ec2",
                    "capacity_reservation",
                    "ebs",
                    "rds",
                    "aurora_instance",
                    "elasticache",
                    "opensearch",
                    "redshift",
                    "natgateway",
                    "data_transfer",
                }
            )
            == ZONAL_RESOURCE_TYPES
        )
        for resource_type in ZONAL_RESOURCE_TYPES:
            zone = focus_availability_zone(resource_type, "us-west-2", "i-test-1")
            assert zone == resolve_availability_zone("i-test-1", "us-west-2", None)
            assert zone in region_availability_zones("us-west-2")

    def test_a_pinned_zone_wins_over_the_derived_zone(self) -> None:
        """A scenario pin overrides the resource-ID-derived zone."""
        derived = focus_availability_zone("ec2", "us-west-2", "i-test-1")
        assert derived is not None
        other = next(z for z in region_availability_zones("us-west-2") if z != derived)
        assert focus_availability_zone("ec2", "us-west-2", "i-test-1", pinned=other) == other

    @pytest.mark.parametrize(
        "resource_type",
        ["s3", "lambda", "dynamodb", "cloudfront", "sqs", "kms", "bedrock"],
    )
    def test_regional_and_global_types_have_no_zone(self, resource_type: str) -> None:
        """Regional/global services leave AvailabilityZone null."""
        assert focus_availability_zone(resource_type, "us-west-2", "i-test-1") is None


class TestUnitMapping:
    """AWS CUR unit spellings map to FOCUS Unit Format, loudly."""

    def test_every_pricing_unit_spelling_is_mapped(self) -> None:
        """No ``unit=`` literal in pricing.py is missing from the map."""
        unmapped = _pricing_unit_spellings() - set(FOCUS_UNIT_MAP)
        assert not unmapped, sorted(unmapped)

    def test_mapped_values_are_not_aws_spellings(self) -> None:
        """No mapped value is still an AWS-only CUR spelling."""
        leaked = AWS_ONLY_UNIT_SPELLINGS & set(FOCUS_UNIT_MAP.values())
        assert not leaked, sorted(leaked)

    def test_unknown_unit_raises_key_error(self) -> None:
        """An unmapped unit fails loudly instead of leaking AWS spelling."""
        with pytest.raises(KeyError):
            focus_unit("NotAUnit")

    def test_capacity_and_throughput_spellings(self) -> None:
        """Representative translations match the FOCUS Unit Format."""
        assert focus_unit("Hrs") == "Hours"
        assert focus_unit("GB-Mo") == "GB-Months"
        assert focus_unit("LCU-Hrs") == "LCU-Hours"
        assert focus_unit("GB-Second") == "GB-Seconds"
        assert focus_unit("GiBps-mo") == "GiBps-Months"
        assert focus_unit("vCPU-Hours") == "vCPU-Hours"


class TestExpansionIntegration:
    """expansion.get_interval_focus_metadata delegates to the shared table."""

    def test_ec2_metadata_uses_the_shared_identity(self) -> None:
        """An EC2 interval still resolves to the expected FOCUS identity."""
        t0 = datetime(2026, 1, 1)
        resource = EC2Resource(
            id="i-meta",
            account_id="111122223333",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=t0,
            instance_type="m5.large",
            launch_time=t0,
            tags={},
        )
        ledger = IntervalLedger()
        ledger.record_change(resource, t0)
        ledger.close_all(t0 + timedelta(hours=1))

        meta = get_interval_focus_metadata(ledger.closed_intervals[0], PricingLoader())
        expected = focus_service_info("AmazonEC2")
        assert meta.service_name == expected.name == "Amazon Elastic Compute Cloud"
        assert meta.service_category == expected.category == "Compute"
        assert meta.service_subcategory == expected.subcategory == "Virtual Machines"
