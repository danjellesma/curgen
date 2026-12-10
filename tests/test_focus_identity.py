"""FOCUS account, provider, invoice and pricing-identity columns.

Covers the Phase 1 wave 1A columns populated directly from the scenario
account hierarchy and the priced line items: ``BillingAccountName``/
``BillingAccountType``, ``SubAccountName``/``SubAccountType``,
``HostProviderName``, ``InvoiceDetailId``, ``PricingCategory`` and the three
contracted/pricing-currency unit-price columns.

The tests build a :class:`~curgen.observers.focus.FocusObserver` directly over
an interval ledger, following the helpers in ``tests/test_focus_observer.py``.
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
from curgen.schemas import focus_schema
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
IDENTITY_COLUMNS = (
    "BillingAccountName",
    "BillingAccountType",
    "SubAccountName",
    "SubAccountType",
    "HostProviderName",
    "InvoiceDetailId",
    "PricingCategory",
    "ContractedUnitPrice",
    "PricingCurrencyContractedUnitPrice",
    "PricingCurrencyListUnitPrice",
)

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

    def test_identity_columns_are_populated(self, table: pa.Table) -> None:
        assert table.num_rows == 3
        for column in IDENTITY_COLUMNS:
            assert table.column(column).null_count == 0, column

    def test_standalone_account_identity_values(self, table: pa.Table) -> None:
        assert set(pylist(table, "BillingAccountId")) == {STANDALONE_ID}
        assert set(pylist(table, "SubAccountId")) == {STANDALONE_ID}
        assert set(pylist(table, "BillingAccountName")) == {STANDALONE_NAME}
        assert set(pylist(table, "SubAccountName")) == {STANDALONE_NAME}
        assert set(pylist(table, "BillingAccountType")) == {"Standalone"}
        assert set(pylist(table, "SubAccountType")) == {"Account"}

    def test_unit_prices_equal_list_unit_price(self, table: pa.Table) -> None:
        list_prices = pylist(table, "ListUnitPrice")
        assert all(price > 0 for price in list_prices)
        for column in UNIT_PRICE_COLUMNS:
            assert pylist(table, column) == list_prices, column

    def test_pricing_category_is_standard(self, table: pa.Table) -> None:
        assert set(pylist(table, "PricingCategory")) == {"Standard"}

    def test_host_provider_matches_service_provider(self, table: pa.Table) -> None:
        host = pylist(table, "HostProviderName")
        assert host == pylist(table, "ServiceProviderName")
        assert set(host) == {"AWS"}

    def test_invoice_detail_ids_are_unique_within_invoice(self, table: pa.Table) -> None:
        invoice_ids = pylist(table, "InvoiceId")
        detail_ids = pylist(table, "InvoiceDetailId")
        assert all(detail_ids)
        assert len(detail_ids) == len(set(detail_ids))
        for invoice_id, detail_id in zip(invoice_ids, detail_ids, strict=True):
            assert detail_id.startswith(f"{invoice_id}-"), (invoice_id, detail_id)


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
        assert set(pylist(table, "SubAccountId")) == {PROD_ID, STAGING_ID}
        assert set(pylist(table, "SubAccountName")) == {PROD_NAME, STAGING_NAME}
        assert set(pylist(table, "SubAccountType")) == {"Account"}

    def test_sub_account_names_match_their_ids(self, table: pa.Table) -> None:
        expected = {PROD_ID: PROD_NAME, STAGING_ID: STAGING_NAME}
        for sub_id, sub_name in zip(
            pylist(table, "SubAccountId"),
            pylist(table, "SubAccountName"),
            strict=True,
        ):
            assert sub_name == expected[sub_id]

    def test_billing_and_sub_account_ids_retain_payer_split_semantics(
        self, table: pa.Table
    ) -> None:
        for row in table.to_pylist():
            assert row["BillingAccountId"] == PAYER_ID
            assert row["SubAccountId"] in {PROD_ID, STAGING_ID}
            assert row["BillingAccountId"] != row["SubAccountId"]


def test_default_focus_version_is_v1_5(tmp_path: Path) -> None:
    """Reading a run without a version selects the v1.5 schema."""
    ledger = running_ledger([make_ec2("i-default")], hours=1)
    table = run_focus(tmp_path, ledger, standalone_scenario(seed=7))
    assert table.schema.equals(focus_schema("1.5"))
    assert "CredentialId" in table.schema.names


class TestInvoiceDetailIdDeterminism:
    """The detail-ID sequence is stable for a fixed seed and row order."""

    def test_same_seed_yields_same_sequence(self, tmp_path: Path) -> None:
        def ledger() -> IntervalLedger:
            return running_ledger(
                [make_ec2("i-a"), make_ec2("i-b"), make_ec2("i-c")],
                hours=4,
            )

        first = run_focus(tmp_path / "first", ledger(), standalone_scenario(seed=7))
        second = run_focus(tmp_path / "second", ledger(), standalone_scenario(seed=7))
        assert pylist(first, "InvoiceDetailId") == pylist(second, "InvoiceDetailId")
        assert pylist(first, "InvoiceId") == pylist(second, "InvoiceId")

    def test_different_seed_changes_the_invoice_namespace(self, tmp_path: Path) -> None:
        ledger = running_ledger([make_ec2("i-a")], hours=2)
        first = run_focus(tmp_path / "first", ledger, standalone_scenario(seed=7))
        second = run_focus(
            tmp_path / "second",
            running_ledger([make_ec2("i-a")], hours=2),
            standalone_scenario(seed=8),
        )
        assert pylist(first, "InvoiceId") != pylist(second, "InvoiceId")
        assert pylist(first, "InvoiceDetailId") != pylist(second, "InvoiceDetailId")
