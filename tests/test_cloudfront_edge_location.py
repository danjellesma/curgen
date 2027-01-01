"""CloudFront rows are described by edge geography, not by the account's AWS Region.

The expected names are those of AWS's public AmazonCloudFront price list, and the FOCUS
region IDs those of the FinOps Foundation's sample of an AWS FOCUS export.
"""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from typing import Any

import pytest

from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.focus_files import read_focus_table
from curgen.observers.cur2 import CUR2Observer
from curgen.observers.focus import FocusObserver
from curgen.observers.ground_truth import GroundTruthObserver
from curgen.pricing import PricingLoader
from curgen.scenario import ScenarioConfig, load_scenario
from tests.service_helpers import ServiceRun

VOLUME_TIERS = Path(__file__).parent.parent / "scenarios" / "teaching" / "volume_tiers.yaml"
REQUESTS = "Requests-Tier2-HTTPS"
TRANSFER = "DataTransfer-Out-Bytes"

#: Account region -> usage-type prefix, price-list geography and FOCUS ``RegionId``. Every
#: geography appears, and us-west-2 shares one with us-east-1.
GEOGRAPHIES: dict[str, tuple[str, str, str]] = {
    "us-east-1": ("US", "United States", "us-east-1"),
    "us-west-2": ("US", "United States", "us-east-1"),
    "ca-west-1": ("CA", "Canada", "ca-central-1"),
    "eu-central-1": ("EU", "Europe", "eu-west-1"),
    "me-central-1": ("ME", "Middle East", "me-south-1"),
    "af-south-1": ("ZA", "South Africa", "af-south-1"),
    "sa-east-1": ("SA", "South America", "sa-east-1"),
    "ap-northeast-3": ("JP", "Japan", "ap-northeast-1"),
    "ap-south-2": ("IN", "India", "ap-south-1"),
    "ap-southeast-4": ("AU", "Australia", "ap-southeast-2"),
    "ap-northeast-2": ("AP", "Asia Pacific", "ap-southeast-1"),
}
ACCOUNTS = {f"{200000000000 + i}": region for i, region in enumerate(GEOGRAPHIES)}


def _run(scenario: ScenarioConfig, output: Path, granularity: str = "hourly") -> ServiceRun:
    """Run a scenario with every output."""
    scenario.output.cur.granularity = granularity  # type: ignore[assignment]
    scenario.output.focus_granularity = granularity  # type: ignore[assignment]
    director = FluxDirector(scenario=scenario, output_dir=output)
    shared: dict[str, Any] = {
        "output_dir": output,
        "world_state": director.world,
        "pricing_loader": director.pricing_loader,
        "interval_ledger": director.interval_ledger,
        "scenario": scenario,
        "commitment_ledger": director.commitment_ledger,
    }
    director.add_observer(CUR2Observer(**shared))
    director.add_observer(FocusObserver(**shared))
    director.add_observer(
        GroundTruthObserver(
            output_dir=output,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
        )
    )
    director.run()
    records = [
        json.loads(line)
        for path in sorted((output / "ground_truth").rglob("*.jsonl"))
        for line in path.read_text().splitlines()
    ]
    return ServiceRun(
        director,
        read_cur2_table(output).to_pylist(),
        read_focus_table(output).to_pylist(),
        records,
    )


