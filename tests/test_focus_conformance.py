"""FOCUS conformance of what ``curgen run --focus`` writes.

Checks the allowed-value enums, the cross-column rules and that exactly the
columns the pinned schema marks ``in_scope`` carry values. Two shipped scenarios
cover multi-service rows and payer/member naming; an inline one adds Reserved
Instances and Savings Plans, whose columns are null without commitments,
another adds container hosts with split cost allocation on, and another holds a
partly used On-Demand Capacity Reservation.
"""

from __future__ import annotations

import functools
import json
from collections.abc import Callable
from pathlib import Path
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


#: Scenario name -> a shipped file, or the text of an inline one.
MATRIX: dict[str, Path | str] = {
    **SCENARIOS,
    "commitments": COMMITMENT_SCENARIO_YAML,
    "split_cost": SPLIT_COST_SCENARIO_YAML,
    "support": SUPPORT_SCENARIO_YAML,
    "capacity_reservation": CAPACITY_RESERVATION_SCENARIO_YAML,
}


@pytest.fixture(scope="module")
def dataset(tmp_path_factory: pytest.TempPathFactory) -> Callable[[str], FocusDataset]:
    """Run a scenario of the matrix the first time a test asks for it.

    Under pytest-xdist this module's tests can be spread over many workers. Running the
    whole matrix up front would repeat all of it on each of them.
    """
    base = tmp_path_factory.mktemp("focus_conformance")

    @functools.cache
    def run(name: str) -> FocusDataset:
        source = MATRIX[name]
        if isinstance(source, str):
            path = base / f"{name}.yaml"
            path.write_text(source, encoding="utf-8")
        else:
            path = source
        return read_focus_dataset(run_focus_scenario(path, base / name))

    return run


# Module scope makes pytest run one scenario's tests together, so a worker rarely needs two.
@pytest.fixture(scope="module", params=MATRIX)
def rows(
    request: pytest.FixtureRequest, dataset: Callable[[str], FocusDataset]
) -> list[dict[str, Any]]:
    """Rows from one scenario, parametrised over the matrix."""
    return dataset(request.param).rows


def _usage_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Rows whose ChargeCategory is Usage."""
    usage = [row for row in rows if row["ChargeCategory"] == "Usage"]
    assert usage
    return usage


class TestWholeMatrix:
    """Checks over every scenario at once: the pinned columns, their scope, and tags.

    They are adjacent so that one worker usually runs them all.
    """

    def test_columns_match_the_pinned_schema(self, dataset: Callable[[str], FocusDataset]) -> None:
        for name in MATRIX:
            assert dataset(name).table.schema.equals(focus_schema("1.5"), check_metadata=False), (
                name
            )

    def test_exactly_the_in_scope_columns_carry_values(
        self, dataset: Callable[[str], FocusDataset]
    ) -> None:
        """``in_scope`` in the pinned schema is the promise users read; output must match it."""
        populated = {
            column
            for data in map(dataset, MATRIX)
            for column in data.column_names
            if data.table.column(column).null_count < data.table.num_rows
        }
        assert populated == set(focus_in_scope_columns("1.5"))

    def test_tags_are_json_objects_of_strings(self, dataset: Callable[[str], FocusDataset]) -> None:
        tagged = [
            json.loads(row["Tags"])
            for data in map(dataset, MATRIX)
            for row in data.rows
            if row["Tags"] is not None
        ]
        assert any(tagged)
        for tags in tagged:
            assert isinstance(tags, dict)
            assert all(isinstance(value, str) for value in tags.values()), tags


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
        self, dataset: Callable[[str], FocusDataset]
    ) -> None:
        """A row naming a commitment must also say which kind it is and what it is called."""
        committed = [
            row for row in dataset("commitments").rows if row["CommitmentDiscountId"] is not None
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
        self, dataset: Callable[[str], FocusDataset]
    ) -> None:
        rows = dataset("consolidated_billing").rows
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

    def test_charge_period_falls_inside_billing_period(self, rows: list[dict[str, Any]]) -> None:
        for row in rows:
            assert row["BillingPeriodStart"] <= row["ChargePeriodStart"] < row["BillingPeriodEnd"]
            assert row["ChargePeriodStart"] < row["ChargePeriodEnd"] <= row["BillingPeriodEnd"]
