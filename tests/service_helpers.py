"""Shared scaffolding for the per-service test modules.

Each service module needs the same three things: a director with a flat demand
curve (so quantities stay at the values a test declares), a way to run a list of
scripted events, and the resulting bill and ground truth read back from disk.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.focus_files import read_focus_table
from curgen.observers.cur2 import CUR2Observer
from curgen.observers.focus import FocusObserver
from curgen.observers.ground_truth import GroundTruthObserver
from curgen.pricing import LineItem, PricingLoader
from curgen.scenario import ScenarioConfig

ACCOUNT = "123456789012"
REGION = "us-east-1"
SECONDS_PER_HOUR = 3600


def make_director(
    output_dir: Path,
    events: Sequence[dict[str, Any]] = (),
    hours: int = 24,
    baseline: Sequence[dict[str, Any]] = (),
    waste: Sequence[dict[str, Any]] = (),
    pricing_file: Path | None = None,
    **config: Any,
) -> FluxDirector:
    """Build a one-account, one-region director with demand variation switched off.

    ``config`` adds top-level scenario sections, such as ``commitments``.
    """
    scenario = ScenarioConfig.model_validate(
        {
            "seed": 42,
            "company": "test-company",
            "simulation": {
                "start_date": "2024-01-15T00:00:00Z",
                "duration_hours": hours,
                "accounts": [{"id": ACCOUNT, "name": "test-account", "regions": [REGION]}],
            },
            "demand": {"enabled": False},
            "baseline": {"resources": list(baseline), "waste": list(waste)},
            "scripted_events": list(events),
            **config,
        }
    )
    return FluxDirector(scenario=scenario, output_dir=output_dir, pricing_file=pricing_file)


@dataclass(frozen=True)
class ServiceRun:
    """A finished run with its CUR 2.0 rows, FOCUS rows and ground-truth records."""

    director: FluxDirector
    cur_rows: list[dict[str, Any]]
    focus_rows: list[dict[str, Any]]
    ground_truth: list[dict[str, Any]]

    def cost_by_hour(self) -> dict[int, float]:
        """Unblended cost per simulation hour; hours without rows are absent."""
        totals: defaultdict[int, float] = defaultdict(float)
        for row in self.cur_rows:
            totals[row["line_item_usage_start_date"].hour] += float(row["line_item_unblended_cost"])
        return dict(totals)

    def focus_cost_by_hour(self) -> dict[int, float]:
        """FOCUS effective cost per simulation hour; hours without rows are absent."""
        totals: defaultdict[int, float] = defaultdict(float)
        for row in self.focus_rows:
            totals[row["ChargePeriodStart"].hour] += float(row["EffectiveCost"])
        return dict(totals)

    def checkpoints(self) -> dict[int, float]:
        """The ground truth's expected estate cost at each hourly checkpoint."""
        return {
            record["hour"]: float(record["total_expected_cost"])
            for record in self.ground_truth
            if record["event_type"] == "hourly_checkpoint"
        }

    def cost_deltas(self) -> list[float]:
        """Every non-zero ground-truth cost change, in order."""
        return [
            float(record["cost_delta"])
            for record in self.ground_truth
            if record["event_type"] == "state_change" and record["cost_delta"]
        ]


def run_events(
    output_dir: Path,
    events: Sequence[dict[str, Any]],
    hours: int,
    baseline: Sequence[dict[str, Any]] = (),
    waste: Sequence[dict[str, Any]] = (),
    pricing_file: Path | None = None,
    **config: Any,
) -> ServiceRun:
    """Run scripted events to the end and read back every output."""
    director = make_director(output_dir, events, hours, baseline, waste, pricing_file, **config)
    for bill_observer in (CUR2Observer, FocusObserver):
        director.add_observer(
            bill_observer(
                output_dir=output_dir,
                world_state=director.world,
                pricing_loader=director.pricing_loader,
                interval_ledger=director.interval_ledger,
                scenario=director.scenario,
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
    ground_truth = [
        json.loads(line)
        for path in sorted((output_dir / "ground_truth").glob("*.jsonl"))
        for line in path.read_text().splitlines()
        if line.strip()
    ]
    return ServiceRun(
        director=director,
        cur_rows=read_cur2_table(output_dir).to_pylist(),
        focus_rows=read_focus_table(output_dir).to_pylist(),
        ground_truth=ground_truth,
    )


def assert_line_items(
    items: Sequence[LineItem], expected: Sequence[tuple[str, str, float, float]]
) -> None:
    """Check each line item's (usage type, unit, quantity, rate), in order."""
    assert [(item.usage_type, item.unit) for item in items] == [row[:2] for row in expected]
    assert [float(item.quantity) for item in items] == pytest.approx([row[2] for row in expected])
    assert [float(item.rate) for item in items] == pytest.approx([row[3] for row in expected])


def rates(loader: PricingLoader, service: str) -> dict[str, Any]:
    """The us-east-1 rates of one service as shipped in the pricing snapshot."""
    return dict(loader.pricing_data["services"][service][REGION])
