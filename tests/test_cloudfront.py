"""CloudFront: tiered prices, scripted events and selectors.

The bill and ground truth over a lifecycle are in test_service_billing.py; refusals
shared by every service and attribute bounds are in test_service_guards.py.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import pytest

from curgen.models import CloudFrontDistributionResource, CloudFrontState
from curgen.pricing import PricingLoader
from curgen.selector import select_resources
from tests.service_helpers import (
    ACCOUNT,
    SECONDS_PER_HOUR,
    assert_line_items,
    make_director,
    rates,
    run_events,
)

GB_PER_TB = 1024
HOURS_PER_MONTH = 730
TIER_KEYS = (
    "data_transfer_first_10tb_per_gb",
    "data_transfer_next_40tb_per_gb",
    "data_transfer_next_100tb_per_gb",
    "data_transfer_next_350tb_per_gb",
    "data_transfer_next_524tb_per_gb",
    "data_transfer_over_1024tb_per_gb",
)


@pytest.mark.parametrize(
    ("monthly_tb", "tb_per_tier"),
    [
        (5, [5]),
        (10, [10]),
        (30, [10, 20]),
        (100, [10, 40, 50]),
        (300, [10, 40, 100, 150]),
        (800, [10, 40, 100, 350, 300]),
        (2048, [10, 40, 100, 350, 524, 1024]),
    ],
)
def test_each_terabyte_is_billed_at_its_own_tier(
    monthly_tb: int, tb_per_tier: Sequence[int]
) -> None:
    """Crossing a tier re-prices only the traffic above it, never the whole month."""
    loader = PricingLoader()
    tier_rates = rates(loader, "cloudfront")
    monthly_cost = sum(
        tb * GB_PER_TB * tier_rates[key] for tb, key in zip(tb_per_tier, TIER_KEYS, strict=False)
    )
    _, transfer = loader.price_cloudfront(0, monthly_tb * GB_PER_TB)
    assert float(transfer.quantity) == pytest.approx(monthly_tb * GB_PER_TB / HOURS_PER_MONTH)
    assert float(transfer.cost) == pytest.approx(monthly_cost / HOURS_PER_MONTH)


def test_requests_and_transfer_are_separate_line_items() -> None:
    """Each hour bills 1/730 of the month's requests and gigabytes."""
    loader = PricingLoader()
    rate = rates(loader, "cloudfront")
    assert_line_items(
        loader.price_cloudfront(7_300_000, 730.0),
        [
            ("US-Requests-Tier2-HTTPS", "Requests", 10_000, rate["requests_per_10000"] / 10_000),
            ("US-DataTransfer-Out-Bytes", "GB", 1, rate["data_transfer_first_10tb_per_gb"]),
        ],
    )


def test_an_unused_distribution_costs_nothing() -> None:
    """CloudFront has no standing charge."""
    assert PricingLoader().get_cloudfront_hourly_price(0, 0.0) == 0


def test_scripted_events_create_disable_and_delete(tmp_path: Path) -> None:
    """A distribution must be disabled before it can be deleted; the other two are untouched."""
    run = run_events(
        tmp_path,
        [
            {
                "hour": 0,
                "action": "create_cloudfront_distributions",
                "count": 3,
                "origin_domain": "assets.example.com",
                "price_class": "PriceClass_100",
            },
            {
                "hour": 1,
                "action": "delete_cloudfront_distributions",
                "count": 1,
                "selector": "cloudfront_state=Deployed",
            },
            {
                "hour": 2,
                "action": "disable_cloudfront_distributions",
                "count": 1,
                "selector": "price_class=PriceClass_100",
            },
            {
                "hour": 4,
                "action": "delete_cloudfront_distributions",
                "count": 1,
                "selector": "enabled=false",
            },
        ],
        hours=6,
    )
    distributions = [
        r
        for r in run.director.world.resources.values()
        if isinstance(r, CloudFrontDistributionResource)
    ]
    assert {(d.origin_domain, d.price_class) for d in distributions} == {
        ("assets.example.com", "PriceClass_100")
    }
    assert sorted((d.cloudfront_state.value, d.enabled) for d in distributions) == [
        ("Deleted", False),
        ("Deployed", True),
        ("Deployed", True),
    ]
    assert [refusal["hour"] for refusal in run.director.refused_actions] == [1]


def test_selectors(tmp_path: Path) -> None:
    """Each CloudFront selector key picks the one distribution it describes."""
    director = make_director(tmp_path)
    target = director.create_cloudfront_distribution(
        ACCOUNT, origin_domain="a.example.com", price_class="PriceClass_100"
    )
    director.create_cloudfront_distribution(
        ACCOUNT, origin_domain="b.example.com", price_class="PriceClass_200"
    )
    director.env.run(until=SECONDS_PER_HOUR)
    assert director.disable_cloudfront_distribution(target)
    resource = director.world.get_resource(target)
    assert isinstance(resource, CloudFrontDistributionResource)
    assert resource.cloudfront_state is CloudFrontState.DISABLING

    for selector in (
        f"distribution_id={resource.distribution_id}",
        "origin_domain=a.example.com",
        "price_class=PriceClass_100",
        "enabled=false",
        "cloudfront_state=Disabling",
    ):
        assert [r.id for r in select_resources(director.world, selector, 10)] == [target], selector
