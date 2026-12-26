"""EKS: control plane and node group prices, scaling and selectors.

The bill and ground truth over a lifecycle are in test_service_billing.py; refusals
shared by every service and attribute bounds are in test_service_guards.py.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from curgen.models import EKSNodeGroupResource
from curgen.pricing import PricingLoader
from curgen.selector import select_resources
from tests.service_helpers import (
    ACCOUNT,
    REGION,
    SECONDS_PER_HOUR,
    assert_line_items,
    make_director,
    rates,
)


def test_cluster_bills_one_control_plane_hour() -> None:
    """The control plane is a flat hourly charge."""
    loader = PricingLoader()
    assert_line_items(
        loader.price_eks_cluster(),
        [
            (
                "USE1-AmazonEKS-Hours:perCluster",
                "Hours",
                1,
                rates(loader, "eks")["cluster"]["hourly_price"],
            )
        ],
    )


@pytest.mark.parametrize(
    ("desired_size", "medium", "large"), [(2, 1, 1), (4, 2, 2), (5, 3, 2), (9, 5, 4)]
)
def test_nodes_are_split_over_the_instance_types(
    desired_size: int, medium: int, large: int
) -> None:
    """Nodes bill at EC2 rates; an odd node goes to the first type."""
    loader = PricingLoader()
    assert_line_items(
        loader.price_eks_nodegroup(["t3.medium", "m5.large"], desired_size),
        [
            (
                "BoxUsage:t3.medium",
                "Hrs",
                medium,
                loader.get_hourly_price("ec2", REGION, "t3.medium"),
            ),
            ("BoxUsage:m5.large", "Hrs", large, loader.get_hourly_price("ec2", REGION, "m5.large")),
        ],
    )


def test_scaling_changes_only_what_is_given(tmp_path: Path) -> None:
    """The size limits and the desired size can each be changed alone."""
    director = make_director(tmp_path)
    group_id = director.create_eks_nodegroup(
        "prod", "ng", ["m5.large"], 2, 1, 5, 20, ACCOUNT, REGION
    )
    director.env.run(until=SECONDS_PER_HOUR)
    group = director.world.get_resource(group_id)
    assert isinstance(group, EKSNodeGroupResource)

    assert director.scale_eks_nodegroup(group_id, desired_size=4)
    assert (group.desired_size, group.min_size, group.max_size) == (4, 1, 5)
    director.env.run(until=2 * SECONDS_PER_HOUR)
    assert director.scale_eks_nodegroup(group_id, min_size=3, max_size=8)
    assert (group.desired_size, group.min_size, group.max_size) == (4, 3, 8)


def test_cluster_name_selects_the_cluster_and_its_node_groups(tmp_path: Path) -> None:
    """A name that merely starts the same does not match."""
    director = make_director(tmp_path)
    owned: dict[str, set[str]] = {}
    for cluster in ("prod", "prod-2"):
        owned[cluster] = {
            director.create_eks_cluster(cluster, "1.29", ACCOUNT, REGION),
            director.create_eks_nodegroup(
                cluster, "ng", ["m5.large"], 2, 1, 5, 20, ACCOUNT, REGION
            ),
        }
    selected = select_resources(director.world, "cluster_name=prod", 10)
    assert {r.id for r in selected} == owned["prod"]