def _scenario(billing: str) -> ScenarioConfig:
    """One distribution in an account per region, beside an S3 bucket sending data out."""
    events: list[dict[str, Any]] = [
        {
            "hour": 0,
            "action": "create_cloudfront_distributions",
            "account_id": account,
            "count": 1,
            "data_transfer_gb": 1000,
            "monthly_requests": 1000000,
        }
        for account in ACCOUNTS
    ]
    (first, *_) = ACCOUNTS
    events.append(
        {
            "hour": 0,
            "action": "create_s3_buckets",
            "account_id": first,
            "bucket_name": "downloads",
            "storage_gb": 100,
            "data_transfer_gb": 1000,
        }
    )
    config: dict[str, Any] = {
        "seed": 3,
        "company": "test-company",
        "simulation": {
            "start_date": "2024-01-15T00:00:00Z",
            "duration_hours": 26,
            "accounts": [
                {"id": account, "name": region, "regions": [region]}
                for account, region in ACCOUNTS.items()
            ],
        },
        "demand": {"enabled": False},
        "scripted_events": events,
        "cost_categories": [
            {
                "name": "Place",
                "default_value": "Elsewhere",
                "rules": [
                    {
                        "value": "Virginia",
                        "conditions": [{"dimension": "region", "values": ["us-east-1"]}],
                    }
                ],
            }
        ],
    }
    if billing == "savings_plan":
        config["commitments"] = [
            {
                "type": "savings_plan",
                "name": "sp",
                "offering_type": "ComputeSavingsPlans",
                "hourly_commitment": "0.05",
                "owner_account_id": first,
                "discount_rate": "0.28",
            }
        ]
    if billing == "discount":
        config["discount"] = {"type": "edp", "percent": 5}
    return ScenarioConfig.model_validate(config)


