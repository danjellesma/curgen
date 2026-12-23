"""Bedrock: per-tier token prices, model swaps and selectors.

The bill and ground truth over a lifecycle are in test_service_billing.py; refusals
shared by every service and attribute bounds are in test_service_guards.py.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from curgen.models import BedrockResource
from curgen.pricing import PricingLoader
from curgen.selector import select_resources
from tests.service_helpers import (
    ACCOUNT,
    REGION,
    SECONDS_PER_HOUR,
    assert_line_items,
    make_director,
    rates,
    run_events,
)

MILLION = 1_000_000


def _model(loader: PricingLoader, provider: str, model: str, tier: str) -> dict[str, Any]:
    return dict(rates(loader, "bedrock")["models"][provider][model][tier])


@pytest.mark.parametrize(
    ("provider", "model", "tier"),
    [
        ("Amazon", "Nova 2.0 Lite", "standard"),
        ("Amazon", "Nova 2.0 Lite", "batch"),
        ("Amazon", "Nova 2.0 Lite", "global_standard"),
        ("Anthropic", "Claude Haiku 5.5", "standard"),
    ],
)
def test_input_and_output_tokens_bill_at_the_tiers_rates(
    provider: str, model: str, tier: str
) -> None:
    """Each tier has its own rates and its own usage types."""
    loader = PricingLoader()
    rate = _model(loader, provider, model, tier)
    assert_line_items(
        loader.price_bedrock(provider, model, tier, 1_000_000, 200_000),
        [
            (rate["input_usagetype"], "Tokens", 1_000_000, rate["input_per_million"] / MILLION),
            (rate["output_usagetype"], "Tokens", 200_000, rate["output_per_million"] / MILLION),
        ],
    )


def test_cache_tokens_bill_at_their_own_rates() -> None:
    """Cached reads are discounted and cache writes carry a premium; neither is input."""
    loader = PricingLoader()
    rate = _model(loader, "Anthropic", "Claude Haiku 5.5", "standard")
    assert_line_items(
        loader.price_bedrock(
            "Anthropic",
            "Claude Haiku 5.5",
            "standard",
            cache_read_tokens_per_hour=500_000,
            cache_write_tokens_per_hour=50_000,
        ),
        [
            (
                rate["cache_read_usagetype"],
                "Tokens",
                500_000,
                rate["cache_read_per_million"] / MILLION,
            ),
            (
                rate["cache_write_usagetype"],
                "Tokens",
                50_000,
                rate["cache_write_per_million"] / MILLION,
            ),
        ],
    )


def test_unknown_model_bills_a_recorded_default() -> None:
    """A mistyped model must show up in the pricing fallbacks, not bill silently."""
    loader = PricingLoader()
    assert loader.get_bedrock_hourly_price("Amazon", "Nova 99", "standard", 1000, 1000) > 0
    assert loader.fallback_count == 2


def test_model_swap_reprices_the_same_traffic(tmp_path: Path) -> None:
    """Moving to another provider's model keeps the token rates and changes the bill."""
    run = run_events(
        tmp_path,
        [
            {
                "hour": 0,
                "action": "create_bedrock_endpoints",
                "endpoint_name": "rag",
                "hourly_input_tokens": 400_000,
                "hourly_output_tokens": 50_000,
            },
            {
                "hour": 2,
                "action": "update_bedrock_endpoints",
                "selector": "endpoint_name=rag",
                "provider": "Anthropic",
                "model_id": "Claude Haiku 5.5",
            },
        ],
        hours=4,
    )
    price = run.director.pricing_loader.get_bedrock_hourly_price
    nova = price("Amazon", "Nova 2.0 Lite", "standard", 400_000, 50_000)
    haiku = price("Anthropic", "Claude Haiku 5.5", "standard", 400_000, 50_000)
    assert nova != haiku
    assert run.cost_by_hour() == pytest.approx({1: nova, 2: haiku, 3: haiku})


def test_selectors(tmp_path: Path) -> None:
    """Each Bedrock selector key picks the one endpoint it describes."""
    director = make_director(tmp_path)
    target = director.create_bedrock_endpoint(
        "chat", ACCOUNT, REGION, provider="Anthropic", model_id="Claude Haiku 5.5", tier="batch"
    )
    director.create_bedrock_endpoint("rag", ACCOUNT, REGION)
    director.env.run(until=SECONDS_PER_HOUR)
    assert director.delete_bedrock_endpoint(target)
    endpoint = director.world.get_resource(target)
    assert isinstance(endpoint, BedrockResource)

    for selector in (
        "endpoint_name=chat",
        "provider=Anthropic",
        "model_id=Claude Haiku 5.5",
        "tier=batch",
        f"bedrock_state={endpoint.bedrock_state.value}",
    ):
        assert [r.id for r in select_resources(director.world, selector, 10)] == [target], selector
