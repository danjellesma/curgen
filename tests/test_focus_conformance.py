"""FOCUS conformance of what ``curgen run --focus`` writes.

Checks the allowed-value enums, the cross-column rules and that exactly the
columns the pinned schema marks ``in_scope`` carry values. Two shipped scenarios
cover multi-service rows and payer/member naming; an inline one adds Reserved
Instances and Savings Plans, whose columns are null without commitments,
another adds container hosts with split cost allocation on, and another holds a
partly used On-Demand Capacity Reservation.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from curgen.focus_metadata import FOCUS_UNIT_MAP, REGION_DISPLAY_NAMES, ZONAL_RESOURCE_TYPES
from curgen.schemas import focus_in_scope_columns, focus_schema
from tests.focus_helpers import (
    SCENARIOS,
    SERVICE_SUBCATEGORIES,
    FocusDataset,
    read_focus_dataset,
    run_focus_scenario,
)

CHARGE_FREQUENCIES = frozenset({"Usage-Based", "Recurring", "One-Time"})

PRICE_COLUMNS = (
    "ContractedUnitPrice",
    "PricingCurrencyContractedUnitPrice",
    "PricingCurrencyListUnitPrice",
    "PricingCategory",
    "SkuMeter",
)

#: A commitment-aware run, written inline so the fixture does not depend on a
#: shipped teaching scenario. It exercises every populated commitment column:
#: a partially-used reservation (``Used`` + ``Unused`` normalised units) and a
#: large Compute Savings Plan (``Used`` + ``Unused`` spend, plus its hourly
#: recurring cash fee).
COMMITMENT_SCENARIO_YAML = """\
scenario_name: focus-commitment-coverage
company: Test Corp
seed: 42
simulation:
  start_date: 2024-01-01T00:00:00
  duration_hours: 8
  accounts:
    - id: "123456789012"
      name: Production
      regions: [us-east-1]
commitments:
  - type: reserved_instance
    region: us-east-1
    instance_type: m5.large
    count: 2
    payment_option: Partial Upfront
    term: 1yr
    discount_rate: "0.25"
    name: coverage-reservation
  - type: savings_plan
    offering_type: ComputeSavingsPlans
    hourly_commitment: "5"
    payment_option: No Upfront
    term: 1yr
    discount_rate: "0.1"
    name: coverage-plan
scripted_events:
  - hour: 0
    action: launch_instances
    count: 2
    instance_type: m5.large
  - hour: 0
    action: create_ecs_clusters
    count: 1
    cluster_name: coverage-ecs
  - hour: 0
    action: create_ecs_services
    count: 1
    cluster_name: coverage-ecs
    task_definition: coverage:1
    desired_size: 1
    launch_type: FARGATE
  - hour: 0
    action: create_functions
    count: 1
    runtime: python3.12
    memory_mb: 256
"""

#: An ECS cluster on EC2 with split cost allocation on, for the ``Allocated*``
#: columns.
SPLIT_COST_SCENARIO_YAML = """\
scenario_name: focus-split-cost-coverage
company: Test Corp
seed: 42
simulation:
  start_date: 2024-01-01T00:00:00
  duration_hours: 4
  accounts:
    - id: "123456789012"
      name: Production
      regions: [us-east-1]
output:
  split_cost_allocation: true
scripted_events:
  - hour: 0
    action: launch_instances
    count: 1
    instance_type: m5.large
    tags: {ecs-cluster: coverage-ecs}
  - hour: 0
    action: create_ecs_clusters
    count: 1
    cluster_name: coverage-ecs
  - hour: 0
    action: create_ecs_services
    count: 1
    cluster_name: coverage-ecs
    task_definition: coverage:1
    desired_size: 2
    launch_type: EC2
"""

CONSOLIDATED_PAYER_NAME = "Payer"
CONSOLIDATED_MEMBER_NAMES = {
    "200000000000": "Prod",
    "300000000000": "Staging",
    "400000000000": "Sandbox",
}

#: An AWS Support plan with a discount, for the Support row's allowed values and
#: columns. The EC2 baseline keeps the zonal-resource coverage in the matrix.
SUPPORT_SCENARIO_YAML = """\
scenario_name: focus-support-coverage
company: Test Corp
seed: 42
simulation:
  start_date: 2024-01-01T00:00:00
  duration_hours: 24
  accounts:
    - id: "123456789012"
      name: Production
      regions: [us-east-1]
