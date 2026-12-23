"""OpenSearch pricing: data nodes, per-node storage and dedicated masters."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from curgen.pricing import PricingLoader
from tests.priced_run_helpers import billed, monthly, resource_cost_by_hour, synthetic_pricing
from tests.service_helpers import run_events

_RATES = {
    "instance": {
        "m5.large.search": {"hourly_price": 0.1},
        "r5.large.search": {"hourly_price": 0.2},
    },
    "storage": {"gp2_gb_month": 0.146, "gp3_gb_month": 0.073},
}
_STORAGE_GP3 = ("ES:GP3-Storage", "GB-Mo", monthly(300), Decimal("0.073"))


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        pytest.param(
            {},
            [("ESInstance:r5.large.search", "Hrs", Decimal(3), Decimal("0.2")), _STORAGE_GP3],
            id="data-nodes-only",
        ),
        pytest.param(
            {"ebs_volume_type": "gp2"},
            [
                ("ESInstance:r5.large.search", "Hrs", Decimal(3), Decimal("0.2")),
                ("ES:GP2-Storage", "GB-Mo", monthly(300), Decimal("0.146")),
            ],
            id="gp2-storage",
        ),
        pytest.param(
            {
                "dedicated_master_enabled": True,
                "dedicated_master_type": "m5.large.search",
                "dedicated_master_count": 2,
            },
            [
                ("ESInstance:r5.large.search", "Hrs", Decimal(3), Decimal("0.2")),
                _STORAGE_GP3,
                ("ESInstance:m5.large.search", "Hrs", Decimal(2), Decimal("0.1")),
            ],
            id="masters-of-another-type",
        ),
        pytest.param(
            {
                "dedicated_master_enabled": True,
                "dedicated_master_type": "r5.large.search",
                "dedicated_master_count": 2,
            },
            [("ESInstance:r5.large.search", "Hrs", Decimal(5), Decimal("0.2")), _STORAGE_GP3],
            id="masters-of-the-same-type-share-a-line",
        ),
        pytest.param(
            {
                "dedicated_master_enabled": False,
                "dedicated_master_type": "m5.large.search",
                "dedicated_master_count": 2,
            },
            [("ESInstance:r5.large.search", "Hrs", Decimal(3), Decimal("0.2")), _STORAGE_GP3],
            id="masters-disabled",
        ),
    ],
)
def test_domain_line_items(
    tmp_path: Path, options: dict[str, Any], expected: list[tuple[str, str, Decimal, Decimal]]
) -> None:
    """Storage is billed per data node, and AWS has no separate usage type for masters."""
    prices = synthetic_pricing(tmp_path, "opensearch", _RATES)
    items = prices.price_opensearch("r5.large.search", 3, 100, **options)
    assert billed(items) == expected


def test_unknown_node_type_falls_back_and_says_so() -> None:
    """An unpriced node type uses the default rate per node, and the fallback is recorded."""
    prices = PricingLoader()
    nodes = prices.price_opensearch("z9.huge.search", 2, 100)[0]
    assert (nodes.quantity, nodes.rate) == (Decimal(2), Decimal("0.142"))
    assert ("opensearch", "us-east-1", "instance.z9.huge.search.hourly_price") in prices.fallbacks


def test_scripted_domain_options_reach_the_bill(tmp_path: Path) -> None:
    """Node, storage and master settings on the create event all price the domain."""
    event = {
        "hour": 0,
        "action": "create_opensearch_domains",
        "count": 1,
        "domain_name": "search",
        "instance_type": "r5.large.search",
        "instance_count": 3,
        "ebs_volume_size": 200,
        "ebs_volume_type": "gp2",
        "dedicated_master_enabled": True,
        "dedicated_master_type": "m5.large.search",
        "dedicated_master_count": 3,
    }
    run = run_events(tmp_path, [event], hours=2)

    expected = run.director.pricing_loader.get_opensearch_hourly_price(
        "r5.large.search",
        3,
        200,
        ebs_volume_type="gp2",
        dedicated_master_enabled=True,
        dedicated_master_type="m5.large.search",
        dedicated_master_count=3,
    )
    domain_id = "arn:aws:es:us-east-1:123456789012:domain/search"
    assert resource_cost_by_hour(run, domain_id) == pytest.approx({1: expected})
