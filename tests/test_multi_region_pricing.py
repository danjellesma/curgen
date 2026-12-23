"""Identical resources in two regions bill at each region's own published rate.

``scenarios/teaching/multi_region.yaml`` places the same CloudWatch Logs log group in us-east-1 and
us-west-1, whose storage and ingestion rates both differ. The expected cost is read straight from
the pricing JSON rather than through ``PricingLoader``, so broken region keying cannot cancel out.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.observers.cur2 import CUR2Observer
from curgen.scenario import load_scenario

REPO_ROOT = Path(__file__).parent.parent
SCENARIO_PATH = REPO_ROOT / "scenarios" / "teaching" / "multi_region.yaml"
PRICING_PATH = REPO_ROOT / "pricing" / "aws_pricing.json"

STORED_GB = 10.0
INGESTED_GB_PER_MONTH = 100.0
HOURS_PER_MONTH = 730.0


def test_cloudwatchlogs_bills_differing_real_regional_rates(tmp_path: Path) -> None:
    scenario = load_scenario(str(SCENARIO_PATH))
    # The expected cost comes from the declared quantities, so keep them flat.
    scenario.demand.enabled = False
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
    director.run()

    billed: dict[str, list[float]] = {}
    for row in read_cur2_table(tmp_path).to_pylist():
        billed.setdefault(row["product_region_code"], []).append(row["line_item_unblended_cost"])

    published = json.loads(PRICING_PATH.read_text())["services"]["cloudwatchlogs"]
    expected = {
        region: sorted(
            [
                published[region]["storage_per_gb_month"] * STORED_GB / HOURS_PER_MONTH,
                published[region]["ingestion_per_gb"] * INGESTED_GB_PER_MONTH / HOURS_PER_MONTH,
            ]
        )
        for region in ("us-east-1", "us-west-1")
    }
    assert expected["us-west-1"][0] > expected["us-east-1"][0]
    assert expected["us-west-1"][1] > expected["us-east-1"][1]
    assert {region: sorted(costs) for region, costs in billed.items()} == {
        region: pytest.approx(costs) for region, costs in expected.items()
    }
