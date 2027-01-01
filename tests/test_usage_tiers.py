"""Monthly volume tiers: counted across the payer, billed hour by hour, reset each month."""

from __future__ import annotations

import copy
import json
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import yaml

from curgen.billing_interval import BillingInterval
from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.expansion import get_interval_line_items
from curgen.focus_files import read_focus_table
from curgen.observers.cur2 import CUR2Observer
from curgen.observers.focus import FocusObserver
from curgen.observers.ground_truth import GroundTruthObserver
from curgen.pricing import LineItem, PricingLoader, VolumeTier
from curgen.scenario import load_scenario
from curgen.usage_tiers import (
    FIRST_TIER,
    PoolUsage,
    TierMeter,
    apply_tier_mixes,
    apply_usage_tiers,
)
from tests.service_helpers import rates

SCENARIO_PATH = Path(__file__).parent.parent / "scenarios" / "teaching" / "volume_tiers.yaml"
HOUR = timedelta(hours=1)
START = datetime(2024, 1, 1, tzinfo=UTC)

#: usage type -> (GB or requests in each tier but the last)
TIER_SIZES = {
    "USE1-ApiGatewayRequest": [333_000_000, 667_000_000, 19_000_000_000],
    "US-DataTransfer-Out-Bytes": [10_240, 40_960, 102_400, 358_400, 536_576, 4_194_304],
    "DataTransfer-Out-Bytes": [10_240, 40_960, 102_400],
}


def tier_rates(loader: PricingLoader, usage_type: str) -> list[float]:
    """Published unit rates of a meter, first tier first, read straight from the artifact."""
    if usage_type == "USE1-ApiGatewayRequest":
        rest = rates(loader, "apigateway")["REST"]
        above = rest["requests_per_million_above"]
        per_million = [
            rest["requests_per_million"],
            *(above[key] for key in sorted(above, key=int)),
        ]
        return [rate / 1_000_000 for rate in per_million]
    if usage_type == "DataTransfer-Out-Bytes":
        transfer = rates(loader, "s3")["data_transfer"]
        above = transfer["out_per_gb_above"]
        return [transfer["out_per_gb"], *(above[key] for key in sorted(above, key=int))]
    cloudfront = rates(loader, "cloudfront")
    keys = ("first_10tb", "next_40tb", "next_100tb", "next_350tb", "next_524tb")
    last = ("over_1024tb", "over_5120tb")
    return [cloudfront[f"data_transfer_{key}_per_gb"] for key in (*keys, *last)]


def published_cost(usage: float, sizes: list[int], unit_rates: list[float]) -> float:
    """What AWS charges for one month's total usage of a meter."""
    cost, left = 0.0, usage
    for size, rate in zip([*sizes, float("inf")], unit_rates, strict=True):
        used = min(left, size)
        cost += used * rate
        left -= used
    return cost


# --- the meter -------------------------------------------------------------------------


def test_only_the_hour_that_crosses_a_boundary_is_divided() -> None:
    meter = TierMeter()
    usage = {"m": PoolUsage(40, (100, 150))}
    mixes = [meter.advance(START + n * HOUR, usage).get("m", FIRST_TIER) for n in range(6)]
    assert mixes == [
        FIRST_TIER,
        FIRST_TIER,
        ((0, 20, 40), (1, 20, 40)),
        ((1, 30, 40), (2, 10, 40)),
        ((2, 1, 1),),
        ((2, 1, 1),),
    ]


def test_an_hour_ending_exactly_on_a_boundary_stays_below_it() -> None:
    meter = TierMeter()
    usage = {"m": PoolUsage(50, (100,))}
    mixes = [meter.advance(START + n * HOUR, usage) for n in range(3)]
    assert mixes == [{}, {}, {"m": ((1, 1, 1),)}]


def test_one_hour_can_span_several_tiers() -> None:
    mix = TierMeter().advance(START, {"m": PoolUsage(1000, (100, 150))})["m"]
    assert mix == ((0, 100, 1000), (1, 50, 1000), (2, 850, 1000))


