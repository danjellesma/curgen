"""Column-coverage gate for the FOCUS target output.

Phase 0.3: after Phase 1 every column
the current data model can meaningfully express must have at least one non-null
value across a multi-service, multi-account scenario matrix. The target is the
32 columns that were ``in_scope`` before Phase 1, the 16 Phase 1 columns and the
7 ``CommitmentDiscount*`` columns the commitment renderer populates (WP-11),
55 in total. ``ChargeClass`` is deliberately excluded because it is correctly
null when there are no corrections, and the 9 feature-gated columns are excluded
because their backing simulator features are not modelled.

The matrix unions non-null values per column across every scenario row, so a
column only fails if it is null in every row of every scenario. The commitment
columns only appear on a run with a commitment ledger, so the matrix includes
one such run alongside the shipped scenarios.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.focus_helpers import (
    PROJECT_ROOT,
    SCENARIOS,
    FocusDataset,
    read_focus_dataset,
    run_focus_scenario,
)

PINNED_SCHEMA_PATH = PROJECT_ROOT / "schemas" / "focus_v1_5_columns.json"

#: Columns FOCUS v1.5 adds over v1.4. All are Conditional, out of CURGen's scope,
#: and therefore present-but-null in both versions' output.
NEW_V1_5_COLUMNS = frozenset(
    {
        "AllocatedServiceName",
        "CredentialId",
        "PrincipalId",
        "RequesterDetails",
    }
)

# The 32 columns the pinned schema marked in_scope before Phase 1. Kept as the
# pre-Phase-1 baseline so the 32 + 16 split stays explicit.
PRE_PHASE_ONE_IN_SCOPE_COLUMNS = frozenset(
    {
        "BilledCost",
        "BillingAccountId",
        "BillingAccountType",
        "BillingCurrency",
        "BillingPeriodEnd",
        "BillingPeriodStart",
        "ChargeCategory",
        "ChargeFrequency",
        "ChargePeriodEnd",
        "ChargePeriodStart",
        "ConsumedQuantity",
        "ConsumedUnit",
        "ContractedCost",
        "EffectiveCost",
        "InvoiceId",
        "InvoiceIssuerName",
        "ListCost",
        "ListUnitPrice",
        "PricingCurrency",
        "PricingCurrencyEffectiveCost",
        "PricingQuantity",
        "PricingUnit",
        "RegionId",
        "RegionName",
        "ResourceId",
        "ResourceType",
        "ServiceCategory",
        "ServiceName",
        "ServiceProviderName",
        "ServiceSubcategory",
        "SubAccountId",
        "Tags",
    }
)

# The 16 columns Phase 1 added to the populated, in-scope set.
PHASE_ONE_COLUMNS = frozenset(
    {
        "AvailabilityZone",
        "BillingAccountName",
        "ChargeDescription",
        "ContractedUnitPrice",
        "HostProviderName",
        "InvoiceDetailId",
        "PricingCategory",
        "PricingCurrencyContractedUnitPrice",
        "PricingCurrencyListUnitPrice",
        "ResourceName",
        "SkuId",
        "SkuMeter",
        "SkuPriceDetails",
        "SkuPriceId",
        "SubAccountName",
        "SubAccountType",
    }
)

# The 7 columns the commitment renderer populates (WP-11). They are null on a
# commitment-free run, so they need a run with a commitment ledger to appear.
COMMITMENT_COLUMNS = frozenset(
    {
        "CommitmentDiscountCategory",
        "CommitmentDiscountId",
        "CommitmentDiscountName",
        "CommitmentDiscountQuantity",
        "CommitmentDiscountStatus",
        "CommitmentDiscountType",
        "CommitmentDiscountUnit",
    }
)

TARGET_COLUMNS = PRE_PHASE_ONE_IN_SCOPE_COLUMNS | PHASE_ONE_COLUMNS | COMMITMENT_COLUMNS

# Columns whose backing simulator feature is out of scope until Phase 3.
FEATURE_GATED_COLUMNS = frozenset(
    {
        "AllocatedMethodDetails",
        "AllocatedMethodId",
        "AllocatedResourceId",
        "AllocatedResourceName",
        "AllocatedTags",
        "CapacityReservationId",
        "CapacityReservationStatus",
        "CommitmentProgramEligibilityDetails",
        "ContractApplied",
    }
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


def _write_commitment_scenario(directory: Path) -> Path:
    """Write the inline commitment scenario into ``directory`` and return its path."""
    path = directory / "focus_commitment_coverage.yaml"
    path.write_text(COMMITMENT_SCENARIO_YAML, encoding="utf-8")
    return path


def missing_columns_message(missing: list[str]) -> str:
    """Build an assertion message naming every column with no non-null value.

    Args:
        missing: Target columns that were null in every row of the matrix.

    Returns:
        A human-readable summary the failing assertion can print.
    """
    return (
        f"{len(missing)} of {len(TARGET_COLUMNS)} target FOCUS columns are null in every "
        f"scenario row: {', '.join(missing)}"
    )


@pytest.fixture(scope="module")
def datasets(tmp_path_factory: pytest.TempPathFactory) -> dict[str, FocusDataset]:
    """Run each scenario in the matrix once for this module.

    The shipped scenarios have no commitments, so the matrix adds one inline
    commitment-aware run: without it the seven ``CommitmentDiscount*`` columns
    would be null everywhere and fail the coverage assertion by construction.
    """
    base = tmp_path_factory.mktemp("focus_coverage")
    datasets = {
        name: read_focus_dataset(run_focus_scenario(path, base / name))
        for name, path in SCENARIOS.items()
    }
    commitment_scenario = _write_commitment_scenario(base)
    datasets["commitments"] = read_focus_dataset(
        run_focus_scenario(commitment_scenario, base / "commitments")
    )
    return datasets


@pytest.fixture(scope="module")
def non_null_values(datasets: dict[str, FocusDataset]) -> dict[str, set[Any]]:
    """Union each target column's non-null values across the whole matrix."""
    values: dict[str, set[Any]] = {column: set() for column in TARGET_COLUMNS}
    for dataset in datasets.values():
        for row in dataset.rows:
            for column in TARGET_COLUMNS:
                value = row[column]
                if value is not None:
                    values[column].add(value)
    return values


