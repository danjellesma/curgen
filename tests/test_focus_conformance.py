"""FOCUS conformance tests for the target state of ``curgen run --focus``.

Phase 0.2: these checks encode the
allowed-value enums and the cross-column invariants from section 4.3 of the
plan. They landed as strict xfails while Phase 1 was outstanding; Phase 1 has
now landed, so they are ordinary assertions that must keep passing.

The suite exercises two shipped scenarios so it covers multi-service rows
(EC2, EBS, ELB, Lambda, DynamoDB, EKS, ECS, ElastiCache, OpenSearch) and
payer/member account naming.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from curgen.schemas import focus_schema
from tests.focus_helpers import (
    SCENARIOS,
    FocusDataset,
    read_focus_dataset,
    run_focus_scenario,
)

# FOCUS v1.4 ServiceCategory allowed values.
SERVICE_CATEGORIES = frozenset(
    {
        "AI and Machine Learning",
        "Analytics",
        "Business Applications",
        "Compute",
        "Databases",
        "Developer Tools",
        "Identity",
        "Integration",
        "Internet of Things",
        "Management and Governance",
        "Media",
        "Migration",
        "Mobile",
        "Networking",
        "Security",
        "Storage",
        "Web",
        "Other",
    }
)

# Category-specific ServiceSubcategory allowed values. Only the categories
# CURGen emits today are enumerated; a category outside this map fails the
# pairing test rather than silently accepting an unchecked subcategory.
SERVICE_SUBCATEGORIES: dict[str, frozenset[str]] = {
    "AI and Machine Learning": frozenset(
        {
            "AI Platforms",
            "Bots",
            "Generative AI",
            "Machine Learning",
            "Natural Language Processing",
            "Other (AI and Machine Learning)",
        }
    ),
    "Analytics": frozenset(
        {
            "Analytics Platforms",
            "Business Intelligence",
            "Data Processing",
            "Search",
            "Streaming Analytics",
            "Other (Analytics)",
        }
    ),
    "Compute": frozenset(
        {
            "Containers",
            "End User Computing",
            "Quantum Compute",
            "Serverless Compute",
            "Virtual Machines",
            "Other (Compute)",
        }
    ),
    "Databases": frozenset(
        {
            "Caching",
            "Data Warehouses",
            "Ledger Databases",
            "NoSQL Databases",
            "Relational Databases",
            "Time Series Databases",
            "Other (Databases)",
        }
    ),
    "Integration": frozenset(
        {
            "API Management",
            "Messaging",
            "Workflow Orchestration",
            "Other (Integration)",
        }
    ),
    "Management and Governance": frozenset(
        {
            "Architecture",
            "Compliance",
            "Cost Management",
            "Data Governance",
            "Disaster Recovery",
            "Endpoint Management",
            "Observability",
            "Support",
            "Other (Management and Governance)",
        }
    ),
    "Networking": frozenset(
        {
            "Application Networking",
            "Content Delivery",
            "Network Connectivity",
            "Network Infrastructure",
            "Network Routing",
            "Network Security",
            "Other (Networking)",
        }
    ),
    "Security": frozenset(
        {
            "Secret Management",
            "Security Posture Management",
            "Threat Detection and Response",
            "Other (Security)",
        }
    ),
    "Storage": frozenset(
        {
            "Backup Storage",
            "Block Storage",
            "File Storage",
            "Object Storage",
            "Storage Platforms",
            "Other (Storage)",
        }
    ),
    "Other": frozenset({"Other (Other)"}),
}

PRICING_CATEGORIES = frozenset({"Standard", "Dynamic", "Committed", "Other"})
CHARGE_FREQUENCIES = frozenset({"Usage-Based", "Recurring", "One-Time"})

# Resource types that FOCUS treats as zonal. Everything else in the matrix is
# regional or global and must leave AvailabilityZone null.
ZONAL_RESOURCE_TYPES = frozenset(
    {"ec2", "ebs", "rds", "elasticache", "opensearch", "redshift", "natgateway"}
)

# AWS CUR usage-type unit spellings that must not reach FOCUS output.
AWS_CUR_UNIT_SPELLINGS = frozenset({"Hrs", "GB-Mo", "IOPS-Mo", "LCU-Hrs", "GB-Second"})

CONTRACTED_UNIT_PRICE_COLUMNS = (
    "ContractedUnitPrice",
    "PricingCurrencyContractedUnitPrice",
    "PricingCurrencyListUnitPrice",
    "PricingCategory",
    "SkuMeter",
)

CONSOLIDATED_PAYER_NAME = "Payer"
CONSOLIDATED_MEMBER_NAMES = {
    "200000000000": "Prod",
    "300000000000": "Staging",
    "400000000000": "Sandbox",
}


@pytest.fixture(scope="module")
def datasets(tmp_path_factory: pytest.TempPathFactory) -> dict[str, FocusDataset]:
    """Run each scenario in the matrix once for this module."""
    base = tmp_path_factory.mktemp("focus_conformance")
    return {
        name: read_focus_dataset(run_focus_scenario(path, base / name))
        for name, path in SCENARIOS.items()
    }


@pytest.fixture(params=list(SCENARIOS))
def rows(request: pytest.FixtureRequest, datasets: dict[str, FocusDataset]) -> list[dict[str, Any]]:
    """Rows from one scenario, parametrised over the matrix."""
    return datasets[request.param].rows


def _all_rows(datasets: dict[str, FocusDataset]) -> list[dict[str, Any]]:
    """Flatten every scenario's rows into one list."""
    return [row for dataset in datasets.values() for row in dataset.rows]