def test_the_count_starts_over_each_month() -> None:
    meter = TierMeter()
    usage = {"m": PoolUsage(100, (100,))}
    assert meter.advance(datetime(2024, 1, 31, 22, tzinfo=UTC), usage) == {}
    assert meter.advance(datetime(2024, 1, 31, 23, tzinfo=UTC), usage) == {"m": ((1, 1, 1),)}
    assert meter.advance(datetime(2024, 2, 1, tzinfo=UTC), usage) == {}


def test_dividing_an_item_keeps_its_quantity_exactly() -> None:
    item = LineItem(
        "m",
        "op",
        "GB",
        Decimal(1) / 3,
        Decimal(3),
        tiers=(VolumeTier(Decimal(1), Decimal(2)), VolumeTier(Decimal(2), Decimal(1))),
    )
    parts = apply_tier_mixes([item], {"m": ((0, 1, 7), (1, 2, 7), (2, 4, 7))})
    assert sum(part.quantity for part in parts) == item.quantity
    assert [part.rate for part in parts] == [3, 2, 1]


def test_an_artifact_without_tiers_bills_one_rate(tmp_path: Path) -> None:
    path = tmp_path / "pricing.json"
    rest = {"REST": {"requests_per_million": 3.5}}
    path.write_text(json.dumps({"services": {"apigateway": {"us-east-1": rest}}}))
    loader = PricingLoader(path)
    interval = _api_interval(START, START + 700 * HOUR, 10**10)
    assert apply_usage_tiers([interval], loader) == [interval]
    assert loader.fallbacks == []


# --- cutting intervals -----------------------------------------------------------------


def _api_interval(start: datetime, end: datetime, monthly_requests: int) -> BillingInterval:
    return BillingInterval(
        resource_id="api",
        resource_type="apigateway",
        account_id="1",
        region="us-east-1",
        start_time=start,
        end_time=end,
        key=("active", "available", "1", "us-east-1", "REST", monthly_requests),
        is_billable=True,
    )


def test_usage_below_the_first_boundary_changes_nothing() -> None:
    intervals = [_api_interval(START, START + 100 * HOUR, 1_000_000)]
    assert apply_usage_tiers(intervals, PricingLoader()) == intervals


def test_pieces_cover_the_interval_and_a_partial_first_hour_bills_nothing() -> None:
    # 100 million requests an hour from 01:00: the first boundary falls in the 04:00 hour.
    begin = START + timedelta(minutes=5)
    pieces = apply_usage_tiers(
        [_api_interval(begin, START + 10 * HOUR, 73_000_000_000)], PricingLoader()
    )
    assert pieces[0].start_time == begin
    assert pieces[-1].end_time == START + 10 * HOUR
    assert all(a.end_time == b.start_time for a, b in zip(pieces, pieces[1:], strict=False))
    assert [piece.start_time for piece in pieces[1:3]] == [START + 4 * HOUR, START + 5 * HOUR]
    rates_paid = [
        [float(item.rate * 1_000_000) for item in get_interval_line_items(piece, PricingLoader())]
        for piece in pieces[:3]
    ]
    assert rates_paid == [[3.5], [3.5, 2.8], [2.8]]


# --- whole runs ------------------------------------------------------------------------


@dataclass(frozen=True)
class Run:
    cur: list[dict[str, Any]]
    focus: list[dict[str, Any]]
    truth: list[dict[str, Any]]


def run_scenario(output_dir: Path, **overrides: Any) -> Run:
    """Run the teaching scenario, with top-level blocks replaced by ``overrides``."""
    config = copy.deepcopy(yaml.safe_load(SCENARIO_PATH.read_text()))
    for key, value in overrides.items():
        config[key] = value
    path = output_dir.with_suffix(".yaml")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(config))
    scenario = load_scenario(str(path))
    director = FluxDirector(scenario=scenario, output_dir=output_dir)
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
    )
    director.add_observer(truth_observer)
    director.run()
    truth_observer.write_anomaly_metadata(scenario.anomalies)
    truth = [
        json.loads(line)
        for path in sorted((output_dir / "ground_truth").glob("*.jsonl"))
        for line in path.read_text().splitlines()
    ]
    return Run(
        read_cur2_table(output_dir).to_pylist(), read_focus_table(output_dir).to_pylist(), truth
    )


