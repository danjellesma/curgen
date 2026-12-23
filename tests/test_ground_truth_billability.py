"""Ground truth stops counting a resource whose sub-state stopped billing.

Disabling a CloudFront distribution moves ``cloudfront_state`` and ``enabled``
but leaves the base ``state`` ``ACTIVE``. Ground truth that looked at the base
state alone kept charging for it, so the answer key and CUR 2.0 disagreed for
the rest of the run.
"""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

import pytest

from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.observers.cur2 import CUR2Observer
from curgen.observers.ground_truth import GroundTruthObserver
from curgen.scenario import ScenarioConfig


def test_a_disabled_distribution_leaves_both_ground_truth_and_cur(tmp_path: Path) -> None:
    scenario = ScenarioConfig.model_validate(
        {
            "company": "Test Corp",
            "seed": 42,
            "simulation": {
                "start_date": "2024-01-01T00:00:00",
                "duration_hours": 8,
                "accounts": [{"id": "123456789012", "name": "Prod", "regions": ["us-east-1"]}],
            },
            "scripted_events": [
                {
                    "hour": 0,
                    "action": "create_cloudfront_distributions",
                    "count": 1,
                    "price_class": "PriceClass_All",
                    "data_transfer_gb": 100.0,
                },
                {
                    "hour": 3,
                    "action": "disable_cloudfront_distributions",
                    "selector": "resource_type=cloudfront",
                },
            ],
        }
    )
    director = FluxDirector(scenario=scenario, output_dir=tmp_path)
    director.add_observer(
        CUR2Observer(
            output_dir=tmp_path,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
            interval_ledger=director.interval_ledger,
            scenario=scenario,
        )
    )
    director.add_observer(
        GroundTruthObserver(
            output_dir=tmp_path,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
        )
    )
    director.run()

    truth = {
        record["hour"]: record["total_expected_cost"]
        for path in (tmp_path / "ground_truth").glob("*.jsonl")
        for record in map(json.loads, path.read_text().splitlines())
        if record["event_type"] == "hourly_checkpoint"
    }
    billed: dict[int, float] = defaultdict(float)
    for row in read_cur2_table(tmp_path).to_pylist():
        billed[row["line_item_usage_start_date"].hour] += row["line_item_unblended_cost"]

    # It deploys within hour 0, so hours 1 and 2 are the only ones that bill.
    assert [hour for hour, cost in sorted(truth.items()) if cost > 0] == [1, 2]
    assert [truth[hour] for hour in range(8)] == pytest.approx(
        [billed[hour] for hour in range(8)], abs=1e-9
    )