def test_target_column_set_matches_pinned_schema() -> None:
    """The target set is exactly the 55 in-scope columns; 14 remain null."""
    records = json.loads(PINNED_SCHEMA_PATH.read_text(encoding="utf-8"))
    names = [record["column_name"] for record in records]
    in_scope = {record["column_name"] for record in records if record["in_scope"]}

    assert len(records) == 69
    assert len(PRE_PHASE_ONE_IN_SCOPE_COLUMNS) == 32
    assert len(PHASE_ONE_COLUMNS) == 16
    assert len(COMMITMENT_COLUMNS) == 7
    assert len(FEATURE_GATED_COLUMNS) == 9
    assert len(NEW_V1_5_COLUMNS) == 4
    assert len(TARGET_COLUMNS) == 55
    assert PRE_PHASE_ONE_IN_SCOPE_COLUMNS | PHASE_ONE_COLUMNS | COMMITMENT_COLUMNS == TARGET_COLUMNS
    assert in_scope == TARGET_COLUMNS
    assert set(names) >= TARGET_COLUMNS
    assert "ChargeClass" not in TARGET_COLUMNS
    assert set(names) == TARGET_COLUMNS | {"ChargeClass"} | FEATURE_GATED_COLUMNS | NEW_V1_5_COLUMNS


def test_every_target_column_has_a_non_null_value(
    non_null_values: dict[str, set[Any]],
) -> None:
    """Every target column has at least one non-null value across the matrix."""
    missing = sorted(column for column in TARGET_COLUMNS if not non_null_values[column])
    assert not missing, missing_columns_message(missing)