SAVINGS_PLAN = {
    "type": "savings_plan",
    "name": "sp",
    "offering_type": "ComputeSavingsPlans",
    "hourly_commitment": "0.10",
    "payment_option": "No Upfront",
    "term": "1yr",
    "owner_account_id": "100000000001",
    "discount_rate": "0.30",
}

VARIANTS: dict[str, dict[str, Any]] = {
    "flat": {},
    "demand": {"demand": {"enabled": True}},
    "business-cadence": {"demand": {"cadence": {"profile": "business"}}},
    "commitments": {"commitments": [SAVINGS_PLAN]},
}


@pytest.fixture(scope="module", params=VARIANTS)
def run(request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory) -> Run:
    return run_scenario(tmp_path_factory.mktemp("tiers"), **VARIANTS[request.param])


def _month(row: dict[str, Any]) -> int:
    return int(row["line_item_usage_start_date"].month)


def test_each_month_costs_what_aws_publishes_for_the_combined_usage(run: Run) -> None:
    loader = PricingLoader()
    usage: defaultdict[tuple[str, int], float] = defaultdict(float)
    cost: defaultdict[tuple[str, int], float] = defaultdict(float)
    for row in run.cur:
        key = (row["line_item_usage_type"], _month(row))
        usage[key] += float(row["line_item_usage_amount"])
        cost[key] += float(row["line_item_unblended_cost"])
    for usage_type, sizes in TIER_SIZES.items():
        for month in (3, 4):
            total = usage[usage_type, month]
            assert total > sizes[0], "the scenario must leave the first tier in both months"
            assert cost[usage_type, month] == pytest.approx(
                published_cost(total, sizes, tier_rates(loader, usage_type)), rel=1e-9
            )


def test_bill_focus_and_ground_truth_agree_every_hour(run: Run) -> None:
    bill: defaultdict[datetime, float] = defaultdict(float)
    focus: defaultdict[datetime, float] = defaultdict(float)
    for row in run.cur:
        # Leave out what a plan does not amortize by the hour, as the checkpoint does.
        if row["line_item_line_item_type"] in ("Usage", "DiscountedUsage"):
            bill[row["line_item_usage_start_date"].replace(tzinfo=UTC)] += float(
                row["line_item_unblended_cost"]
            )
    for row in run.focus:
        if row["ChargeCategory"] == "Usage" and row["CommitmentDiscountId"] is None:
            focus[row["ChargePeriodStart"].replace(tzinfo=UTC)] += float(row["BilledCost"])
    assert focus == pytest.approx(bill, abs=1e-6)
    checkpoints = [r for r in run.truth if r["event_type"] == "hourly_checkpoint"]
    has_commitment = "total_amortized_cost" in checkpoints[0]
    for record in checkpoints:
        hour = datetime.fromisoformat(record["timestamp"])
        # The idle plan costs its whole hourly commitment, and nothing here can use it.
        expected = bill[hour] + (0.10 if has_commitment else 0.0)
        assert record["total_expected_cost"] == pytest.approx(expected, abs=1e-6)


def test_cost_deltas_add_up_to_the_checkpoints(run: Run) -> None:
    first = next(r for r in run.truth if r["event_type"] == "hourly_checkpoint")
    # The first checkpoint already holds the deltas of its own hour.
    running = first["total_expected_cost"] - first["cost_delta_from_previous_hour"]
    for record in run.truth:
        if record["event_type"] == "state_change":
            running += record["cost_delta"]
        elif record["event_type"] == "hourly_checkpoint":
            assert record["total_expected_cost"] == pytest.approx(running, abs=1e-6)


def test_tier_records_say_which_tier_and_change_no_state(run: Run) -> None:
    records = [r for r in run.truth if r.get("cause") == "usage_tier"]
    assert {r["resource_type"] for r in records} == {"apigateway", "cloudfront", "s3"}
    for record in records:
        assert record["previous_state"] == record["new_state"]
        shares: defaultdict[str, float] = defaultdict(float)
        for tier in record["usage_tiers"]:
            shares[tier["usage_type"]] += tier["share"]
        assert shares == pytest.approx(dict.fromkeys(shares, 1))
    april = [r for r in records if r["timestamp"] == "2026-04-01T00:00:00Z"]
    assert len(april) == 5
    assert {tier["tier"] for r in april for tier in r["usage_tiers"]} == {1}


