"""Billed node counts for EKS node groups (#95).

Node groups must bill exactly ``desired_size`` nodes across their instance
types, including zero, and a node group scaled to zero must stop producing
node line items.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from curgen.billing_interval import BillingInterval
from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.expansion import get_interval_cur_metadata, get_interval_line_items
from curgen.instance_specs import instance_spec
from curgen.models import EKSNodeGroupResource
from curgen.observers.cur2 import CUR2Observer
from curgen.pricing import PricingLoader, sum_line_items
from curgen.scenario import ScenarioConfig
from curgen.split_hosts import node_group_capacity

ONE_TYPE = ["m5.large"]
TWO_TYPES = ["m5.large", "m5.xlarge"]
THREE_TYPES = ["m5.large", "m5.xlarge", "m5.2xlarge"]


@pytest.mark.parametrize(
    ("instance_types", "desired_size", "expected"),
    [
        # One instance type: every node is that type.
        (ONE_TYPE, 0, []),
        (ONE_TYPE, 1, [("m5.large", 1)]),
        (ONE_TYPE, 2, [("m5.large", 2)]),
        (ONE_TYPE, 3, [("m5.large", 3)]),
        (ONE_TYPE, 5, [("m5.large", 5)]),
        # Two instance types: split evenly, remainder on the first type, and
        # a type with zero nodes emits no line item.
        (TWO_TYPES, 0, []),
        (TWO_TYPES, 1, [("m5.large", 1)]),
        (TWO_TYPES, 2, [("m5.large", 1), ("m5.xlarge", 1)]),
        (TWO_TYPES, 3, [("m5.large", 2), ("m5.xlarge", 1)]),
        (TWO_TYPES, 5, [("m5.large", 3), ("m5.xlarge", 2)]),
        # Three instance types.
        (THREE_TYPES, 0, []),
        (THREE_TYPES, 1, [("m5.large", 1)]),
        (THREE_TYPES, 2, [("m5.large", 2)]),
        (THREE_TYPES, 3, [("m5.large", 1), ("m5.xlarge", 1), ("m5.2xlarge", 1)]),
        (THREE_TYPES, 5, [("m5.large", 3), ("m5.xlarge", 1), ("m5.2xlarge", 1)]),
    ],
)
def test_eks_nodegroup_node_quantities(
    instance_types: list[str],
    desired_size: int,
    expected: list[tuple[str, int]],
) -> None:
    loader = PricingLoader()
    items = loader.price_eks_nodegroup(
        instance_types=instance_types,
        desired_size=desired_size,
        region="us-east-1",
    )
    quantities = [(item.product_attributes["instance_type"], int(item.quantity)) for item in items]
    assert quantities == expected
    assert sum(quantity for _, quantity in quantities) == desired_size
    assert all(item.quantity > 0 for item in items)
    assert loader.fallbacks == []

    wrapper_price = loader.get_eks_nodegroup_hourly_price(
        instance_types=instance_types,
        desired_size=desired_size,
        region="us-east-1",
    )
    assert wrapper_price == pytest.approx(sum_line_items(items))


def test_zero_node_interval_bills_nothing_and_records_no_fallback() -> None:
    """An empty line-item list is zero cost, not a default-priced node."""
    loader = PricingLoader()
    interval = BillingInterval(
        resource_id="arn:aws:eks:us-east-1:123456789012:nodegroup/prod/workers/abc",
        resource_type="eks_nodegroup",
        account_id="123456789012",
        region="us-east-1",
        start_time=datetime(2024, 1, 1, tzinfo=UTC),
        end_time=datetime(2024, 1, 2, tzinfo=UTC),
        key=("ACTIVE", "123456789012", "us-east-1", "eks_nodegroup", ("m5.large",), 0),
        is_billable=True,
    )

    assert get_interval_line_items(interval, loader) == []
    meta = get_interval_cur_metadata(interval, loader)
    assert meta.base_cost == 0.0
    assert meta.base_rate == 0.0
    assert loader.fallbacks == []


def _scale_to_zero_scenario(*, demand_enabled: bool) -> ScenarioConfig:
    return ScenarioConfig.model_validate(
        {
            "scenario_name": "Node group scale to zero",
            "company": "Test Co",
            "seed": 42,
            "simulation": {
                "start_date": "2024-01-15T00:00:00Z",
                "duration_hours": 6,
                "accounts": [{"id": "123456789012", "name": "test", "regions": ["us-east-1"]}],
            },
            "demand": {"enabled": demand_enabled},
            "scripted_events": [
                {
                    "hour": 0,
                    "action": "create_eks_clusters",
                    "count": 1,
                    "cluster_name": "prod",
                },
                {
                    "hour": 0,
                    "action": "create_eks_nodegroups",
                    "count": 1,
                    "cluster_name": "prod",
                    "nodegroup_name": "workers",
                    "instance_types": ["m5.large", "m5.xlarge"],
                    "desired_size": 2,
                    "min_size": 0,
                    "max_size": 2,
                },
                {
                    "hour": 3,
                    "action": "scale_eks_nodegroups",
                    "count": 1,
                    "selector": "resource_type=eks_nodegroup",
                    "desired_size": 0,
                },
            ],
        }
    )


@pytest.mark.parametrize("demand_enabled", [False, True])
def test_scaling_nodegroup_to_zero_stops_billing_nodes(
    tmp_path: Path, demand_enabled: bool
) -> None:
    """End-to-end: billed node rows end when the node group scales to zero."""
    scenario = _scale_to_zero_scenario(demand_enabled=demand_enabled)
    director = FluxDirector(scenario=scenario, output_dir=tmp_path)
    director.add_observer(
        CUR2Observer(
            output_dir=tmp_path,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
            interval_ledger=director.interval_ledger,
            scenario=scenario,
        )
    )
    director.run()

    nodegroup = next(
        resource
        for resource in director.world.resources.values()
        if isinstance(resource, EKSNodeGroupResource)
    )
    assert nodegroup.desired_size == 0

    table = read_cur2_table(
        tmp_path,
        columns=[
            "line_item_resource_id",
            "line_item_usage_start_date",
            "line_item_unblended_cost",
        ],
    )
    node_rows = [row for row in table.to_pylist() if row["line_item_resource_id"] == nodegroup.id]
    assert node_rows
    assert sum(row["line_item_unblended_cost"] for row in node_rows) > 0

    scale_at = (datetime(2024, 1, 15, tzinfo=UTC) + timedelta(hours=3)).replace(tzinfo=None)
    assert all(row["line_item_usage_start_date"] < scale_at for row in node_rows)
    assert director.pricing_loader.fallbacks == []


def test_split_cost_capacity_counts_only_billed_nodes() -> None:
    """Split cost capacity follows the billed node split, including zero."""
    m5_large = instance_spec("m5.large")
    types = ["m5.large", "m5.xlarge"]

    assert node_group_capacity(types, 0) == (0.0, 0.0)
    assert node_group_capacity(types, 1) == (m5_large.vcpu, m5_large.memory_gib)
