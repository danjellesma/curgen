"""S3 outbound internet data transfer: pricing, billing, baseline and validation."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from curgen.billing_interval import extract_billing_key, is_billable
from curgen.models import S3BucketResource
from curgen.pricing import PricingLoader, sum_line_items
from curgen.scenario import BaselineResource, ScenarioConfig
from tests.priced_run_helpers import billed, monthly, synthetic_pricing
from tests.service_helpers import ACCOUNT, REGION, SECONDS_PER_HOUR, make_director, run_events


def test_data_transfer_line_is_billed_hourly(tmp_path: Path) -> None:
    prices = synthetic_pricing(
        tmp_path,
        "s3",
        {
            "storage": {"STANDARD": {"per_gb_month": 0.02}},
            "data_transfer": {"out_per_gb": 0.09},
        },
    )
    items = prices.price_s3("STANDARD", 0, data_transfer_gb=730)
    assert billed(items) == [
        ("TimedStorage-ByteHrs", "GB-Mo", Decimal(0), Decimal("0.02")),
        ("DataTransfer-Out-Bytes", "GB", monthly(730), Decimal("0.09")),
    ]


def test_scripted_bucket_transfer_bills_and_reconciles(tmp_path: Path) -> None:
    run = run_events(
        tmp_path,
        [
            {
                "hour": 0,
                "action": "create_s3_buckets",
                "bucket_name": "egress",
                "storage_gb": 1000,
                "data_transfer_gb": 730,
                "tags": {"app": "cdn"},
            }
        ],
        hours=4,
    )
    expected = sum_line_items(
        run.director.pricing_loader.price_s3(
            storage_class="STANDARD",
            storage_gb=1000,
            data_transfer_gb=730,
            region=REGION,
        )
    )
    assert run.cost_by_hour() == pytest.approx({1: expected, 2: expected, 3: expected})
    assert run.focus_cost_by_hour() == pytest.approx(run.cost_by_hour())
    checkpoints = run.checkpoints()
    for hour in (1, 2, 3):
        assert checkpoints[hour] == pytest.approx(expected)

    (bucket,) = [
        r for r in run.director.world.resources.values() if isinstance(r, S3BucketResource)
    ]
    assert bucket.data_transfer_gb == 730.0
    key = extract_billing_key(bucket)
    assert len(key) == 6
    assert key[-1] == 730.0
    with pytest.raises(ValueError, match="cannot determine S3 billability"):
        is_billable(key=key)

    transfer_rows = [
        row for row in run.cur_rows if row["line_item_usage_type"] == "DataTransfer-Out-Bytes"
    ]
    assert transfer_rows
    for row in transfer_rows:
        assert float(row["line_item_usage_amount"]) == pytest.approx(730 / 730)
        assert float(row["line_item_unblended_rate"]) == pytest.approx(0.09)
        assert float(row["line_item_unblended_cost"]) == pytest.approx(0.09)


def test_baseline_bucket_transfer_bills_from_hour_zero(tmp_path: Path) -> None:
    run = run_events(
        tmp_path,
        [],
        hours=2,
        baseline=[
            {
                "service": "s3",
                "count": 1,
                "storage_gb": 1000,
                "data_transfer_gb": 730,
                "tags": {"Svc": "s3"},
            }
        ],
    )
    (bucket,) = [r for r in run.director.world.get_all_resources() if r.tags.get("Svc") == "s3"]
    assert isinstance(bucket, S3BucketResource)
    assert bucket.data_transfer_gb == 730.0
    expected = sum_line_items(
        run.director.pricing_loader.price_s3(
            storage_class="STANDARD",
            storage_gb=1000,
            data_transfer_gb=730,
            region=REGION,
        )
    )
    assert run.cost_by_hour() == pytest.approx({0: expected, 1: expected})
    assert run.checkpoints()[0] == pytest.approx(expected)
    assert any(row["line_item_usage_type"] == "DataTransfer-Out-Bytes" for row in run.cur_rows)


def test_default_bucket_has_no_transfer_row_or_key_slot(tmp_path: Path) -> None:
    run = run_events(
        tmp_path,
        [{"hour": 0, "action": "create_s3_buckets", "bucket_name": "plain", "storage_gb": 1000}],
        hours=2,
    )
    (bucket,) = [
        r for r in run.director.world.resources.values() if isinstance(r, S3BucketResource)
    ]
    assert bucket.data_transfer_gb == 0.0
    assert len(extract_billing_key(bucket)) == 5
    assert {row["line_item_usage_type"] for row in run.cur_rows} == {"TimedStorage-ByteHrs"}


def test_explicit_zero_transfer_keeps_the_five_slot_key(tmp_path: Path) -> None:
    director = make_director(tmp_path)
    bucket_id = director.create_s3_bucket("zero", account_id=ACCOUNT, region=REGION)
    director.env.run(until=SECONDS_PER_HOUR)
    bucket = director.world.get_resource(bucket_id)
    assert isinstance(bucket, S3BucketResource)
    assert bucket.data_transfer_gb == 0.0
    assert len(extract_billing_key(bucket)) == 5


def test_invalid_data_transfer_is_rejected_at_load() -> None:
    with pytest.raises(ValidationError):
        ScenarioConfig.model_validate(
            {
                "seed": 42,
                "company": "Test",
                "simulation": {
                    "start_date": "2024-01-01T00:00:00Z",
                    "duration_hours": 2,
                    "accounts": [{"id": ACCOUNT, "name": "a", "regions": [REGION]}],
                },
                "scripted_events": [
                    {"hour": 0, "action": "create_s3_buckets", "data_transfer_gb": -1}
                ],
            }
        )
    with pytest.raises(ValidationError):
        BaselineResource(service="s3", data_transfer_gb=-0.1)


def test_price_s3_default_transfer_is_unchanged() -> None:
    loader = PricingLoader()
    assert [item.usage_type for item in loader.price_s3("STANDARD", 1000)] == [
        "TimedStorage-ByteHrs"
    ]