def test_daily_export_bills_the_same_tiers(tmp_path: Path) -> None:
    def by_rate(rows: list[dict[str, Any]]) -> dict[tuple[str, str, str], float]:
        totals: defaultdict[tuple[str, str, str], float] = defaultdict(float)
        for row in rows:
            key = (
                row["line_item_usage_start_date"].date().isoformat(),
                row["line_item_usage_type"],
                str(row["line_item_unblended_rate"]),
            )
            totals[key] += float(row["line_item_unblended_cost"])
        return dict(totals)

    hourly = run_scenario(tmp_path / "hourly")
    daily = run_scenario(tmp_path / "daily", output={"cur": {"granularity": "daily"}})
    assert len(daily.cur) < len(hourly.cur) / 10
    assert by_rate(daily.cur) == pytest.approx(by_rate(hourly.cur))


def test_a_tier_changes_the_price_identifiers_but_not_the_sku(tmp_path: Path) -> None:
    run = run_scenario(tmp_path)
    rows = [r for r in run.cur if r["line_item_usage_type"] == "USE1-ApiGatewayRequest"]
    assert len({row["product_sku"] for row in rows}) == 1
    assert len({row["pricing_rate_code"] for row in rows}) == 3
    focus = [r for r in run.focus if r["ServiceName"] == "Amazon API Gateway"]
    assert len({row["SkuId"] for row in focus}) == 1
    assert len({row["SkuPriceId"] for row in focus}) == 3


# --- anomalies -------------------------------------------------------------------------


def _anomaly(day: int, hour: int, event: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": "spike",
        "description": "More requests than usual",
        "severity": "high",
        "day": day,
        "hour": hour,
        "events": [event],
    }


def _observed(output_dir: Path) -> dict[str, Any]:
    (anomaly,) = json.loads((output_dir / "ground_truth" / "anomalies.json").read_text())
    return dict(anomaly["observed"])


def test_an_anomaly_is_observed_at_the_tier_its_first_hour_is_billed_at(tmp_path: Path) -> None:
    spike = {"action": "create_api_gateways", "api_type": "REST", "monthly_requests": 365 * 10**9}
    run = run_scenario(
        tmp_path,
        baseline={"resources": []},
        scripted_events=[],
        anomalies=[_anomaly(day=1, hour=5, event=spike)],
    )
    first_hour = min(row["line_item_usage_start_date"] for row in run.cur)
    billed = sum(
        float(row["line_item_unblended_cost"])
        for row in run.cur
        if row["line_item_usage_start_date"] == first_hour
    )
    # 500 million requests: 333 million at $3.50 and 167 million at $2.80 per million.
    assert billed == pytest.approx(333 * 3.5 + 167 * 2.8)
    assert _observed(tmp_path)["cost_delta_per_hour"] == pytest.approx(billed)


def test_an_anomaly_ends_although_its_usage_changed_the_tier(tmp_path: Path) -> None:
    api = {"action": "create_api_gateways", "api_type": "REST", "monthly_requests": 730_000_000}
    update = {"action": "update_api_gateways", "selector": "tag:Name=victim"}
    run = run_scenario(
        tmp_path,
        baseline={"resources": []},
        scripted_events=[
            {**api, "hour": 0, "tags": {"Name": "victim"}},
            {**update, "hour": 34, "monthly_requests": 730_000_000},
        ],
        anomalies=[_anomaly(day=1, hour=0, event={**update, "monthly_requests": 73 * 10**9})],
    )
    # Ten hours at 100 million requests end the anomaly in a later tier than it began in.
    assert {r["usage_tiers"][-1]["tier"] for r in run.truth if "usage_tiers" in r} >= {2, 3}
    assert _observed(tmp_path)["ended_at"] == "2026-03-28T10:00:00Z"
