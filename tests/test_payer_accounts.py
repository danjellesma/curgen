"""Payer/member account hierarchy tests.

Covers `AccountConfig.payer_account_id`, the cross-account validation on
`SimulationConfig`, the `resolve_payer_account_ids` helper, and the resulting
CUR2/FOCUS output shape: `bill_payer_account_id`/`BillingAccountId` should be
constant (the payer's ID) across every member row while
`line_item_usage_account_id`/`SubAccountId` varies per member, as today.

Also guards the standalone-accounts case (no `payer_account_id` anywhere, as
in `scenarios/teaching/multi_account_simple.yaml`) stays unaffected: every
account is implicitly its own payer, so the two id columns must stay equal.
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from pydantic import ValidationError

from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.focus_files import read_focus_table
from curgen.observers.cur2 import CUR2Observer
from curgen.observers.focus import FocusObserver
from curgen.scenario import (
    AccountConfig,
    SimulationConfig,
    load_scenario,
    resolve_accounts,
    resolve_payer_account_ids,
)

if TYPE_CHECKING:
    from curgen.scenario import ScenarioConfig

SCENARIOS = Path(__file__).parent.parent / "scenarios"
CONSOLIDATED = SCENARIOS / "teaching" / "consolidated_billing.yaml"
MULTI_ACCOUNT = SCENARIOS / "teaching" / "multi_account_simple.yaml"

PAYER = "100000000000"
PROD = "200000000000"
STAGING = "300000000000"
SANDBOX = "400000000000"

START = "2024-01-01T00:00:00"


@pytest.fixture
def output_dir():
    """Create a temporary directory for test output."""
    with tempfile.TemporaryDirectory() as tmpdir:
        yield Path(tmpdir)


def run_simulation(scenario: ScenarioConfig, output_dir: Path) -> FluxDirector:
    """Run a full simulation with CUR2 and FOCUS observers attached."""
    director = FluxDirector(scenario=scenario, output_dir=output_dir)
    director.add_observer(
        CUR2Observer(
            output_dir=output_dir,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
            interval_ledger=director.interval_ledger,
            scenario=scenario,
        )
    )
    director.add_observer(
        FocusObserver(
            output_dir=output_dir,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
            interval_ledger=director.interval_ledger,
            scenario=scenario,
        )
    )
    director.run()
    return director


def read_cur_rows(output_dir: Path) -> list[dict[str, object]]:
    return read_cur2_table(output_dir).to_pylist()


def read_focus_rows(output_dir: Path) -> list[dict[str, object]]:
    return read_focus_table(output_dir).to_pylist()


@pytest.fixture
def consolidated_output(output_dir: Path) -> Path:
    run_simulation(load_scenario(str(CONSOLIDATED)), output_dir)
    return output_dir


@pytest.fixture
def multi_account_output(output_dir: Path) -> Path:
    run_simulation(load_scenario(str(MULTI_ACCOUNT)), output_dir)
    return output_dir


class TestCUR2PayerSplit:
    """CUR2 payer-id column must be constant; usage-account-id must vary."""

    def test_bill_payer_account_id_is_constant(self, consolidated_output: Path) -> None:
        rows = read_cur_rows(consolidated_output)
        assert rows, "expected billable rows in consolidated_billing output"
        payer_ids = {row["bill_payer_account_id"] for row in rows}
        assert payer_ids == {PAYER}

    def test_line_item_usage_account_id_varies_per_member(self, consolidated_output: Path) -> None:
        rows = read_cur_rows(consolidated_output)
        usage_ids = {row["line_item_usage_account_id"] for row in rows}
        assert usage_ids == {PROD, STAGING, SANDBOX}

    def test_payer_and_usage_account_id_differ_for_member_rows(
        self, consolidated_output: Path
    ) -> None:
        rows = read_cur_rows(consolidated_output)
        for row in rows:
            assert row["bill_payer_account_id"] == PAYER
            assert row["line_item_usage_account_id"] != row["bill_payer_account_id"]

    def test_bill_payer_account_name_resolves_to_payer_name(
        self, consolidated_output: Path
    ) -> None:
        rows = read_cur_rows(consolidated_output)
        names = {row["bill_payer_account_name"] for row in rows}
        assert names == {"Payer"}


class TestFocusPayerSplit:
    """FOCUS BillingAccountId must be constant; SubAccountId must vary."""

    def test_billing_account_id_is_constant(self, consolidated_output: Path) -> None:
        rows = read_focus_rows(consolidated_output)
        assert rows, "expected billable rows in consolidated_billing FOCUS output"
        billing_ids = {row["BillingAccountId"] for row in rows}
        assert billing_ids == {PAYER}

    def test_sub_account_id_varies_per_member(self, consolidated_output: Path) -> None:
        rows = read_focus_rows(consolidated_output)
        sub_ids = {row["SubAccountId"] for row in rows}
        assert sub_ids == {PROD, STAGING, SANDBOX}

    def test_billing_and_sub_account_id_differ_for_member_rows(
        self, consolidated_output: Path
    ) -> None:
        rows = read_focus_rows(consolidated_output)
        for row in rows:
            assert row["BillingAccountId"] == PAYER
            assert row["SubAccountId"] != row["BillingAccountId"]


class TestStandaloneAccountsRegression:
    """Accounts with no payer_account_id must be unaffected (self-payer)."""

    def test_cur2_payer_equals_usage_account_for_every_row(
        self, multi_account_output: Path
    ) -> None:
        rows = read_cur_rows(multi_account_output)
        assert rows
        for row in rows:
            assert row["bill_payer_account_id"] == row["line_item_usage_account_id"]

    def test_focus_billing_equals_sub_account_for_every_row(
        self, multi_account_output: Path
    ) -> None:
        rows = read_focus_rows(multi_account_output)
        assert rows
        for row in rows:
            assert row["BillingAccountId"] == row["SubAccountId"]


class TestResolvePayerAccountIds:
    """Unit tests for the pure resolver helper."""

    def test_self_payer_by_default(self) -> None:
        accounts = [AccountConfig(id=PROD, name="Prod", regions=["us-east-1"])]
        assert resolve_payer_account_ids(accounts) == {PROD: PROD}

    def test_explicit_payer_resolves_to_payer_id(self) -> None:
        accounts = [
            AccountConfig(id=PAYER, name="Payer", regions=["us-east-1"]),
            AccountConfig(id=PROD, name="Prod", regions=["us-east-1"], payer_account_id=PAYER),
        ]
        assert resolve_payer_account_ids(accounts) == {PAYER: PAYER, PROD: PAYER}


class TestResolveAccounts:
    """Unit tests for the richer account resolver used by FOCUS identity columns."""

    def test_standalone_account_is_self_payer(self) -> None:
        accounts = [AccountConfig(id=PROD, name="Prod", regions=["us-east-1"])]
        resolved = resolve_accounts(accounts)
        assert set(resolved) == {PROD}
        account = resolved[PROD]
        assert account.id == PROD
        assert account.name == "Prod"
        assert account.payer_id == PROD
        assert account.payer_name == "Prod"
        assert account.account_type == "Standalone"

    def test_payer_and_member_types_reflect_the_hierarchy(self) -> None:
        accounts = [
            AccountConfig(id=PAYER, name="Payer", regions=["us-east-1"]),
            AccountConfig(id=PROD, name="Prod", regions=["us-east-1"], payer_account_id=PAYER),
            AccountConfig(
                id=STAGING, name="Staging", regions=["us-east-1"], payer_account_id=PAYER
            ),
        ]
        resolved = resolve_accounts(accounts)

        assert resolved[PAYER].account_type == "Management Account"
        assert resolved[PAYER].payer_id == PAYER
        assert resolved[PAYER].payer_name == "Payer"

        for member_id, member_name in ((PROD, "Prod"), (STAGING, "Staging")):
            member = resolved[member_id]
            assert member.account_type == "Member Account"
            assert member.name == member_name
            assert member.payer_id == PAYER
            assert member.payer_name == "Payer"


class TestPayerHierarchyValidation:
    """The three cross-account validation errors from SimulationConfig."""

    def _sim_kwargs(self, accounts: list[AccountConfig]) -> dict[str, object]:
        return {"start_date": START, "duration_hours": 24, "accounts": accounts}

    def test_self_payer_rejected(self) -> None:
        accounts = [
            AccountConfig(id=PROD, name="Prod", regions=["us-east-1"], payer_account_id=PROD)
        ]
        with pytest.raises(ValidationError) as excinfo:
            SimulationConfig(**self._sim_kwargs(accounts))
        message = str(excinfo.value)
        assert "own payer_account_id" in message
        assert PROD in message

    def test_unknown_payer_reference_rejected(self) -> None:
        accounts = [
            AccountConfig(
                id=PROD,
                name="Prod",
                regions=["us-east-1"],
                payer_account_id="999999999999",
            )
        ]
        with pytest.raises(ValidationError) as excinfo:
            SimulationConfig(**self._sim_kwargs(accounts))
        message = str(excinfo.value)
        assert "does not match any account" in message
        assert "999999999999" in message

    def test_chained_hierarchy_rejected(self) -> None:
        # A is B's payer, and A itself also declares a payer -> chain, rejected.
        accounts = [
            AccountConfig(id=PAYER, name="Payer", regions=["us-east-1"]),
            AccountConfig(id=PROD, name="Prod", regions=["us-east-1"], payer_account_id=PAYER),
            AccountConfig(
                id="500000000000",
                name="GrandPayer",
                regions=["us-east-1"],
            ),
        ]
        # Make the payer (A) itself a member of a third account, creating a chain.
        accounts[0] = accounts[0].model_copy(update={"payer_account_id": "500000000000"})
        with pytest.raises(ValidationError) as excinfo:
            SimulationConfig(**self._sim_kwargs(accounts))
        message = str(excinfo.value)
        assert "Chained payer hierarchies are not supported" in message

    def test_valid_single_level_hierarchy_accepted(self) -> None:
        accounts = [
            AccountConfig(id=PAYER, name="Payer", regions=["us-east-1"]),
            AccountConfig(id=PROD, name="Prod", regions=["us-east-1"], payer_account_id=PAYER),
            AccountConfig(
                id=STAGING, name="Staging", regions=["us-east-1"], payer_account_id=PAYER
            ),
        ]
        config = SimulationConfig(**self._sim_kwargs(accounts))
        assert config.accounts[1].payer_account_id == PAYER

    def test_invalid_payer_account_id_format_rejected(self) -> None:
        with pytest.raises(ValidationError, match="12-digit string"):
            AccountConfig(id=PROD, name="Prod", regions=["us-east-1"], payer_account_id="not-an-id")
