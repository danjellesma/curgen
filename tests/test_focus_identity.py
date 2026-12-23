"""FOCUS account, provider and unit-price columns.

Built directly over an interval ledger for a self-paying account and for a
payer with two members, whose names and types FOCUS reports separately.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pyarrow as pa  # type: ignore[import-untyped]
import pytest

from curgen.billing_interval import IntervalLedger
from curgen.focus_files import read_focus_table
from curgen.models import EC2Resource, ResourceState
from curgen.observers.focus import FocusObserver
from curgen.pricing import PricingLoader
from curgen.scenario import AccountConfig, ScenarioConfig, SimulationConfig
from curgen.world import WorldState

T0 = datetime(2026, 1, 1, 0, 0, 0)
T0_UTC = T0.replace(tzinfo=UTC)
REGION = "us-east-1"
INSTANCE_TYPE = "m5.large"

STANDALONE_ID = "111122223333"
STANDALONE_NAME = "Standalone Account"

PAYER_ID = "100000000000"
PAYER_NAME = "Payer"
PROD_ID = "200000000000"
PROD_NAME = "Prod"
STAGING_ID = "300000000000"
STAGING_NAME = "Staging"

#: Every column this wave populates. All must be non-null on a real run.
#: Columns that must equal ``ListUnitPrice`` exactly (no negotiated pricing).
UNIT_PRICE_COLUMNS = (
    "ContractedUnitPrice",
    "PricingCurrencyContractedUnitPrice",
    "PricingCurrencyListUnitPrice",
)


def make_ec2(
    resource_id: str,
    *,
    account_id: str = STANDALONE_ID,
    tags: dict[str, str] | None = None,
) -> EC2Resource:
    """Build a running EC2 resource with sensible defaults for observer tests."""
    return EC2Resource(
        id=resource_id,
        account_id=account_id,
        region=REGION,
        state=ResourceState.RUNNING,
        created_at=T0,
        instance_type=INSTANCE_TYPE,
        launch_time=T0,
        tags=tags or {},
    )


def make_scenario(accounts: list[AccountConfig], *, seed: int = 42) -> ScenarioConfig:
    """Build an in-process scenario from an explicit account list."""
    return ScenarioConfig(
        company="TestCo",
        seed=seed,
        simulation=SimulationConfig(
            start_date=T0,
            duration_hours=8,
            accounts=accounts,
        ),
    )


def standalone_scenario(*, seed: int = 42) -> ScenarioConfig:
    """Scenario with one self-paying account."""
    return make_scenario(
        [AccountConfig(id=STANDALONE_ID, name=STANDALONE_NAME, regions=[REGION])],
        seed=seed,
    )


def consolidated_scenario(*, seed: int = 42) -> ScenarioConfig:
    """Scenario with a management account and two member accounts."""
    return make_scenario(
        [
            AccountConfig(id=PAYER_ID, name=PAYER_NAME, regions=[REGION]),
            AccountConfig(id=PROD_ID, name=PROD_NAME, regions=[REGION], payer_account_id=PAYER_ID),
            AccountConfig(
                id=STAGING_ID,
                name=STAGING_NAME,
                regions=[REGION],
                payer_account_id=PAYER_ID,
            ),
        ],
        seed=seed,
    )


def running_ledger(resources: list[EC2Resource], hours: int = 3) -> IntervalLedger:
    """Open one interval per resource at T0 and close them ``hours`` later."""
    ledger = IntervalLedger()
    for resource in resources:
        ledger.record_change(resource, T0)
    ledger.close_all(T0 + timedelta(hours=hours))
    return ledger


def run_focus(
    tmp_path: Path,
    ledger: IntervalLedger,
    scenario: ScenarioConfig,
) -> pa.Table:
    """Finalize a FocusObserver into ``tmp_path`` and read the emitted table."""
    observer = FocusObserver(
        output_dir=tmp_path,
        world_state=WorldState(seed=1),
        pricing_loader=PricingLoader(),
        interval_ledger=ledger,
        scenario=scenario,
    )
    observer.finalize()
    return read_focus_table(tmp_path)


def pylist(table: pa.Table, name: str) -> list[Any]:
    """Return a column's contents as Python objects."""
    return table.column(name).to_pylist()


class TestStandaloneIdentityColumns:
    """A self-paying account still has a complete, non-null identity row."""

    @pytest.fixture
    def table(self, tmp_path: Path) -> pa.Table:
        return run_focus(
            tmp_path,
            running_ledger([make_ec2("i-standalone", tags={"team": "a"})]),
            standalone_scenario(),
        )

    def test_standalone_account_identity_values(self, table: pa.Table) -> None:
        assert set(pylist(table, "BillingAccountId")) == {STANDALONE_ID}
        assert set(pylist(table, "SubAccountId")) == {STANDALONE_ID}
        assert set(pylist(table, "BillingAccountName")) == {STANDALONE_NAME}
        assert set(pylist(table, "SubAccountName")) == {STANDALONE_NAME}
        assert set(pylist(table, "BillingAccountType")) == {"Standalone"}
        assert set(pylist(table, "SubAccountType")) == {"Account"}
        assert set(pylist(table, "HostProviderName")) == {"AWS"}
        assert set(pylist(table, "ServiceProviderName")) == {"AWS"}

    def test_unit_prices_equal_list_unit_price(self, table: pa.Table) -> None:
        list_prices = pylist(table, "ListUnitPrice")
        assert all(price > 0 for price in list_prices)
        for column in UNIT_PRICE_COLUMNS:
            assert pylist(table, column) == list_prices, column


class TestConsolidatedBillingIdentityColumns:
    """Payer and member names/types reflect the consolidated hierarchy."""

    @pytest.fixture
    def table(self, tmp_path: Path) -> pa.Table:
        ledger = running_ledger(
            [
                make_ec2("i-prod", account_id=PROD_ID),
                make_ec2("i-staging", account_id=STAGING_ID),
            ]
        )
        return run_focus(tmp_path, ledger, consolidated_scenario())

    def test_billing_account_is_the_payer(self, table: pa.Table) -> None:
        assert set(pylist(table, "BillingAccountId")) == {PAYER_ID}
        assert set(pylist(table, "BillingAccountName")) == {PAYER_NAME}
        assert set(pylist(table, "BillingAccountType")) == {"Management Account"}

    def test_sub_account_is_the_member(self, table: pa.Table) -> None:
        ids, names = pylist(table, "SubAccountId"), pylist(table, "SubAccountName")
        assert set(zip(ids, names, strict=True)) == {
            (PROD_ID, PROD_NAME),
            (STAGING_ID, STAGING_NAME),
        }
        assert set(pylist(table, "SubAccountType")) == {"Account"}
