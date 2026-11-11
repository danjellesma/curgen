"""Multi-account placement tests.

These tests assert on generated output, not on the parsed scenario. An earlier
generation of account tests checked only that a scenario *declared* several
accounts, which passed while every resource was in fact created in
``accounts[0]`` and only one account ID ever reached the CUR.
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.observers import (
    GroundTruthObserver,
)
from curgen.observers.cur2 import CUR2Observer
from curgen.scenario import load_scenario

if TYPE_CHECKING:
    from curgen.scenario import ScenarioConfig

SCENARIOS = Path(__file__).parent.parent / "scenarios"
MULTI_ACCOUNT = SCENARIOS / "teaching" / "multi_account_simple.yaml"

PRODUCTION = "111111111111"
DEVELOPMENT = "222222222222"
SANDBOX = "333333333333"


@pytest.fixture
def output_dir():
    """Create a temporary directory for test output."""
    with tempfile.TemporaryDirectory() as tmpdir:
        yield Path(tmpdir)


def run_simulation(scenario: ScenarioConfig, output_dir: Path) -> FluxDirector:
    """Run a full simulation with CUR and ground truth observers attached."""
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
        GroundTruthObserver(
            output_dir=output_dir,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
        )
    )
    director.run()
    return director


def read_cur_rows(output_dir: Path) -> list[dict[str, object]]:
    """Read every CUR row produced by a run."""
    return read_cur2_table(output_dir).to_pylist()


@pytest.fixture
def multi_account_output(output_dir: Path) -> Path:
    """Run the multi-account scenario once and share the output."""
    run_simulation(load_scenario(str(MULTI_ACCOUNT)), output_dir)
    return output_dir


class TestMultiAccountOutput:
    """Every declared account must actually appear in generated output."""

    def test_cur_contains_every_declared_account(self, multi_account_output: Path) -> None:
        rows = read_cur_rows(multi_account_output)
        accounts = {row["line_item_usage_account_id"] for row in rows}
        assert accounts == {PRODUCTION, DEVELOPMENT, SANDBOX}

    def test_each_account_has_distinct_cost(self, multi_account_output: Path) -> None:
        rows = read_cur_rows(multi_account_output)
        totals: dict[str, float] = {}
        for row in rows:
            account = row["line_item_usage_account_id"]
            totals[account] = totals.get(account, 0.0) + float(row["line_item_unblended_cost"])

        assert all(total > 0 for total in totals.values())
        # Production runs 20 x m5.large; sandbox and dev are smaller.
        assert totals[PRODUCTION] > totals[SANDBOX]
        assert totals[PRODUCTION] > totals[DEVELOPMENT]

    def test_resource_ids_do_not_cross_accounts(self, multi_account_output: Path) -> None:
        """A resource must bill to exactly one account for its whole lifetime."""
        seen: dict[str, str] = {}
        for row in read_cur_rows(multi_account_output):
            resource_id = row["line_item_resource_id"]
            account = row["line_item_usage_account_id"]
            if resource_id in seen:
                assert seen[resource_id] == account, (
                    f"{resource_id} billed to both {seen[resource_id]} and {account}"
                )
            seen[resource_id] = account


class TestPlacementResolution:
    """Account resolution rules."""

    def test_events_without_account_id_use_first_account(self, output_dir: Path) -> None:
        """Unspecified placement stays on accounts[0], keeping golden output stable."""
        scenario = load_scenario(str(SCENARIOS / "teaching" / "cost_change_detection.yaml"))
        assert all(event.account_id is None for event in scenario.scripted_events)

        run_simulation(scenario, output_dir)

        accounts = {row["line_item_usage_account_id"] for row in read_cur_rows(output_dir)}
        assert accounts == {scenario.simulation.accounts[0].id}

    def test_undeclared_account_fails_fast(self, output_dir: Path) -> None:
        """A mistyped account ID must raise at construction, not mid-simulation."""
        scenario = load_scenario(str(MULTI_ACCOUNT))
        scenario.scripted_events[0].account_id = "999999999999"

        with pytest.raises(ValueError, match="undeclared accounts"):
            FluxDirector(scenario=scenario, output_dir=output_dir)

    def test_error_names_the_offending_event_and_valid_accounts(self, output_dir: Path) -> None:
        scenario = load_scenario(str(MULTI_ACCOUNT))
        scenario.scripted_events[0].account_id = "999999999999"

        with pytest.raises(ValueError) as excinfo:
            FluxDirector(scenario=scenario, output_dir=output_dir)

        message = str(excinfo.value)
        assert "999999999999" in message
        assert PRODUCTION in message

    def test_baseline_entries_respect_account_id(self, output_dir: Path) -> None:
        """Baseline resources land in their declared account, not always the first."""
        scenario = load_scenario(str(MULTI_ACCOUNT))
        scenario.scripted_events = []

        from curgen.scenario import BaselineConfig, BaselineResource

        scenario.baseline = BaselineConfig(
            resources=[
                BaselineResource(
                    service="ec2", count=3, instance_type="t3.micro", account_id=SANDBOX
                ),
                BaselineResource(
                    service="ec2", count=2, instance_type="t3.micro", account_id=DEVELOPMENT
                ),
            ]
        )

        run_simulation(scenario, output_dir)

        accounts = {row["line_item_usage_account_id"] for row in read_cur_rows(output_dir)}
        assert accounts == {SANDBOX, DEVELOPMENT}


class TestUnknownFieldWarning:
    """A misspelled scenario field must not vanish silently."""

    def test_unknown_field_warns(self, caplog: pytest.LogCaptureFixture) -> None:
        from curgen.scenario import ScriptedEvent

        with caplog.at_level("WARNING"):
            ScriptedEvent(hour=0, action="launch_instances", acount_id="111111111111")

        assert "acount_id" in caplog.text
        assert "unrecognized" in caplog.text.lower()

    def test_known_fields_do_not_warn(self, caplog: pytest.LogCaptureFixture) -> None:
        from curgen.scenario import ScriptedEvent

        with caplog.at_level("WARNING"):
            ScriptedEvent(
                hour=0,
                action="launch_instances",
                account_id="111111111111",
                count=2,
                instance_type="t3.micro",
            )

        assert caplog.text == ""
