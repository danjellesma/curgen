"""S3 pricing by storage class, plus requests and data transfer."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from curgen.models import S3BucketResource, S3StorageClass
from curgen.pricing import PricingLoader
from tests.priced_run_helpers import billed, monthly, synthetic_pricing
from tests.service_helpers import ACCOUNT, REGION, make_director

_USAGE_TYPES = {
    "STANDARD": "TimedStorage-ByteHrs",
    "STANDARD_IA": "TimedStorage-SIA-ByteHrs",
    "ONEZONE_IA": "TimedStorage-ZIA-ByteHrs",
    "GLACIER": "TimedStorage-GlacierByteHrs",
    "GLACIER_IR": "TimedStorage-GIR-ByteHrs",
    "DEEP_ARCHIVE": "TimedStorage-GDA-ByteHrs",
    "INTELLIGENT_TIERING": "TimedStorage-INT-FA-ByteHrs",
}


def test_each_storage_class_bills_its_own_rate_and_usage_type(tmp_path: Path) -> None:
    """No class may borrow Standard's price or name: that is a 20x error for archives."""
    assert set(_USAGE_TYPES) == {storage_class.value for storage_class in S3StorageClass}
    rates = {name: 0.001 * n for n, name in enumerate(_USAGE_TYPES, start=1)}
    prices = synthetic_pricing(
        tmp_path, "s3", {"storage": {name: {"per_gb_month": rate} for name, rate in rates.items()}}
    )
    for name, usage_type in _USAGE_TYPES.items():
        assert billed(prices.price_s3(name, 500)) == [
            (usage_type, "GB-Mo", monthly(500), Decimal(str(rates[name])))
        ]
    assert prices.fallbacks == []


def test_requests_and_transfer_add_their_own_lines(tmp_path: Path) -> None:
    """Request rates are quoted per thousand; an unused dimension adds no line."""
    prices = synthetic_pricing(
        tmp_path,
        "s3",
        {
            "storage": {"STANDARD": {"per_gb_month": 0.02}},
            "requests": {"put_per_1000": 0.005, "get_per_1000": 0.0004},
            "data_transfer": {"out_per_gb": 0.09},
        },
    )
    items = prices.price_s3(
        "STANDARD", 0, put_requests=2000, get_requests=5000, data_transfer_gb=10
    )
    assert billed(items) == [
        ("TimedStorage-ByteHrs", "GB-Mo", Decimal(0), Decimal("0.02")),
        ("Requests-Tier1", "Requests", Decimal(2000), Decimal("0.000005")),
        ("Requests-Tier2", "Requests", Decimal(5000), Decimal("0.0000004")),
        ("DataTransfer-Out-Bytes", "GB", Decimal(10), Decimal("0.09")),
    ]


def test_deep_archive_uses_the_documented_fallback() -> None:
    """The AWS offer has no Deep Archive storage row, so the default rate is used and recorded."""
    prices = PricingLoader()
    (storage,) = prices.price_s3("DEEP_ARCHIVE", 1000)
    assert storage.rate == Decimal("0.00099")
    assert ("s3", "us-east-1", "storage.DEEP_ARCHIVE.per_gb_month") in prices.fallbacks


def test_storage_class_change_reprices_the_bucket(tmp_path: Path) -> None:
    """Moving a bucket to a colder class changes what it costs, not how much it holds."""
    director = make_director(tmp_path)
    bucket_id = director.create_s3_bucket("assets", account_id=ACCOUNT, region=REGION)
    director.env.run(until=60)
    assert director.update_s3_bucket_storage(bucket_id, storage_bytes=100 * 1024**3)
    director.env.run(until=3600)
    assert director.update_s3_bucket_storage(bucket_id, storage_class="GLACIER")
    director.run()

    bucket = director.world.get_resource(bucket_id)
    assert isinstance(bucket, S3BucketResource)
    assert bucket.storage_bytes == 100 * 1024**3
    used = [
        interval.key
        for interval in director.interval_ledger.get_intervals(bucket_id)
        if interval.is_billable
    ]
    assert ["GLACIER" in str(key) for key in used] == [False, False, True]


@pytest.mark.parametrize("name", list(_USAGE_TYPES))
def test_scripted_buckets_accept_every_storage_class(tmp_path: Path, name: str) -> None:
    """Every class a scenario may name creates a bucket of that class."""
    event = {"hour": 0, "action": "create_s3_buckets", "count": 1, "storage_class": name}
    director = make_director(tmp_path, [event], hours=1)
    director.run()
    (bucket,) = director.world.get_all_resources()
    assert isinstance(bucket, S3BucketResource)
    assert bucket.storage_class.value == name
