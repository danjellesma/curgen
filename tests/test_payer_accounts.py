"""Consolidated billing: ``AccountConfig.payer_account_id`` decides who pays.

The payer column is the payer's ID on every member's row, while the usage account stays the
member's. An account without a payer pays for itself. ``test_focus_identity.py`` covers the
account names and types FOCUS reports alongside the IDs.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from curgen.cur2_files import read_cur2_table
from curgen.focus_files import read_focus_table
from curgen.scenario import AccountConfig, SimulationConfig, resolve_accounts
from tests.cli_helpers import TEACHING_DIR, simulate

PAYER = "100000000000"
PROD = "200000000000"
STAGING = "300000000000"
SANDBOX = "400000000000"
OUTSIDER = "500000000000"


def _account(account_id: str, payer: str | None = None) -> AccountConfig:
    return AccountConfig(
        id=account_id, name=f"name-{account_id}", regions=["us-east-1"], payer_account_id=payer
    )


@pytest.mark.parametrize(
    ("scenario", "pairs"),
    [
        ("consolidated_billing", {(PAYER, PROD), (PAYER, STAGING), (PAYER, SANDBOX)}),
        ("multi_account_simple", {(n * 12, n * 12) for n in "123"}),
    ],
)
def test_rows_name_the_payer_and_the_account_that_used_the_resource(
    tmp_path: Path, scenario: str, pairs: set[tuple[str, str]]
) -> None:
    run_dir = simulate(TEACHING_DIR / f"{scenario}.yaml", tmp_path, "--focus")
    cur = read_cur2_table(run_dir).to_pylist()
    focus = read_focus_table(run_dir).to_pylist()
    assert {(r["bill_payer_account_id"], r["line_item_usage_account_id"]) for r in cur} == pairs
    assert {(r["BillingAccountId"], r["SubAccountId"]) for r in focus} == pairs
    if scenario == "consolidated_billing":
        assert {row["bill_payer_account_name"] for row in cur} == {"Payer"}


def test_accounts_resolve_to_their_place_in_the_hierarchy() -> None:
    accounts = [_account(PAYER), _account(PROD, PAYER), _account(OUTSIDER)]
    resolved: list[tuple[Any, ...]] = [
        (a.id, a.name, a.payer_id, a.payer_name, a.account_type)
        for a in resolve_accounts(accounts).values()
    ]
    assert resolved == [
        (PAYER, f"name-{PAYER}", PAYER, f"name-{PAYER}", "Management Account"),
        (PROD, f"name-{PROD}", PAYER, f"name-{PAYER}", "Member Account"),
        (OUTSIDER, f"name-{OUTSIDER}", OUTSIDER, f"name-{OUTSIDER}", "Standalone"),
    ]


@pytest.mark.parametrize(
    ("accounts", "error"),
    [
        ([_account(PROD, PROD)], f"{PROD}.*own payer_account_id"),
        ([_account(PROD, OUTSIDER)], f"{OUTSIDER}.*does not match any account"),
        (
            [_account(OUTSIDER), _account(PAYER, OUTSIDER), _account(PROD, PAYER)],
            "Chained payer hierarchies are not supported",
        ),
    ],
)
def test_impossible_hierarchies_are_rejected(accounts: list[AccountConfig], error: str) -> None:
    with pytest.raises(ValidationError, match=error):
        SimulationConfig(start_date="2024-01-01T00:00:00", duration_hours=24, accounts=accounts)


def test_payer_must_be_an_account_id() -> None:
    with pytest.raises(ValidationError, match="12-digit string"):
        _account(PROD, "not-an-id")