def _cloudfront(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [row for row in rows if row["line_item_product_code"] == "AmazonCloudFront"]


def _assert_cur_row(row: dict[str, Any], prefix: str, geography: str) -> None:
    """A CUR 2.0 row names its edge geography the way the price list does."""
    product = dict(row["product"])
    assert row["product_region_code"] is None
    assert "region" not in product
    assert product["product_name"] == "Amazon CloudFront"
    location = (row["product_location"], row["product_location_type"])
    source = (
        row["product_from_location"],
        row["product_from_location_type"],
        row["product_from_region_code"],
    )
    destination = (
        row["product_to_location"],
        row["product_to_location_type"],
        row["product_to_region_code"],
    )
    if row["line_item_usage_type"] == f"{prefix}-{TRANSFER}":
        assert product["transfer_type"] == "CloudFront Outbound"
        assert location == (None, None)
        assert source == (geography, "AWS Edge Location", None)
        assert destination == ("External", "Other", None)
    else:
        assert row["line_item_usage_type"] == f"{prefix}-{REQUESTS}"
        assert "transfer_type" not in product
        assert location == (geography, "AWS Edge Location")
        assert source == destination == (None, None, None)


@pytest.mark.parametrize("granularity", ["hourly", "daily"])
@pytest.mark.parametrize("billing", ["plain", "savings_plan", "discount"])
def test_every_geography_in_every_output(tmp_path: Path, granularity: str, billing: str) -> None:
    """The geography survives the commitment allocator, a discount row and a daily rollup."""
    run = _run(_scenario(billing), tmp_path, granularity)

    seen: defaultdict[str, set[str]] = defaultdict(set)
    for row in _cloudfront(run.cur_rows):
        prefix, geography, _ = GEOGRAPHIES[ACCOUNTS[row["line_item_usage_account_id"]]]
        _assert_cur_row(row, prefix, geography)
        assert dict(row["cost_category"]) == {"place": "Elsewhere"}
        seen[row["line_item_usage_account_id"]].add(
            f"{row['line_item_line_item_type']} {row['line_item_usage_type'].partition('-')[2]}"
        )
    types = {"Usage", "EdpDiscount"} if billing == "discount" else {"Usage"}
    assert seen == {
        account: {f"{kind} {base}" for kind in types for base in (REQUESTS, TRANSFER)}
        for account in ACCOUNTS
    }

    focus_rows = [r for r in run.focus_rows if r["ServiceName"] == "Amazon CloudFront"]
    assert {r["SubAccountId"] for r in focus_rows} == set(ACCOUNTS)
    for row in focus_rows:
        _, geography, region_id = GEOGRAPHIES[ACCOUNTS[row["SubAccountId"]]]
        assert (row["RegionId"], row["RegionName"]) == (region_id, geography)
        assert row["AvailabilityZone"] is None
        assert f" in {geography}" in row["ChargeDescription"]
        assert json.loads(row["SkuPriceDetails"])["x_Region"] == region_id


def test_regions_sharing_a_geography_share_their_focus_prices(tmp_path: Path) -> None:
    """One price-list entry has one ``SkuPriceId``, whichever account region uses it."""
    run = _run(_scenario("plain"), tmp_path)
    prices: defaultdict[str, set[str]] = defaultdict(set)
    for row in run.focus_rows:
        if row["ServiceName"] == "Amazon CloudFront":
            prices[ACCOUNTS[row["SubAccountId"]]].add(row["SkuPriceId"])
    assert len(prices["us-east-1"]) == 2
    assert prices["us-east-1"] == prices["us-west-2"]
    assert not prices["us-east-1"] & prices["eu-central-1"]


def test_other_rows_keep_their_region(tmp_path: Path) -> None:
    """Only CloudFront changes: S3's transfer meter of the same name keeps its region."""
    run = _run(_scenario("plain"), tmp_path)
    rows = [r for r in run.cur_rows if r["line_item_product_code"] == "AmazonS3"]
    assert {r["product_region_code"] for r in rows} == {"us-east-1"}
    assert {dict(r["product"])["region"] for r in rows} == {"us-east-1"}
    assert {dict(r["cost_category"])["place"] for r in rows} == {"Virginia"}
    (transfer, *_) = (r for r in rows if r["line_item_usage_type"] == TRANSFER)
    assert dict(transfer["product"])["transfer_type"] == "AWS Outbound"
    focus = [r for r in run.focus_rows if r["ServiceName"] != "Amazon CloudFront"]
    assert {(r["RegionId"], r["RegionName"]) for r in focus} == {
        ("us-east-1", "US East (N. Virginia)")
    }


def test_volume_tiers_scenario(tmp_path: Path) -> None:
    """The issue's scenario: both tiers of a row are labelled, and every output still adds up."""
    run = _run(load_scenario(str(VOLUME_TIERS)), tmp_path)
    rows = _cloudfront(run.cur_rows)
    for row in rows:
        _assert_cur_row(row, "US", "United States")
    transfer = [r for r in rows if r["line_item_usage_type"] == f"US-{TRANSFER}"]
    assert len({r["line_item_unblended_rate"] for r in transfer}) > 1

    focus_rows = [r for r in run.focus_rows if r["ServiceName"] == "Amazon CloudFront"]
    assert {(r["RegionId"], r["RegionName"]) for r in focus_rows} == {
        ("us-east-1", "United States")
    }
    assert sum(float(r["EffectiveCost"]) for r in focus_rows) == pytest.approx(
        sum(float(r["line_item_unblended_cost"]) for r in rows)
    )
    # Rates are the price list's, so the labels changed and the charges did not.
    loader = PricingLoader()
    (requests, first_tier) = loader.price_cloudfront(1, 1.0)
    rates = {*(r["line_item_unblended_rate"] for r in rows)}
    assert {str(float(requests.rate)), str(float(first_tier.rate))} <= {
        str(float(rate)) for rate in rates
    }

    # Ground truth still names the distributions the bill charges, at the billed total.
    distributions = {r["line_item_resource_id"] for r in rows}
    changes = [r for r in run.ground_truth if r.get("resource_type") == "cloudfront"]
    assert {r["resource_id"] for r in changes} == distributions
    assert not any("region" in r for r in changes)
    hours = [r for r in run.ground_truth if r["event_type"] == "hourly_checkpoint"]
    assert sum(float(r["total_expected_cost"]) for r in hours) == pytest.approx(
        sum(float(r["line_item_unblended_cost"]) for r in run.cur_rows), rel=1e-6
    )
