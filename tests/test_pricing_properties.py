"""Property-based tests for curgen.pricing.PricingLoader.

Complements tests/test_pricing_accuracy.py's example-based coverage. Focuses
on the guarantees PricingLoader's own docstrings claim about its
memoization layer (a `functools.lru_cache` per service, or -- for
price_eks_nodegroup, whose instance_types argument is an unhashable list --
an explicit dict memo):

    "price_*() returns a defensive copy of the cached list; get_*_hourly_price()
    sums that copy, so wrapper floats are bit-identical to the uncached
    computation."

That is two separate claims, tested separately below: (1) the returned list
is a fresh, independently-mutable copy each call, and (2) the cached and
uncached code paths compute bit-identical results.

Note on get_*_hourly_price(): every one of these wrappers we found is
literally `_sum_line_items(self.price_X(...))` -- summing the line items is
the entire implementation, so "sum of line items equals get_*_hourly_price()"
is a tautology by inspection, not an independent check. It's still included
(test_get_hourly_price_equals_sum_of_line_items) as drift protection: if a
future get_*_hourly_price() stops being a pure passthrough (e.g. adds
rounding or a surcharge), this test will catch the divergence even though it
currently proves nothing beyond "the wrapper calls the function it wraps".

price_ec2's price is a direct, undecorated lookup from
pricing/aws_pricing.json (see PricingLoader._price_ec2_uncached), so for
every real (region, instance_type) pair in that file,
get_hourly_price("ec2", region, instance_type) must equal the JSON's
"hourly_price" field exactly -- this is the one property in this module that
is *not* a tautology, since it ties the loader's output back to a source
the loader itself does not consult at property-check time.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from curgen.pricing import PricingLoader, _sum_line_items
from curgen.usage_types import regional
from tests._hypothesis_profiles import load_ci_profile

load_ci_profile()

# Marks the pricing snapshot tests, so they can be selected or skipped with -m.
pytestmark = pytest.mark.pricing_snapshot

_PRICING_FILE = Path(__file__).parent.parent / "pricing" / "aws_pricing.json"
_PRICING_JSON = json.loads(_PRICING_FILE.read_text())
_SERVICES = _PRICING_JSON["services"]

# Real (region, instance_type) pairs CURGen actually prices EC2 with.
_EC2_REGION_TYPE_PAIRS: list[tuple[str, str]] = [
    (region, itype) for region, region_data in _SERVICES["ec2"].items() for itype in region_data
]


class _FreshLoader(PricingLoader):
    """A new ``PricingLoader`` (empty memo caches) without re-reading the JSON.

    Every example builds its own loader so the memoization properties start from
    cold caches; re-parsing the 5.7 MB pricing file for each of those ~550
    examples was most of this module's runtime. The data is parsed once, into a
    copy separate from ``_PRICING_JSON`` above, so the source-tie test still
    compares the loader against data the loader never touched.
    """

    _parsed: dict[str, Any] | None = None

    def _load_pricing_data(self, pricing_file: Path) -> dict[str, Any]:
        if _FreshLoader._parsed is None:
            _FreshLoader._parsed = super()._load_pricing_data(pricing_file)
        return _FreshLoader._parsed


_EBS_VOLUME_TYPES: list[str] = list(_SERVICES["ebs"]["us-east-1"].keys())
_ELB_TYPES: list[str] = list(_SERVICES["elb"]["us-east-1"].keys())


# ---------------------------------------------------------------------------
# EC2: direct tie to the JSON source
# ---------------------------------------------------------------------------


@given(pair=st.sampled_from(_EC2_REGION_TYPE_PAIRS))
def test_ec2_hourly_price_matches_json_source(pair: tuple[str, str]) -> None:
    region, instance_type = pair
    loader = _FreshLoader(pricing_file=_PRICING_FILE)
    expected = float(_SERVICES["ec2"][region][instance_type]["hourly_price"])
    assert loader.get_hourly_price("ec2", region, instance_type) == expected


@given(pair=st.sampled_from(_EC2_REGION_TYPE_PAIRS))
def test_price_ec2_returns_defensive_copy(pair: tuple[str, str]) -> None:
    region, instance_type = pair
    loader = _FreshLoader(pricing_file=_PRICING_FILE)

    first = loader.price_ec2(region=region, instance_type=instance_type)
    first.clear()  # mutate the caller's copy

    second = loader.price_ec2(region=region, instance_type=instance_type)
    assert len(second) == 1, "mutating the first result must not affect subsequent calls"
    assert second[0].usage_type == regional(f"BoxUsage:{instance_type}", region)


@given(pair=st.sampled_from(_EC2_REGION_TYPE_PAIRS))
def test_price_ec2_cached_matches_uncached(pair: tuple[str, str]) -> None:
    region, instance_type = pair
    loader = _FreshLoader(pricing_file=_PRICING_FILE)

    cached = loader.price_ec2(region=region, instance_type=instance_type)
    uncached = loader._price_ec2_uncached(region=region, instance_type=instance_type)  # noqa: SLF001
    assert cached == uncached


# ---------------------------------------------------------------------------
# EBS: sizing/IOPS/throughput vary; check finiteness, non-negativity, and the
# same memoization contract.
# ---------------------------------------------------------------------------


@given(
    volume_type=st.sampled_from(_EBS_VOLUME_TYPES),
    size_gb=st.integers(min_value=1, max_value=16384),
    iops=st.one_of(st.none(), st.integers(min_value=100, max_value=64000)),
    throughput=st.one_of(st.none(), st.integers(min_value=125, max_value=4000)),
)
def test_price_ebs_is_finite_and_nonnegative(
    volume_type: str, size_gb: int, iops: int | None, throughput: int | None
) -> None:
    loader = _FreshLoader(pricing_file=_PRICING_FILE)
    price = loader.get_ebs_hourly_price(
        volume_type=volume_type, size_gb=size_gb, iops=iops, throughput=throughput
    )
    assert math.isfinite(price)
    assert price >= 0.0


@given(
    volume_type=st.sampled_from(_EBS_VOLUME_TYPES),
    size_gb=st.integers(min_value=1, max_value=16384),
)
def test_price_ebs_returns_defensive_copy(volume_type: str, size_gb: int) -> None:
    loader = _FreshLoader(pricing_file=_PRICING_FILE)

    first = loader.price_ebs(volume_type=volume_type, size_gb=size_gb)
    original_len = len(first)
    first.append(first[0])  # mutate the caller's copy

    second = loader.price_ebs(volume_type=volume_type, size_gb=size_gb)
    assert len(second) == original_len


@given(
    volume_type=st.sampled_from(_EBS_VOLUME_TYPES),
    size_gb=st.integers(min_value=1, max_value=16384),
)
def test_price_ebs_cached_matches_uncached(volume_type: str, size_gb: int) -> None:
    loader = _FreshLoader(pricing_file=_PRICING_FILE)

    cached = loader.price_ebs(volume_type=volume_type, size_gb=size_gb)
    uncached = loader._price_ebs_uncached(  # noqa: SLF001
        volume_type=volume_type, size_gb=size_gb, iops=None, throughput=None, region="us-east-1"
    )
    assert cached == uncached


# ---------------------------------------------------------------------------
# ELB and EKS node group: same memoization contract, different cache
# mechanism (EKS node group uses a hand-rolled dict memo since its
# instance_types argument is an unhashable list).
# ---------------------------------------------------------------------------


@given(lb_type=st.sampled_from(_ELB_TYPES))
def test_price_elb_cached_matches_uncached_and_is_finite(lb_type: str) -> None:
    loader = _FreshLoader(pricing_file=_PRICING_FILE)

    cached = loader.price_elb(lb_type=lb_type)
    uncached = loader._price_elb_uncached(lb_type=lb_type)  # noqa: SLF001
    assert cached == uncached

    price = loader.get_elb_hourly_price(lb_type=lb_type)
    assert math.isfinite(price)
    assert price >= 0.0


@given(
    instance_types=st.lists(
        st.sampled_from([t for _, t in _EC2_REGION_TYPE_PAIRS]), min_size=1, max_size=3
    ),
    desired_size=st.integers(min_value=0, max_value=20),
)
def test_price_eks_nodegroup_returns_defensive_copy(
    instance_types: list[str], desired_size: int
) -> None:
    loader = _FreshLoader(pricing_file=_PRICING_FILE)

    first = loader.price_eks_nodegroup(instance_types=instance_types, desired_size=desired_size)
    original_len = len(first)
    first.clear()  # mutate the caller's copy

    second = loader.price_eks_nodegroup(instance_types=instance_types, desired_size=desired_size)
    assert len(second) == original_len, "mutating the first result must not affect subsequent calls"


@given(
    instance_types=st.lists(
        st.sampled_from([t for _, t in _EC2_REGION_TYPE_PAIRS]), min_size=1, max_size=3
    ),
    desired_size=st.integers(min_value=0, max_value=20),
)
def test_price_eks_nodegroup_is_finite_and_nonnegative(
    instance_types: list[str], desired_size: int
) -> None:
    loader = _FreshLoader(pricing_file=_PRICING_FILE)
    price = loader.get_eks_nodegroup_hourly_price(
        instance_types=instance_types, desired_size=desired_size
    )
    assert math.isfinite(price)
    assert price >= 0.0


# ---------------------------------------------------------------------------
# get_*_hourly_price() == sum(line items) -- tautological by inspection (see
# module docstring), kept as drift protection.
# ---------------------------------------------------------------------------


@given(pair=st.sampled_from(_EC2_REGION_TYPE_PAIRS))
def test_get_hourly_price_equals_sum_of_line_items(pair: tuple[str, str]) -> None:
    region, instance_type = pair
    loader = _FreshLoader(pricing_file=_PRICING_FILE)
    items = loader.price_ec2(region=region, instance_type=instance_type)
    expected = _sum_line_items(items)
    assert loader.get_hourly_price("ec2", region, instance_type) == expected


# ---------------------------------------------------------------------------
# Fallback behavior: PricingLoader is documented to gracefully degrade to
# DEFAULT_HOURLY_PRICE for unknown inputs rather than raising -- so even for
# arbitrary garbage text, the result must still be a finite, non-negative
# price.
# ---------------------------------------------------------------------------


@given(
    service=st.text(min_size=0, max_size=20),
    region=st.text(min_size=0, max_size=20),
    instance_type=st.text(min_size=0, max_size=20),
)
def test_get_hourly_price_finite_nonnegative_for_arbitrary_inputs(
    service: str, region: str, instance_type: str
) -> None:
    loader = _FreshLoader(pricing_file=_PRICING_FILE)
    price = loader.get_hourly_price(service, region, instance_type)
    assert math.isfinite(price)
    assert price >= 0.0
