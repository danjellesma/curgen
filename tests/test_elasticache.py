"""ElastiCache: node prices, parameter groups and modification.

The bill and ground truth over a lifecycle are in test_service_billing.py; refusals
shared by every service and attribute bounds are in test_service_guards.py.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from curgen.models import ElastiCacheResource
from curgen.pricing import PricingLoader
from tests.service_helpers import (
    ACCOUNT,
    REGION,
    SECONDS_PER_HOUR,
    assert_line_items,
    make_director,
    rates,
)


@pytest.mark.parametrize("engine", ["redis", "memcached"])
@pytest.mark.parametrize("node_type", ["cache.t3.micro", "cache.r5.large"])
@pytest.mark.parametrize("nodes", [1, 5])
def test_every_node_bills_its_hourly_rate(engine: str, node_type: str, nodes: int) -> None:
    """The quantity is node-hours, so the rate stays the published per-node one."""
    loader = PricingLoader()
    rate = rates(loader, "elasticache")[engine][node_type]["hourly_price"]
    assert_line_items(
        loader.price_elasticache(node_type, engine, nodes),
        [(f"NodeUsage:{node_type}", "Hrs", nodes, rate)],
    )


def test_unknown_node_type_still_bills_every_node() -> None:
    """The fallback rate is per node as well, and the substitution is recorded."""
    loader = PricingLoader()
    one = loader.get_elasticache_hourly_price("cache.unknown.type", "redis", 1)
    assert one > 0
    assert loader.fallback_count == 1
    three = loader.get_elasticache_hourly_price("cache.unknown.type", "redis", 3)
    assert three == pytest.approx(3 * one)


@pytest.mark.parametrize(
    ("engine", "version", "group"),
    [
        ("redis", "7.0", "default.redis7"),
        ("redis", "6.2", "default.redis6"),
        ("memcached", "1.6.22", "default.memcached1"),
    ],
)
def test_default_parameter_group_follows_the_engine(
    engine: str, version: str, group: str, tmp_path: Path
) -> None:
    """The default group is named after the engine and its major version."""
    director = make_director(tmp_path)
    cluster_id = director.create_elasticache_cluster(
        "c1", engine, "cache.m5.large", ACCOUNT, REGION, engine_version=version
    )
    cluster = director.world.get_resource(cluster_id)
    assert isinstance(cluster, ElastiCacheResource)
    assert cluster.cache_parameter_group == group


def test_modify_changes_only_what_is_given(tmp_path: Path) -> None:
    """Node count and node type can each be changed alone."""
    director = make_director(tmp_path)
    cluster_id = director.create_elasticache_cluster(
        "c1", "redis", "cache.m5.large", ACCOUNT, REGION, num_cache_nodes=2
    )
    director.env.run(until=SECONDS_PER_HOUR)
    cluster = director.world.get_resource(cluster_id)
    assert isinstance(cluster, ElastiCacheResource)

    assert director.modify_elasticache_cluster(cluster_id, num_cache_nodes=4)
    assert (cluster.node_type, cluster.num_cache_nodes) == ("cache.m5.large", 4)
    director.env.run(until=2 * SECONDS_PER_HOUR)
    assert director.modify_elasticache_cluster(cluster_id, node_type="cache.r5.large")
    assert (cluster.node_type, cluster.num_cache_nodes) == ("cache.r5.large", 4)
