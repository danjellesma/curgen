"""The ``product_from_*`` / ``product_to_*`` columns of internet data transfer rows."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from curgen.cli import run_simulation
from curgen.cur2_files import read_cur2_table

VIRGINIA = "200000000000"
IRELAND = "200000000001"
ENDPOINTS = [
    f"product_{side}_{name}"
    for side in ("from", "to")
    for name in ("location", "location_type", "region_code")
]
INTERNET = ("External", "Other", None)


def _scenario() -> dict[str, Any]:
    """S3 and CloudFront egress from two regions, beside a declared inter-AZ flow."""
    launch = {"action": "launch_instances", "hour": 0, "count": 1, "instance_type": "m5.large"}
    events: list[dict[str, Any]] = [
        {**launch, "availability_zone": "us-east-1a", "tags": {"app": "a"}},
        {**launch, "availability_zone": "us-east-1b", "tags": {"app": "b"}},
    ]
    for account, name in ((VIRGINIA, "us"), (IRELAND, "eu")):
        events += [
            {
                "hour": 0,
                "action": "create_s3_buckets",
                "account_id": account,
                "bucket_name": f"{name}-downloads",
                "storage_gb": 100,
                "data_transfer_gb": 1000,
            },
            {
                "hour": 0,
                "action": "create_cloudfront_distributions",
                "account_id": account,
                "count": 1,
                "price_class": "PriceClass_100",
                "data_transfer_gb": 1000,
                "monthly_requests": 1000000,
            },
        ]
    return {
        "seed": 3,
        "company": "test-company",
        "simulation": {
            "start_date": "2024-01-15T00:00:00",
            "duration_hours": 30,
            "accounts": [
                {"id": VIRGINIA, "name": "us", "regions": ["us-east-1"]},
                {"id": IRELAND, "name": "eu", "regions": ["eu-west-1"]},
            ],
        },
        "traffic": {
            "inter_az": [
                {
                    "name": "ab",
                    "from_selector": "tag:app=a",
                    "to_selector": "tag:app=b",
                    "gb_per_hour": 5,
                }
            ]
        },
        "scripted_events": events,
    }


def _rows(tmp_path: Path, scenario: dict[str, Any], **flags: Any) -> list[dict[str, Any]]:
    path = tmp_path / "scenario.yaml"
    path.write_text(yaml.safe_dump(scenario))
    output = tmp_path / "out"
    code = run_simulation(
        str(path), str(output), progress=False, quiet=True, ground_truth=False, **flags
    )
    assert code == 0
    (run_dir,) = output.iterdir()
    rows: list[dict[str, Any]] = read_cur2_table(run_dir).to_pylist()
    return rows


@pytest.mark.parametrize("granularity", ["hourly", "daily"])
@pytest.mark.parametrize("billing", ["plain", "savings_plan", "discount"])
def test_internet_transfer_names_both_ends(tmp_path: Path, granularity: str, billing: str) -> None:
    """The endpoints survive the commitment allocator, a discount row and a daily rollup."""
    scenario = _scenario()
    if billing == "savings_plan":
        scenario["commitments"] = [
            {
                "type": "savings_plan",
                "name": "sp",
                "offering_type": "ComputeSavingsPlans",
                "hourly_commitment": "0.05",
                "owner_account_id": VIRGINIA,
                "discount_rate": "0.28",
            }
        ]
    if billing == "discount":
        scenario["discount"] = {"type": "edp", "percent": 5}
    rows = _rows(tmp_path, scenario, cur_granularity=granularity)

    expected = {
        ("AmazonS3", VIRGINIA): ("US East (N. Virginia)", "AWS Region", "us-east-1", *INTERNET),
        ("AmazonS3", IRELAND): ("EU (Ireland)", "AWS Region", "eu-west-1", *INTERNET),
        ("AmazonCloudFront", VIRGINIA): ("United States", "AWS Edge Location", None, *INTERNET),
        ("AmazonCloudFront", IRELAND): ("Europe", "AWS Edge Location", None, *INTERNET),
    }
    found: dict[tuple[str, str], set[tuple[str | None, ...]]] = {}
    types = set()
    for row in rows:
        endpoints = tuple(row[name] for name in ENDPOINTS)
        if row["line_item_usage_type"].endswith("DataTransfer-Out-Bytes"):
            key = (row["line_item_product_code"], row["line_item_usage_account_id"])
            found.setdefault(key, set()).add(endpoints)
            types.add(row["line_item_line_item_type"])
        elif row["line_item_usage_type"].endswith("DataTransfer-Regional-Bytes"):
            assert endpoints[0::3] == ("us-east-1a", "us-east-1b")
        else:
            assert endpoints == (None,) * 6, row["line_item_usage_type"]
    assert found == {key: {value} for key, value in expected.items()}
    assert types == ({"Usage", "EdpDiscount"} if billing == "discount" else {"Usage"})
