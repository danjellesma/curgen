"""Column-coverage gate for the FOCUS v1.4 target output.

Phase 0.3 of ``docs/plans/focus-full-support.md``: after Phase 1 every column
the current data model can meaningfully express must have at least one non-null
value across a multi-service, multi-account scenario matrix. The target is the
32 columns that were ``in_scope`` before Phase 1 plus the 16 Phase 1 columns,
48 in total. ``ChargeClass`` is deliberately excluded because it is correctly
null when there are no corrections, and the 16 feature-gated columns are
excluded because their backing simulator features are not modelled.

The matrix unions non-null values per column across every scenario row, so a
column only fails if it is null in every row of every scenario.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from tests.focus_helpers import (
    PROJECT_ROOT,
    SCENARIOS,
    FocusDataset,
    read_focus_dataset,
    run_focus_scenario,
)

PINNED_SCHEMA_PATH = PROJECT_ROOT / "schemas" / "focus_v1_4_columns.json"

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

TARGET_COLUMNS = PRE_PHASE_ONE_IN_SCOPE_COLUMNS | PHASE_ONE_COLUMNS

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
        "CommitmentDiscountCategory",
        "CommitmentDiscountId",
        "CommitmentDiscountName",
        "CommitmentDiscountQuantity",
        "CommitmentDiscountStatus",
        "CommitmentDiscountType",
        "CommitmentDiscountUnit",
        "CommitmentProgramEligibilityDetails",
        "ContractApplied",
    }
)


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
    """Run each scenario in the matrix once for this module."""
    base = tmp_path_factory.mktemp("focus_coverage")
    return {
        name: read_focus_dataset(run_focus_scenario(path, base / name))
        for name, path in SCENARIOS.items()
    }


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
    """The target set is exactly the 48 in-scope columns; 17 remain null."""
    records = json.loads(PINNED_SCHEMA_PATH.read_text(encoding="utf-8"))
    names = [record["column_name"] for record in records]
    in_scope = {record["column_name"] for record in records if record["in_scope"]}

    assert len(records) == 65
    assert len(PRE_PHASE_ONE_IN_SCOPE_COLUMNS) == 32
    assert len(PHASE_ONE_COLUMNS) == 16
    assert len(TARGET_COLUMNS) == 48
    assert PRE_PHASE_ONE_IN_SCOPE_COLUMNS | PHASE_ONE_COLUMNS == TARGET_COLUMNS
    assert in_scope == TARGET_COLUMNS
    assert set(names) >= TARGET_COLUMNS
    assert "ChargeClass" not in TARGET_COLUMNS
    assert set(names) == TARGET_COLUMNS | {"ChargeClass"} | FEATURE_GATED_COLUMNS


def test_every_target_column_has_a_non_null_value(
    non_null_values: dict[str, set[Any]],
) -> None:
    """Every target column has at least one non-null value across the matrix."""
    missing = sorted(column for column in TARGET_COLUMNS if not non_null_values[column])
    assert not missing, missing_columns_message(missing)