baseline:
  resources:
    - service: ec2
      account_id: "123456789012"
      count: 1
      instance_type: m5.large
      state: running
support:
  plan: business
discount:
  type: edp
  percent: 10
"""

#: One instance running in a reservation for two, for the capacity reservation
#: columns and their ``Used`` and ``Unused`` rows.
CAPACITY_RESERVATION_SCENARIO_YAML = """\
scenario_name: focus-capacity-reservation-coverage
company: Test Corp
seed: 42
simulation:
  start_date: 2024-01-01T00:00:00
  duration_hours: 8
  accounts:
    - id: "123456789012"
      name: Production
      regions: [us-east-1]
baseline:
  resources:
    - service: ec2
      count: 1
      instance_type: m5.large
      availability_zone: us-east-1a
    - service: capacity_reservation
      instance_type: m5.large
      instance_count: 2
      availability_zone: us-east-1a
"""


@pytest.fixture(scope="module")
def datasets(tmp_path_factory: pytest.TempPathFactory) -> dict[str, FocusDataset]:
    """Run each scenario in the matrix once for this module."""
    base = tmp_path_factory.mktemp("focus_conformance")
    commitments = base / "commitments.yaml"
    commitments.write_text(COMMITMENT_SCENARIO_YAML, encoding="utf-8")
    split_cost = base / "split_cost.yaml"
    split_cost.write_text(SPLIT_COST_SCENARIO_YAML, encoding="utf-8")
    support = base / "support.yaml"
    support.write_text(SUPPORT_SCENARIO_YAML, encoding="utf-8")
    capacity_reservation = base / "capacity_reservation.yaml"
    capacity_reservation.write_text(CAPACITY_RESERVATION_SCENARIO_YAML, encoding="utf-8")
    scenarios = {
        **SCENARIOS,
        "commitments": commitments,
        "split_cost": split_cost,
        "support": support,
        "capacity_reservation": capacity_reservation,
    }
    return {
        name: read_focus_dataset(run_focus_scenario(path, base / name))
        for name, path in scenarios.items()
    }


@pytest.fixture(params=[*SCENARIOS, "commitments", "split_cost", "support", "capacity_reservation"])
def rows(request: pytest.FixtureRequest, datasets: dict[str, FocusDataset]) -> list[dict[str, Any]]:
    """Rows from one scenario, parametrised over the matrix."""
    return datasets[request.param].rows


def _usage_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Rows whose ChargeCategory is Usage."""
    usage = [row for row in rows if row["ChargeCategory"] == "Usage"]
    assert usage
    return usage


class TestColumns:
    """The emitted columns are the pinned ones, and scope means populated."""

    def test_columns_match_the_pinned_schema(self, datasets: dict[str, FocusDataset]) -> None:
        for name, dataset in datasets.items():
            assert dataset.table.schema.equals(focus_schema("1.5"), check_metadata=False), name

    def test_exactly_the_in_scope_columns_carry_values(
        self, datasets: dict[str, FocusDataset]
    ) -> None:
        """``in_scope`` in the pinned schema is the promise users read; output must match it."""
        populated = {
            column
            for dataset in datasets.values()
            for column in dataset.column_names
            if dataset.table.column(column).null_count < dataset.table.num_rows
        }
        assert populated == set(focus_in_scope_columns("1.5"))


class TestAllowedValues:
    """FOCUS allowed-value enums."""

    def test_service_category_and_subcategory_are_an_allowed_pair(
        self, rows: list[dict[str, Any]]
    ) -> None:
        offending = {
            (row["ServiceCategory"], row["ServiceSubcategory"])
            for row in rows
            if row["ServiceSubcategory"]
            not in SERVICE_SUBCATEGORIES.get(row["ServiceCategory"], ())
        }
        assert not offending

    def test_pricing_category_separates_committed_from_standard_usage(
        self, rows: list[dict[str, Any]]
    ) -> None:
        for row in _usage_rows(rows):
            expected = "Standard" if row["CommitmentDiscountId"] is None else "Committed"
            assert row["PricingCategory"] == expected, row["ResourceId"]

    def test_charge_frequency_is_allowed(self, rows: list[dict[str, Any]]) -> None:
        assert {row["ChargeFrequency"] for row in rows} <= CHARGE_FREQUENCIES


