"""The bill for a known fleet, hour by hour, at the published rates.

``scenarios/teaching/cost_change_detection.yaml`` launches, stops and terminates instances on a
fixed timeline, so every hour's rows and cost can be worked out by hand from the scenario and the
pricing JSON (read here directly, not through ``PricingLoader``).
"""

from __future__ import annotations

import json
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.observers.cur2 import CUR2Observer
from curgen.observers.ground_truth import GroundTruthObserver
from curgen.scenario import load_scenario

REPO_ROOT = Path(__file__).parent.parent
SCENARIO_PATH = REPO_ROOT / "scenarios" / "teaching" / "cost_change_detection.yaml"
# CUR 2.0 timestamps are UTC with no time zone attached.
START = datetime(2024, 1, 1)
HOURS = 72

pytestmark = pytest.mark.slow


def _expected_fleet(hour: int) -> dict[str, int]:
    """Billed instances per type in ``hour``, from the scenario's comments.

    A launch finishes within its hour and bills from the next one; a stop or a termination
    ends billing at once.
    """
    fleet = {}
    if hour >= 1:
        fleet["t3.micro"] = 10 if hour < 24 else 5
    if hour >= 13:
        fleet["m5.large"] = 5 if hour < 36 else 3
    return fleet


@pytest.fixture(scope="module")
def output_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """One run of the scenario with the CUR 2.0 and ground-truth observers."""
    out = tmp_path_factory.mktemp("accuracy")
    scenario = load_scenario(str(SCENARIO_PATH))
    director = FluxDirector(scenario=scenario, output_dir=out)
    director.add_observer(
        CUR2Observer(
            output_dir=out,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
            interval_ledger=director.interval_ledger,
            scenario=scenario,
        )
    )
    director.add_observer(
        GroundTruthObserver(
            output_dir=out,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
        )
    )
    director.run()
    return out


@pytest.fixture(scope="module")
def cur_rows(output_dir: Path) -> list[dict[str, Any]]:
    return read_cur2_table(output_dir).to_pylist()


@pytest.fixture(scope="module")
def published_rates() -> dict[str, float]:
    """us-east-1 on-demand rate per instance type."""
    data = json.loads((REPO_ROOT / "pricing" / "aws_pricing.json").read_text())
    types = data["services"]["ec2"]["us-east-1"]
    return {name: types[name]["hourly_price"] for name in ("t3.micro", "m5.large")}


def _hour(row: dict[str, Any]) -> int:
    return int((row["line_item_usage_start_date"] - START) / timedelta(hours=1))


def test_each_hour_bills_exactly_the_running_fleet(cur_rows: list[dict[str, Any]]) -> None:
    """Stopped and terminated instances drop out; nothing is billed twice."""
    billed: dict[int, Counter[str]] = {hour: Counter() for hour in range(HOURS)}
    for row in cur_rows:
        billed[_hour(row)][row["product_instance_type"]] += 1
    assert billed == {hour: _expected_fleet(hour) for hour in range(HOURS)}
    assert len({(r["line_item_resource_id"], _hour(r)) for r in cur_rows}) == len(cur_rows)


def test_each_row_bills_one_hour_at_the_published_rate(
    cur_rows: list[dict[str, Any]], published_rates: dict[str, float]
) -> None:
    for row in cur_rows:
        rate = published_rates[row["product_instance_type"]]
        assert row["line_item_usage_amount"] == 1.0
        assert float(row["line_item_unblended_rate"]) == rate
        assert row["line_item_unblended_cost"] == rate


def test_hourly_checkpoints_match_the_bill(
    output_dir: Path, published_rates: dict[str, float]
) -> None:
    """Ground truth reports the same run rate for every billed hour."""
    checkpoints = {
        record["hour"]: record["total_expected_cost"]
        for path in (output_dir / "ground_truth").glob("*.jsonl")
        for record in map(json.loads, path.read_text().splitlines())
        if record["event_type"] == "hourly_checkpoint"
    }
    assert sorted(checkpoints) == list(range(HOURS))
    for hour, cost in checkpoints.items():
        expected = sum(
            published_rates[name] * count for name, count in _expected_fleet(hour).items()
        )
        assert cost == pytest.approx(expected), hour
