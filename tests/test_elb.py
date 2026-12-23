"""Load balancers: hourly and capacity-unit prices, and the ARN, per type.

The bill and ground truth over a lifecycle are in test_service_billing.py; refusals
shared by every service and attribute bounds are in test_service_guards.py.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from curgen.models import ELBResource
from curgen.pricing import PricingLoader
from tests.service_helpers import ACCOUNT, REGION, assert_line_items, make_director, rates


@pytest.mark.parametrize(
    ("lb_type", "capacity_usage_type", "rate_key"),
    [
        ("application", "LCUUsage", "lcu_hour_price"),
        ("network", "NLCUUsage", "nlcu_hour_price"),
        ("gateway", "GLCUUsage", "glcu_hour_price"),
    ],
)
@pytest.mark.parametrize("lcu_hours", [0.0, 2.5])
def test_each_type_bills_its_hour_and_its_own_capacity_unit(
    lb_type: str, capacity_usage_type: str, rate_key: str, lcu_hours: float
) -> None:
    """LCU, NLCU and GLCU are different units at different rates; idle ones bill zero of them."""
    loader = PricingLoader()
    rate = rates(loader, "elb")[lb_type]
    assert_line_items(
        loader.price_elb(lb_type, lcu_hours=lcu_hours),
        [
            ("LoadBalancerUsage", "Hrs", 1, rate["hourly_price"]),
            (capacity_usage_type, "LCU-Hrs", lcu_hours, rate[rate_key]),
        ],
    )


@pytest.mark.parametrize(
    ("lb_type", "path"), [("application", "app"), ("network", "net"), ("gateway", "gwy")]
)
def test_arn_names_the_type(lb_type: str, path: str, tmp_path: Path) -> None:
    """AWS encodes the load balancer type in the ARN path."""
    director = make_director(tmp_path)
    load_balancer = director.world.get_resource(
        director.create_load_balancer(lb_type, "internal", ACCOUNT, REGION, name="edge")
    )
    assert isinstance(load_balancer, ELBResource)
    name = load_balancer.load_balancer_name
    assert name.startswith("edge-")
    prefix = f"arn:aws:elasticloadbalancing:{REGION}:{ACCOUNT}:loadbalancer/{path}/{name}/"
    assert load_balancer.load_balancer_arn.startswith(prefix)
