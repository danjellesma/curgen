"""Redshift pricing and deleting a paused cluster."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from curgen.models import ResourceState
from curgen.pricing import PricingLoader
from tests.priced_run_helpers import billed, resource_cost_by_hour, synthetic_pricing, tagged
from tests.service_helpers import run_events


def test_cluster_bills_one_line_of_node_hours(tmp_path: Path) -> None:
    """The quantity is the node count and the rate is per node, not a premultiplied total."""
    prices = synthetic_pricing(
        tmp_path, "redshift", {"on_demand": {"ra3.xlplus": {"hourly_price": 1.1}}}
    )
    assert billed(prices.price_redshift("ra3.xlplus", number_of_nodes=3)) == [
        ("Node:ra3.xlplus", "Hrs", Decimal(3), Decimal("1.1"))
    ]


def test_unknown_node_type_falls_back_and_says_so() -> None:
    """An unpriced node type uses the default rate per node, and the fallback is recorded."""
    prices = PricingLoader()
    (item,) = prices.price_redshift("made.up", number_of_nodes=4)
    assert (item.quantity, item.rate) == (Decimal(4), Decimal("0.25"))
    assert ("redshift", "us-east-1", "on_demand.made.up.hourly_price") in prices.fallbacks


def test_paused_cluster_can_be_deleted_without_billing_again(tmp_path: Path) -> None:
    """Deleting from PAUSED must not pass back through a billable state."""
    on = {"selector": "tag:Svc=redshift"}
    events = [
        {
            "hour": 0,
            "action": "create_redshift_clusters",
            "count": 1,
            "tags": {"Svc": "redshift"},
        },
        {"hour": 2, "action": "pause_redshift_clusters", **on},
        {"hour": 4, "action": "delete_redshift_clusters", **on},
    ]
    run = run_events(tmp_path, events, hours=7)

    (cluster,) = tagged(run, "redshift")
    assert cluster.state is ResourceState.TERMINATED
    assert run.director.refused_actions == []
    assert set(resource_cost_by_hour(run, cluster.id)) == {1}
