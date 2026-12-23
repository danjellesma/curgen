"""Resources are created in, and billed to, the account the scenario names.

These tests read the bill rather than the parsed scenario: a scenario can declare several
accounts while every resource lands in the first.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from curgen.cur2_files import read_cur2_table
from curgen.scenario import ScriptedEvent
from tests.cli_helpers import TEACHING_DIR, run_cli, simulate, write_scenario

PRODUCTION = "1" * 12
DEVELOPMENT = "2" * 12
SANDBOX = "3" * 12
MULTI_ACCOUNT = TEACHING_DIR / "multi_account_simple.yaml"


def _billed_instances(run_dir: Path) -> Counter[tuple[str, str]]:
    """How many distinct instances of each type each account was billed for."""
    seen = {
        (
            row["line_item_usage_account_id"],
            row["product_instance_type"],
            row["line_item_resource_id"],
        )
        for row in read_cur2_table(run_dir).to_pylist()
        if row["product_instance_type"]
    }
    assert len({resource for _, _, resource in seen}) == len(seen), "a resource changed account"
    return Counter((account, instance_type) for account, instance_type, _ in seen)


def test_every_event_bills_to_its_own_account(tmp_path: Path) -> None:
    assert _billed_instances(simulate(MULTI_ACCOUNT, tmp_path)) == {
        (PRODUCTION, "m5.large"): 20,
        (DEVELOPMENT, "t3.medium"): 15,
        (SANDBOX, "t3.small"): 5,
        (SANDBOX, "t3.micro"): 8,
        (SANDBOX, "t3.large"): 15,
    }


def test_baseline_bills_to_its_own_account_and_defaults_to_the_first(tmp_path: Path) -> None:
    ec2 = {"service": "ec2", "instance_type": "t3.micro"}
    scenario = write_scenario(
        tmp_path / "scenario.yaml",
        MULTI_ACCOUNT,
        scripted_events=[
            {"hour": 0, "action": "launch_instances", "count": 1, "instance_type": "t3.small"}
        ],
        baseline={
            "resources": [
                {**ec2, "count": 3, "account_id": SANDBOX},
                {**ec2, "count": 2, "account_id": DEVELOPMENT},
                {**ec2, "count": 1},
            ]
        },
    )
    assert _billed_instances(simulate(scenario, tmp_path / "out")) == {
        (SANDBOX, "t3.micro"): 3,
        (DEVELOPMENT, "t3.micro"): 2,
        (PRODUCTION, "t3.micro"): 1,
        (PRODUCTION, "t3.small"): 1,
    }


@pytest.mark.parametrize(
    ("section", "place"),
    [
        (
            {
                "scripted_events": [
                    {"hour": 5, "action": "launch_instances", "account_id": "9" * 12}
                ]
            },
            "scripted event at hour 5",
        ),
        (
            {"baseline": {"resources": [{"service": "rds", "count": 1, "account_id": "9" * 12}]}},
            "baseline rds",
        ),
        (
            {"baseline": {"waste": [{"type": "idle_rds", "count": 1, "account_id": "9" * 12}]}},
            "baseline idle_rds",
        ),
    ],
)
def test_undeclared_account_stops_the_run_and_names_the_culprit(
    tmp_path: Path, section: dict[str, Any], place: str
) -> None:
    """A mistyped ID would otherwise surface part-way through, or bill to the wrong account."""
    scenario = write_scenario(tmp_path / "scenario.yaml", MULTI_ACCOUNT, **section)
    result = run_cli("run", "--scenario", scenario, "--output", tmp_path / "out", "-q")
    assert result.code == 1
    assert f"{place}" in result.err
    assert "9" * 12 in result.err
    assert f"Declared accounts: {PRODUCTION}, {DEVELOPMENT}, {SANDBOX}" in result.err


def test_misspelled_event_field_warns(caplog: pytest.LogCaptureFixture) -> None:
    """``acount_id`` would otherwise silently place the resource in the first account."""
    with caplog.at_level("WARNING"):
        ScriptedEvent(hour=0, action="launch_instances", account_id=PRODUCTION, count=2)
        assert caplog.text == ""
        ScriptedEvent(hour=0, action="launch_instances", acount_id=PRODUCTION)
    assert "acount_id" in caplog.text
    assert "unrecognized" in caplog.text.lower()
