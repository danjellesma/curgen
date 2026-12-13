"""Multi-region pricing fidelity test.

Proves that two
otherwise-identical resources placed in different AWS regions, using a
service with real (not fabricated) multi-region pricing data, bill at that
region's actual differing published rate in the same scenario's CUR2
output -- not a flat fallback price.

Uses scenarios/teaching/multi_region.yaml, which places two identical
CloudWatch Logs log groups (10 GiB stored, 100 GiB/month ingested) in
us-east-1 and us-west-1. Per pricing/aws_pricing.json those regions have
genuinely different CloudWatch Logs rates ($0.50/$0.030 vs $0.57/$0.033
per GB), unlike some of the other 5 services with multi-region data (e.g.
KMS, whose per-region rates in aws_pricing.json are identical everywhere).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.observers.cur2 import CUR2Observer
from curgen.observers.ground_truth import GroundTruthObserver
from curgen.scenario import load_scenario

SCENARIO_PATH = "scenarios/teaching/multi_region.yaml"
PRICING_PATH = Path(__file__).parent.parent / "pricing" / "aws_pricing.json"

STORED_GB = 10.0
INGESTED_GB_PER_MONTH = 100.0
HOURS_PER_MONTH = 730.0


def _expected_hourly_rate(region: str) -> float:
    """Compute the expected hourly rate directly from the raw pricing JSON.

    Deliberately independent of curgen.pricing.PricingLoader: reading the
    JSON straight, rather than going through the same lookup code the CUR
    output itself uses, is what makes this an actual check of the *data*
    (real published per-region rates) rather than a tautology that would
    pass even if region keying were broken on both sides identically.
    """
    region_data = json.loads(PRICING_PATH.read_text())["services"]["cloudwatchlogs"][region]
    storage_cost = region_data["storage_per_gb_month"] * STORED_GB / HOURS_PER_MONTH
    ingestion_cost = region_data["ingestion_per_gb"] * INGESTED_GB_PER_MONTH / HOURS_PER_MONTH
    return storage_cost + ingestion_cost


def _run_scenario(output_dir: Path) -> None:
    scenario = load_scenario(SCENARIO_PATH)
    # This test compares published per-region rates against the priced
    # quantity the scenario declares, so leave the quantities flat.
    scenario.demand.enabled = False
    director = FluxDirector(
        scenario=scenario,
        output_dir=output_dir,
        scenario_path=SCENARIO_PATH,
    )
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


def test_multi_region_scenario_loads() -> None:
    """The scenario is valid and places the two accounts in different regions."""
    scenario = load_scenario(SCENARIO_PATH)
    regions = {account.regions[0] for account in scenario.simulation.accounts}
    assert regions == {"us-east-1", "us-west-1"}


def test_cloudwatchlogs_bills_differing_real_regional_rates(tmp_path: Path) -> None:
    """The two log groups bill at their own region's real, differing rate."""
    _run_scenario(tmp_path)

    table = read_cur2_table(tmp_path)
    rows = table.to_pylist()

    east_rows = [r for r in rows if r["product_region_code"] == "us-east-1"]
    west_rows = [r for r in rows if r["product_region_code"] == "us-west-1"]

    # CloudWatch Logs decomposes into 2 line items (Storage + Ingestion) per
    # log group, and each scenario account creates exactly one log group.
    assert len(east_rows) == 2
    assert len(west_rows) == 2

    east_cost = sum(r["line_item_unblended_cost"] for r in east_rows)
    west_cost = sum(r["line_item_unblended_cost"] for r in west_rows)

    expected_east_rate = _expected_hourly_rate("us-east-1")
    expected_west_rate = _expected_hourly_rate("us-west-1")

    # Sanity: the two regions really do have different published rates.
    assert expected_east_rate != expected_west_rate

    assert east_cost == pytest.approx(expected_east_rate)
    assert west_cost == pytest.approx(expected_west_rate)
    assert west_cost > east_cost

    # Rate column also reflects the real per-region rates directly, not just
    # the derived cost.
    east_rates = sorted(r["line_item_unblended_rate"] for r in east_rows)
    west_rates = sorted(r["line_item_unblended_rate"] for r in west_rows)
    assert east_rates != west_rates