class TestCrossColumnRules:
    """FOCUS cross-column invariants."""

    def test_usage_rows_carry_sku_and_price_columns(self, rows: list[dict[str, Any]]) -> None:
        for row in _usage_rows(rows):
            for column in ("SkuId", "SkuPriceId", *PRICE_COLUMNS):
                assert row[column] is not None, (row["ResourceId"], column)

    def test_commitment_columns_are_populated_together(
        self, datasets: dict[str, FocusDataset]
    ) -> None:
        """A row naming a commitment must also say which kind it is and what it is called."""
        committed = [
            row for row in datasets["commitments"].rows if row["CommitmentDiscountId"] is not None
        ]
        assert {row["CommitmentDiscountName"] for row in committed} == {
            "coverage-reservation",
            "coverage-plan",
        }
        for row in committed:
            assert row["CommitmentDiscountType"], row["ChargeDescription"]
            assert row["CommitmentDiscountCategory"] in {"Spend", "Usage"}

    def test_identity_columns_are_populated_on_every_row(self, rows: list[dict[str, Any]]) -> None:
        for row in rows:
            for column in (
                "BillingAccountName",
                "ChargeDescription",
                "HostProviderName",
                "InvoiceId",
                "SubAccountName",
                "SubAccountType",
            ):
                assert row[column], (row["ResourceId"], column)

    def test_consolidated_billing_uses_payer_and_member_names(
        self, datasets: dict[str, FocusDataset]
    ) -> None:
        rows = datasets["consolidated_billing"].rows
        assert {row["BillingAccountName"] for row in rows} == {CONSOLIDATED_PAYER_NAME}
        assert {
            row["SubAccountId"]: row["SubAccountName"] for row in rows
        } == CONSOLIDATED_MEMBER_NAMES

    def test_invoice_detail_ids_are_unique_per_invoice(self, rows: list[dict[str, Any]]) -> None:
        keys = [(row["InvoiceId"], row["InvoiceDetailId"]) for row in rows]
        assert None not in {detail for _, detail in keys}
        assert len(keys) == len(set(keys))

    def test_availability_zone_matches_zonal_resource_types(
        self, rows: list[dict[str, Any]]
    ) -> None:
        assert any(row["ResourceType"] in ZONAL_RESOURCE_TYPES for row in rows)
        for row in rows:
            zonal = row["ResourceType"] in ZONAL_RESOURCE_TYPES
            assert (row["AvailabilityZone"] is not None) == zonal, row["ResourceType"]

    def test_region_name_is_the_display_name_of_the_region_id(
        self, rows: list[dict[str, Any]]
    ) -> None:
        regions = {(row["RegionId"], row["RegionName"]) for row in rows}
        assert ("us-east-1", "US East (N. Virginia)") in regions
        for region_id, region_name in regions:
            # An account-level charge has neither column; a Savings Plan's own fee
            # is global.
            names = {**REGION_DISPLAY_NAMES, None: None, "global": "Any"}
            expected = names[region_id]
            assert region_name == expected

    def test_units_use_focus_spelling(self, rows: list[dict[str, Any]]) -> None:
        focus_units = set(FOCUS_UNIT_MAP.values())
        for row in _usage_rows(rows):
            if row["CommitmentDiscountStatus"] == "Unused":
                # FOCUS forbids a consumed unit where nothing was consumed.
                assert row["ConsumedUnit"] is None
            else:
                assert row["ConsumedUnit"] in focus_units, row["ResourceId"]
                assert row["PricingUnit"] in focus_units, row["ResourceId"]

    def test_tags_are_json_objects_of_strings(self, datasets: dict[str, FocusDataset]) -> None:
        tagged = [
            json.loads(row["Tags"])
            for dataset in datasets.values()
            for row in dataset.rows
            if row["Tags"] is not None
        ]
        assert any(tagged)
        for tags in tagged:
            assert isinstance(tags, dict)
            assert all(isinstance(value, str) for value in tags.values()), tags

    def test_charge_period_falls_inside_billing_period(self, rows: list[dict[str, Any]]) -> None:
        for row in rows:
            assert row["BillingPeriodStart"] <= row["ChargePeriodStart"] < row["BillingPeriodEnd"]
            assert row["ChargePeriodStart"] < row["ChargePeriodEnd"] <= row["BillingPeriodEnd"]
