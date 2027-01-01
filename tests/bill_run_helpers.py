"""Run one scenario through CUR 2.0, FOCUS and ground truth, and compare the three."""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.focus_files import read_focus_table
from curgen.observers.cur2 import CUR2Observer
from curgen.observers.focus import FocusObserver
from curgen.observers.ground_truth import GroundTruthObserver
from curgen.scenario import ScenarioConfig, resolve_payer_account_ids

TEACHING = Path(__file__).parent.parent / "scenarios" / "teaching"

#: Line item types whose public On-Demand cost is usage a checkpoint counts.
USAGE_TYPES = frozenset({"Usage", "DiscountedUsage", "SavingsPlanCoveredUsage"})


@dataclass(frozen=True)
class BillRun:
    """A finished run and the rows of its three outputs."""

    director: FluxDirector
    output_dir: Path
    cur: list[dict[str, Any]]
    focus: list[dict[str, Any]]
    truth: list[dict[str, Any]]

    def hour(self, value: datetime) -> int:
        """The simulation hour of a timestamp in any of the outputs."""
        start = self.director.scenario.simulation.start_date.replace(tzinfo=None)
        return int((value.replace(tzinfo=None) - start) / timedelta(hours=1))

    def checkpoints(self) -> dict[int, dict[str, Any]]:
        """Ground truth's hourly checkpoints by simulation hour."""
        return {
            self.hour(datetime.fromisoformat(record["timestamp"])): record
            for record in self.truth
            if record["event_type"] == "hourly_checkpoint"
        }

    def changes(self, *, cause: str | None = None) -> list[dict[str, Any]]:
        """Ground truth's state changes, optionally of one cause."""
        return [
            record
            for record in self.truth
            if record["event_type"] == "state_change" and cause in (None, record["cause"])
        ]

    def warnings(self) -> list[str]:
        """What the director recorded about events that did nothing."""
        return [str(warning["reason"]) for warning in self.director.event_warnings]


def teaching_scenario(name: str) -> dict[str, Any]:
    """The parsed YAML of a teaching scenario."""
    config: dict[str, Any] = yaml.safe_load((TEACHING / f"{name}.yaml").read_text())
    return config


def run_bill(
    config: dict[str, Any] | ScenarioConfig, output_dir: Path, pricing_file: Path | None = None
) -> BillRun:
    """Run ``config`` with all three observers, on the bundled prices unless told otherwise.

    A parsed YAML file has not had its anomalies turned into events yet; pass what
    :func:`curgen.scenario.load_scenario` returns to include them.
    """
    scenario = ScenarioConfig.model_validate(config) if isinstance(config, dict) else config
    director = FluxDirector(scenario=scenario, output_dir=output_dir, pricing_file=pricing_file)
    for bill in (CUR2Observer, FocusObserver):
        director.add_observer(
            bill(
                output_dir=output_dir,
                world_state=director.world,
                pricing_loader=director.pricing_loader,
                interval_ledger=director.interval_ledger,
                commitment_ledger=director.commitment_ledger,
                scenario=scenario,
            )
        )
    truth_observer = GroundTruthObserver(
        output_dir=output_dir,
        world_state=director.world,
        pricing_loader=director.pricing_loader,
        commitment_ledger=director.commitment_ledger,
        payer_account_ids=resolve_payer_account_ids(scenario.simulation.accounts),
    )
    if scenario.anomalies:
        truth_observer.set_anomaly_definitions(scenario.anomalies)
    director.add_observer(truth_observer)
    director.run()
    truth = [
        json.loads(line)
        for path in sorted((output_dir / "ground_truth").glob("*.jsonl"))
        for line in path.read_text().splitlines()
    ]
    return BillRun(
        director,
        output_dir,
        read_cur2_table(output_dir).to_pylist(),
        read_focus_table(output_dir).to_pylist(),
        truth,
    )


def by_hour(run: BillRun, column: str, types: frozenset[str] = USAGE_TYPES) -> dict[int, float]:
    """Sum a CUR 2.0 column per simulation hour over rows of the given types."""
    totals: defaultdict[int, float] = defaultdict(float)
    for row in run.cur:
        if row["line_item_line_item_type"] in types:
            totals[run.hour(row["line_item_usage_start_date"])] += row[column] or 0.0
    return totals


def assert_outputs_agree(run: BillRun) -> None:
    """The bill, FOCUS and ground truth report the same money.

    On-Demand cost is compared hour by hour. Billed and amortized cost are compared
    over the run, because CUR 2.0 writes a reservation's hourly fees once a month.
    """
    checkpoints = run.checkpoints()
    on_demand = by_hour(run, "pricing_public_on_demand_cost")
    for hour, record in checkpoints.items():
        expected = record.get("total_on_demand_cost", record["total_expected_cost"])
        assert on_demand.get(hour, 0.0) == pytest.approx(expected, abs=1e-9), hour

    billed = sum(row["line_item_unblended_cost"] for row in run.cur)
    assert float(sum(row["BilledCost"] for row in run.focus)) == pytest.approx(billed, abs=1e-6)
    assert sum(
        record.get("total_billed_cost", record["total_expected_cost"])
        for record in checkpoints.values()
    ) == pytest.approx(billed, abs=1e-6)
    assert float(sum(row["EffectiveCost"] for row in run.focus)) == pytest.approx(
        sum(record["total_expected_cost"] for record in checkpoints.values()), abs=1e-6
    )


def assert_deltas_add_up(run: BillRun) -> None:
    """Each checkpoint's On-Demand cost is the one before plus the changes between them."""
    running: float | None = None
    for record in run.truth:
        if record["event_type"] == "hourly_checkpoint":
            cost = record.get("total_on_demand_cost", record["total_expected_cost"])
            running = cost if running is None else running
            assert cost == pytest.approx(running, abs=1e-9), record["timestamp"]
        elif running is not None:
            running += record.get("cost_delta", 0.0)