def _usage_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Rows whose ChargeCategory is Usage."""
    return [row for row in rows if row["ChargeCategory"] == "Usage"]


class TestPinnedSchema:
    """The emitted Parquet has exactly the default (v1.5) pinned 69 columns, in order."""

    def test_emitted_columns_match_pinned_names_and_order(
        self, datasets: dict[str, FocusDataset]
    ) -> None:
        pinned = focus_schema()
        assert len(pinned) == 69
        assert pinned.names == focus_schema("1.5").names
        for name, dataset in datasets.items():
            assert dataset.column_names == pinned.names, name


class TestAllowedValues:
    """FOCUS v1.4 allowed-value enums."""

    def test_service_category_is_allowed(self, datasets: dict[str, FocusDataset]) -> None:
        offending = sorted(
            {row["ServiceCategory"] for row in _all_rows(datasets)} - SERVICE_CATEGORIES
        )
        assert not offending, f"ServiceCategory values outside the FOCUS allowed set: {offending}"

    def test_service_subcategory_is_allowed_for_category(
        self, datasets: dict[str, FocusDataset]
    ) -> None:
        offending = set()
        for row in _all_rows(datasets):
            category = row["ServiceCategory"]
            subcategory = row["ServiceSubcategory"]
            allowed = SERVICE_SUBCATEGORIES.get(category)
            if allowed is None or subcategory not in allowed:
                offending.add((category, subcategory))
        assert not offending, (
            f"ServiceSubcategory values not allowed for their ServiceCategory: {sorted(offending)}"
        )

    def test_pricing_category_is_standard_on_uncommitted_usage_rows(
        self, rows: list[dict[str, Any]]
    ) -> None:
        usage = _usage_rows(rows)
        assert usage
        for row in usage:
            assert row["PricingCategory"] in PRICING_CATEGORIES, row["PricingCategory"]
            if row["CommitmentDiscountId"] is not None:
                # Usage a commitment covered is priced "Committed"; only the
                # uncovered remainder is "Standard".
                assert row["PricingCategory"] == "Committed", row["PricingCategory"]
            else:
                assert row["PricingCategory"] == "Standard", row["PricingCategory"]

    def test_charge_frequency_is_allowed(self, rows: list[dict[str, Any]]) -> None:
        offending = {row["ChargeFrequency"] for row in rows} - CHARGE_FREQUENCIES
        assert not offending, f"ChargeFrequency values outside the allowed set: {offending}"

    def test_charge_class_is_null_or_correction(self, rows: list[dict[str, Any]]) -> None:
        offending = {row["ChargeClass"] for row in rows} - {None, "Correction"}
        assert not offending, f"ChargeClass values outside {None, 'Correction'}: {offending}"


class TestCrossColumnRules:
    """FOCUS v1.4 cross-column invariants for the Usage-only dataset."""

    def test_sku_id_and_sku_price_id_populated_on_usage(self, rows: list[dict[str, Any]]) -> None:
        usage = _usage_rows(rows)
        assert usage
        for row in usage:
            assert row["SkuId"], row["ResourceId"]
            assert row["SkuPriceId"], row["ResourceId"]

    def test_pricing_columns_populated_when_sku_price_id_present(
        self, rows: list[dict[str, Any]]
    ) -> None:
        priced = [row for row in _usage_rows(rows) if row["SkuPriceId"] is not None]
        assert priced, "SkuPriceId must be populated on Usage rows before its price columns apply"
        for row in priced:
            for column in CONTRACTED_UNIT_PRICE_COLUMNS:
                assert row[column] is not None, (row["ResourceId"], column)

    def test_sub_account_name_and_type_populated_when_id_present(
        self, rows: list[dict[str, Any]]
    ) -> None:
        for row in rows:
            if row["SubAccountId"] is None:
                continue
            assert row["SubAccountName"], row["SubAccountId"]
            assert row["SubAccountType"], row["SubAccountId"]

    def test_consolidated_billing_uses_payer_and_member_names(
        self, datasets: dict[str, FocusDataset]
    ) -> None:
        rows = datasets["consolidated_billing"].rows
        assert rows
        for row in rows:
            assert row["BillingAccountName"] == CONSOLIDATED_PAYER_NAME, row["BillingAccountName"]
            expected_member = CONSOLIDATED_MEMBER_NAMES[row["SubAccountId"]]
            assert row["SubAccountName"] == expected_member, row["SubAccountName"]

    def test_billing_account_name_populated(self, rows: list[dict[str, Any]]) -> None:
        for row in rows:
            assert row["BillingAccountName"], row["BillingAccountId"]

    def test_host_provider_name_populated(self, rows: list[dict[str, Any]]) -> None:
        for row in rows:
            assert row["HostProviderName"], row["ServiceName"]

    def test_invoice_detail_id_populated_and_unique_per_invoice(
        self, rows: list[dict[str, Any]]
    ) -> None:
        invoiced = [row for row in rows if row["InvoiceId"] is not None]
        assert invoiced
        for row in invoiced:
            assert row["InvoiceDetailId"], row["InvoiceId"]
        by_invoice: dict[str, list[str]] = {}
        for row in invoiced:
            by_invoice.setdefault(row["InvoiceId"], []).append(row["InvoiceDetailId"])
        for invoice_id, detail_ids in by_invoice.items():
            assert len(detail_ids) == len(set(detail_ids)), invoice_id

    def test_charge_description_populated(self, rows: list[dict[str, Any]]) -> None:
        for row in rows:
            assert row["ChargeDescription"], row["ResourceId"]

    def test_availability_zone_matches_zonal_resource_types(
        self, rows: list[dict[str, Any]]
    ) -> None:
        zonal = [row for row in rows if row["ResourceType"] in ZONAL_RESOURCE_TYPES]
        assert zonal, "scenario matrix must include at least one zonal resource type"
        for row in zonal:
            assert row["AvailabilityZone"], row["ResourceType"]
        for row in rows:
            if row["ResourceType"] not in ZONAL_RESOURCE_TYPES:
                assert row["AvailabilityZone"] is None, row["ResourceType"]

    def test_region_name_populated_and_not_region_id(self, rows: list[dict[str, Any]]) -> None:
        for row in rows:
            assert row["RegionName"] is not None, row["RegionId"]
            assert row["RegionName"] != row["RegionId"], row["RegionId"]

    def test_units_use_focus_spelling(self, rows: list[dict[str, Any]]) -> None:
        for row in rows:
            for column in ("ConsumedUnit", "PricingUnit"):
                unit = row[column]
                if unit is None:
                    # An unused-commitment row has no consumed quantity, and
                    # FOCUS forbids a consumed unit alongside it.
                    assert column == "ConsumedUnit", row["ResourceId"]
                    assert row["CommitmentDiscountStatus"] == "Unused", row["ResourceId"]
                    continue
                assert unit not in AWS_CUR_UNIT_SPELLINGS, (row["ResourceId"], column, unit)

    def test_tags_parse_as_json_objects_when_present(self, rows: list[dict[str, Any]]) -> None:
        for row in rows:
            raw = row["Tags"]
            if raw is None:
                continue
            parsed = json.loads(raw)
            assert isinstance(parsed, dict), (row["ResourceId"], raw)


class TestCurrentInvariants:
    """Invariants that already hold for today's Usage-only output."""

    def test_charge_class_is_null_on_current_data(self, rows: list[dict[str, Any]]) -> None:
        for row in rows:
            assert row["ChargeClass"] is None, row["ResourceId"]

    def test_invoice_id_is_populated(self, rows: list[dict[str, Any]]) -> None:
        for row in rows:
            assert row["InvoiceId"] is not None

    def test_charge_period_falls_inside_billing_period(self, rows: list[dict[str, Any]]) -> None:
        for row in rows:
            assert row["BillingPeriodStart"] <= row["ChargePeriodStart"] < row["BillingPeriodEnd"]
            assert row["ChargePeriodStart"] < row["ChargePeriodEnd"] <= row["BillingPeriodEnd"]
