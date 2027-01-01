"""Properties of ``PricingLoader`` that hold for every type, size and region it prices.

Expected values are computed from ``pricing/aws_pricing.json``, parsed here separately from the
loader. The second half covers the loader's memoization: a cached answer must be the answer a
fresh loader gives, and no caller may change it.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from curgen.pricing import LineItem, PricingLoader
from tests._hypothesis_profiles import load_ci_profile

load_ci_profile()

# Marks the pricing snapshot tests, so they can be selected or skipped with -m.
pytestmark = pytest.mark.pricing_snapshot

_PRICING_FILE = Path(__file__).parent.parent / "pricing" / "aws_pricing.json"
_SERVICES: dict[str, Any] = json.loads(_PRICING_FILE.read_text())["services"]
_EC2_TYPES = _SERVICES["ec2"]["us-east-1"]

_EC2_REGION_TYPE_PAIRS: list[tuple[str, str]] = [
    (region, itype) for region, region_data in _SERVICES["ec2"].items() for itype in region_data
]


class _FreshLoader(PricingLoader):
    """A new ``PricingLoader`` (empty memo caches) without re-parsing the 5.7 MB file."""

    _parsed: dict[str, Any] | None = None

    def _load_pricing_data(self, pricing_file: Path) -> dict[str, Any]:
        if _FreshLoader._parsed is None:
            _FreshLoader._parsed = super()._load_pricing_data(pricing_file)
        return _FreshLoader._parsed


# --------------------------------------------------------------------------- against the source


@given(pair=st.sampled_from(_EC2_REGION_TYPE_PAIRS))
def test_ec2_hourly_price_matches_json_source(pair: tuple[str, str]) -> None:
    region, instance_type = pair
    expected = _SERVICES["ec2"][region][instance_type]["hourly_price"]
    assert _FreshLoader().get_hourly_price("ec2", region, instance_type) == expected


@given(
    region=st.sampled_from(sorted(_SERVICES["ebs"])),
    volume_type=st.sampled_from(sorted(_SERVICES["ebs"]["us-east-1"].keys() - {"snapshot"})),
    size_gb=st.integers(min_value=1, max_value=16_384),
    iops=st.none() | st.integers(min_value=0, max_value=64_000),
    throughput=st.none() | st.integers(min_value=0, max_value=1_000),
)
def test_ebs_bills_storage_plus_performance_above_the_baseline(
    region: str, volume_type: str, size_gb: int, iops: int | None, throughput: int | None
) -> None:
    """gp3 pays only above 3000 IOPS and 125 MiB/s, io1/io2 for every IOPS, others for neither."""
    rates = _SERVICES["ebs"][region][volume_type]
    monthly = size_gb * rates["gb_month_price"]
    if volume_type == "gp3":
        monthly += max(0, (iops or 0) - 3000) * rates["iops_price_per_month"]
        monthly += max(0, (throughput or 0) - 125) * rates["throughput_price_per_mbps_month"]
    elif volume_type in ("io1", "io2"):
        monthly += (iops or 0) * rates["iops_price_per_month"]
    loader = _FreshLoader()
    price = loader.get_ebs_hourly_price(volume_type, size_gb, iops, throughput, region)
    assert price == pytest.approx(monthly / 730)
    assert loader.fallbacks == []


@given(
    instance_types=st.lists(st.sampled_from(sorted(_EC2_TYPES)), min_size=1, max_size=4),
    extra=st.integers(min_value=0, max_value=50),
)
def test_eks_nodegroup_bills_each_node_once_at_the_ec2_rate(
    instance_types: list[str], extra: int
) -> None:
    """Splitting nodes over the types neither drops nor adds one."""
    desired_size = len(instance_types) + extra
    items = _FreshLoader().price_eks_nodegroup(instance_types, desired_size, "us-east-1")
    assert sum(item.quantity for item in items) == desired_size
    for item, instance_type in zip(items, instance_types, strict=True):
        assert float(item.rate) == _EC2_TYPES[instance_type]["hourly_price"]


@given(
    service=st.text(max_size=20), region=st.text(max_size=20), instance_type=st.text(max_size=20)
)
def test_arbitrary_names_get_a_usable_price(service: str, region: str, instance_type: str) -> None:
    """An unknown name falls back instead of raising or billing NaN."""
    price = _FreshLoader().get_hourly_price(service, region, instance_type)
    assert math.isfinite(price)
    assert price > 0


# --------------------------------------------------------------------------- wrappers and caching


def _named(method: str, *args: Any, **kwargs: Any) -> tuple[str, tuple[Any, ...], dict[str, Any]]:
    return method, args, kwargs


#: One call for every ``price_X`` / ``get_X_hourly_price`` pair. Arguments of the same type get
#: different values, so passing them on in the wrong order changes the price.
CALLS = [
    _named("lambda", 1024, "us-east-1", 5000, 250),
    _named("dynamodb", "PROVISIONED", 5, 9, 3.0, "us-east-1"),
    _named("ebs", "gp3", 100, 4000, 200, "us-east-1"),
    _named("elb", "application", "us-east-1", lcu_hours=3.0),
    _named("eks_cluster", "us-east-1"),
    _named("eks_nodegroup", ["m5.large", "m5.xlarge"], 5, "us-east-1"),
    _named("ecs_fargate", "1024", "3072", "us-east-1"),
    _named("ecs_service", "256", "1024", 3, "FARGATE", "us-east-1"),
    _named("opensearch", "m5.large.search", 2, 100, "us-east-1"),
    _named("elasticache", "cache.t3.micro", "redis", 2, "us-east-1"),
    _named("redshift", "dc2.large", 3, "us-east-1"),
    _named("rds", "postgres", "db.m5.large", 100, "gp3", multi_az=True, region="us-east-1"),
    _named("sqs", True, 1_000_000, "us-east-1"),
    _named("s3", "STANDARD", 500.0, "us-east-1", put_requests=1_000_000, get_requests=20_000),
    _named("sns", 500_000, "us-east-1", fifo_topic=True),
    _named("natgateway", 10.0, "us-east-1"),
    _named("public_ipv4", "idle", "us-east-1"),
    _named("vpc_endpoint", 3, 10.0, "us-east-1"),
    _named("transit_gateway_attachment", 10.0, "us-east-1"),
    _named("cloudwatchlogs", 50.0, 10.0, "us-east-1"),
    _named("cloudfront", 100_000, 50.0, "us-east-1"),
    _named("kms", "SYMMETRIC_DEFAULT", 50_000, "us-east-1"),
    _named("apigateway", "REST", 100_000, "us-east-1"),
    _named("secretsmanager", 10_000, "us-east-1"),
    _named("sagemaker", "ml.g5.xlarge", "notebook", 2, "us-east-1"),
    _named("athena_workgroup", 12.5, "us-east-1"),
    _named("athena_capacity_reservation", 24, "us-east-1"),
    _named("glue_job", "STANDARD", 600, "us-east-1"),
    _named("glue_job", "FLEX", 450, "us-east-1"),
    _named("glue_crawler", 30, "us-east-1"),
    _named("glue_catalog", 2_000_000, 10_000_000, "us-east-1"),
]


@pytest.mark.parametrize(("name", "args", "kwargs"), CALLS, ids=[call[0] for call in CALLS])
def test_price_is_the_sum_of_its_line_items_cached_or_not(
    name: str, args: tuple[Any, ...], kwargs: dict[str, Any]
) -> None:
    """Ground truth uses the total and the bill the items, so the two must not drift."""
    loader = _FreshLoader()
    price_items: Callable[..., list[LineItem]] = getattr(loader, f"price_{name}")
    items = price_items(*args, **kwargs)
    snapshot = list(items)
    assert snapshot
    items.clear()  # a caller's own list, not the cache

    assert price_items(*args, **kwargs) == snapshot
    assert getattr(_FreshLoader(), f"price_{name}")(*args, **kwargs) == snapshot
    total = float(sum((item.quantity * item.rate for item in snapshot), Decimal(0)))
    assert total > 0
    assert getattr(loader, f"get_{name}_hourly_price")(*args, **kwargs) == total


def test_cached_lambda_price_matches_hourly_price_exactly() -> None:
    """The demand-path Lambda cache must produce the bit-identical list-price total."""
    loader = PricingLoader()
    for memory_mb in (128, 256, 512, 1024, 3008):
        for avg_duration_ms in (50, 100, 150, 400):
            for invocations in (0, 1, 28, 12345, 999999):
                expected = loader.get_lambda_hourly_price(
                    memory_mb, "us-east-1", invocations, avg_duration_ms
                )
                cached = loader.get_lambda_hourly_price_cached(
                    memory_mb, "us-east-1", invocations, avg_duration_ms
                )
                assert cached == expected
                assert (
                    loader.get_lambda_hourly_price_cached(
                        memory_mb, "us-east-1", invocations, avg_duration_ms
                    )
                    == expected
                )


def test_nodegroup_cache_distinguishes_the_order_of_types() -> None:
    """The first type takes the remainder, so swapping two types is a different price."""
    loader = _FreshLoader()
    assert [i.quantity for i in loader.price_eks_nodegroup(["m5.large", "m5.xlarge"], 5)] == [3, 2]
    swapped = loader.price_eks_nodegroup(["m5.xlarge", "m5.large"], 5)
    assert [(i.usage_type, i.quantity) for i in swapped] == [
        ("BoxUsage:m5.xlarge", 3),
        ("BoxUsage:m5.large", 2),
    ]
