"""Tests for ElastiCache support in CURGen.

This module contains comprehensive tests for ElastiCache models, director operations,
pricing calculations and CUR row generation.
"""

from datetime import datetime
from decimal import Decimal

import pytest

from curgen.models import (
    ElastiCacheResource,
    ElastiCacheState,
    ElastiCacheStateTransition,
    ResourceState,
)
from curgen.pricing import PricingLoader, sum_line_items


class TestElastiCacheState:
    """Tests for ElastiCacheState enum."""

    def test_creating_state(self) -> None:
        """Test CREATING state value."""
        assert ElastiCacheState.CREATING.value == "creating"

    def test_available_state(self) -> None:
        """Test AVAILABLE state value."""
        assert ElastiCacheState.AVAILABLE.value == "available"

    def test_modifying_state(self) -> None:
        """Test MODIFYING state value."""
        assert ElastiCacheState.MODIFYING.value == "modifying"

    def test_deleting_state(self) -> None:
        """Test DELETING state value."""
        assert ElastiCacheState.DELETING.value == "deleting"

    def test_deleted_state(self) -> None:
        """Test DELETED state value."""
        assert ElastiCacheState.DELETED.value == "deleted"

    def test_all_states_present(self) -> None:
        """Test all expected states are present."""
        expected_states = {"creating", "available", "modifying", "deleting", "deleted"}
        actual_states = {state.value for state in ElastiCacheState}
        assert actual_states == expected_states


class TestElastiCacheStateTransition:
    """Tests for ElastiCacheStateTransition model."""

    def test_create_state_transition(self) -> None:
        """Test creating a state transition."""
        timestamp = datetime(2024, 1, 15, 10, 0, 0)
        transition = ElastiCacheStateTransition(
            state=ElastiCacheState.CREATING,
            timestamp=timestamp,
        )
        assert transition.state == ElastiCacheState.CREATING
        assert transition.timestamp == timestamp

    def test_transition_to_available(self) -> None:
        """Test transition to AVAILABLE state."""
        timestamp = datetime(2024, 1, 15, 10, 5, 0)
        transition = ElastiCacheStateTransition(
            state=ElastiCacheState.AVAILABLE,
            timestamp=timestamp,
        )
        assert transition.state == ElastiCacheState.AVAILABLE


class TestElastiCacheResource:
    """Tests for ElastiCacheResource model."""

    def test_create_redis_cluster(self) -> None:
        """Test creating a Redis ElastiCache cluster."""
        cluster = ElastiCacheResource(
            id="arn:aws:elasticache:us-east-1:123456789012:cluster:my-redis-cluster",
            resource_type="elasticache",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.CREATING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            cluster_id="my-redis-cluster",
            cluster_arn="arn:aws:elasticache:us-east-1:123456789012:cluster:my-redis-cluster",
            engine="redis",
            node_type="cache.t3.micro",
            num_cache_nodes=1,
            engine_version="7.0",
        )
        assert cluster.cluster_id == "my-redis-cluster"
        assert cluster.engine == "redis"
        assert cluster.node_type == "cache.t3.micro"
        assert cluster.num_cache_nodes == 1
        assert cluster.engine_version == "7.0"
        assert cluster.elasticache_state == ElastiCacheState.CREATING

    def test_create_memcached_cluster(self) -> None:
        """Test creating a Memcached ElastiCache cluster."""
        cluster = ElastiCacheResource(
            id="arn:aws:elasticache:us-east-1:123456789012:cluster:my-memcached",
            resource_type="elasticache",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.CREATING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            cluster_id="my-memcached",
            cluster_arn="arn:aws:elasticache:us-east-1:123456789012:cluster:my-memcached",
            engine="memcached",
            node_type="cache.m5.large",
            num_cache_nodes=3,
            engine_version="1.6",
        )
        assert cluster.engine == "memcached"
        assert cluster.node_type == "cache.m5.large"
        assert cluster.num_cache_nodes == 3

    def test_cluster_with_multiple_nodes(self) -> None:
        """Test creating a cluster with multiple nodes."""
        cluster = ElastiCacheResource(
            id="arn:aws:elasticache:us-east-1:123456789012:cluster:multi-node",
            resource_type="elasticache",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.CREATING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            cluster_id="multi-node",
            cluster_arn="arn:aws:elasticache:us-east-1:123456789012:cluster:multi-node",
            engine="redis",
            node_type="cache.r5.large",
            num_cache_nodes=5,
        )
        assert cluster.num_cache_nodes == 5

    def test_cluster_with_security_groups(self) -> None:
        """Test creating a cluster with security groups."""
        cluster = ElastiCacheResource(
            id="arn:aws:elasticache:us-east-1:123456789012:cluster:secure",
            resource_type="elasticache",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.CREATING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            cluster_id="secure",
            cluster_arn="arn:aws:elasticache:us-east-1:123456789012:cluster:secure",
            engine="redis",
            node_type="cache.t3.micro",
            security_groups=["sg-12345678", "sg-87654321"],
        )
        assert len(cluster.security_groups) == 2
        assert "sg-12345678" in cluster.security_groups

    def test_cluster_with_tags(self) -> None:
        """Test creating a cluster with tags."""
        cluster = ElastiCacheResource(
            id="arn:aws:elasticache:us-east-1:123456789012:cluster:tagged",
            resource_type="elasticache",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.CREATING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            cluster_id="tagged",
            cluster_arn="arn:aws:elasticache:us-east-1:123456789012:cluster:tagged",
            engine="redis",
            node_type="cache.t3.micro",
            tags={"Environment": "production", "Team": "backend"},
        )
        assert cluster.tags["Environment"] == "production"
        assert cluster.tags["Team"] == "backend"

    def test_state_transitions_list(self) -> None:
        """Test adding state transitions to a cluster."""
        cluster = ElastiCacheResource(
            id="arn:aws:elasticache:us-east-1:123456789012:cluster:transitions",
            resource_type="elasticache",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.CREATING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            cluster_id="transitions",
            cluster_arn="arn:aws:elasticache:us-east-1:123456789012:cluster:transitions",
            engine="redis",
            node_type="cache.t3.micro",
        )

        # Add initial transition
        cluster.state_transitions.append(
            ElastiCacheStateTransition(
                state=ElastiCacheState.CREATING,
                timestamp=datetime(2024, 1, 15, 10, 0, 0),
            )
        )

        # Add available transition
        cluster.state_transitions.append(
            ElastiCacheStateTransition(
                state=ElastiCacheState.AVAILABLE,
                timestamp=datetime(2024, 1, 15, 10, 5, 0),
            )
        )

        assert len(cluster.state_transitions) == 2
        assert cluster.state_transitions[0].state == ElastiCacheState.CREATING
        assert cluster.state_transitions[1].state == ElastiCacheState.AVAILABLE

    def test_default_parameter_group_redis(self) -> None:
        """Test default parameter group for Redis."""
        cluster = ElastiCacheResource(
            id="arn:aws:elasticache:us-east-1:123456789012:cluster:default-pg",
            resource_type="elasticache",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.CREATING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            cluster_id="default-pg",
            cluster_arn="arn:aws:elasticache:us-east-1:123456789012:cluster:default-pg",
            engine="redis",
            node_type="cache.t3.micro",
        )
        assert cluster.cache_parameter_group == "default.redis7"


class TestElastiCachePricing:
    """Tests for ElastiCache pricing calculations."""

    def test_redis_t3_micro_pricing(self) -> None:
        """Test pricing for Redis cache.t3.micro."""
        loader = PricingLoader()
        price = loader.get_elasticache_hourly_price(
            node_type="cache.t3.micro",
            engine="redis",
            num_nodes=1,
            region="us-east-1",
        )
        assert price == pytest.approx(0.017, rel=0.01)

    def test_redis_t3_small_pricing(self) -> None:
        """Test pricing for Redis cache.t3.small."""
        loader = PricingLoader()
        price = loader.get_elasticache_hourly_price(
            node_type="cache.t3.small",
            engine="redis",
            num_nodes=1,
            region="us-east-1",
        )
        assert price == pytest.approx(0.034, rel=0.01)

    def test_redis_m5_large_pricing(self) -> None:
        """Test pricing for Redis cache.m5.large."""
        loader = PricingLoader()
        price = loader.get_elasticache_hourly_price(
            node_type="cache.m5.large",
            engine="redis",
            num_nodes=1,
            region="us-east-1",
        )
        assert price == pytest.approx(0.156, rel=0.01)

    def test_redis_r5_large_pricing(self) -> None:
        """Test pricing for Redis cache.r5.large."""
        loader = PricingLoader()
        price = loader.get_elasticache_hourly_price(
            node_type="cache.r5.large",
            engine="redis",
            num_nodes=1,
            region="us-east-1",
        )
        assert price == pytest.approx(0.216, rel=0.01)

    def test_memcached_t3_micro_pricing(self) -> None:
        """Test pricing for Memcached cache.t3.micro."""
        loader = PricingLoader()
        price = loader.get_elasticache_hourly_price(
            node_type="cache.t3.micro",
            engine="memcached",
            num_nodes=1,
            region="us-east-1",
        )
        assert price == pytest.approx(0.017, rel=0.01)

    def test_memcached_m5_large_pricing(self) -> None:
        """Test pricing for Memcached cache.m5.large."""
        loader = PricingLoader()
        price = loader.get_elasticache_hourly_price(
            node_type="cache.m5.large",
            engine="memcached",
            num_nodes=1,
            region="us-east-1",
        )
        assert price == pytest.approx(0.156, rel=0.01)

    def test_multiple_nodes_pricing(self) -> None:
        """Test pricing scales with number of nodes."""
        loader = PricingLoader()
        single_node_price = loader.get_elasticache_hourly_price(
            node_type="cache.t3.micro",
            engine="redis",
            num_nodes=1,
            region="us-east-1",
        )
        multi_node_price = loader.get_elasticache_hourly_price(
            node_type="cache.t3.micro",
            engine="redis",
            num_nodes=3,
            region="us-east-1",
        )
        assert multi_node_price == pytest.approx(single_node_price * 3, rel=0.01)

    def test_unknown_node_type_fallback(self) -> None:
        """Test fallback pricing for unknown node type."""
        loader = PricingLoader()
        price = loader.get_elasticache_hourly_price(
            node_type="cache.unknown.type",
            engine="redis",
            num_nodes=1,
            region="us-east-1",
        )
        # Should fall back to default pricing
        assert price > 0


class TestElastiCacheARN:
    """Tests for ElastiCache ARN format."""

    def test_arn_format(self) -> None:
        """Test correct ARN format for ElastiCache clusters."""
        cluster = ElastiCacheResource(
            id="arn:aws:elasticache:us-east-1:123456789012:cluster:my-cluster",
            resource_type="elasticache",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.CREATING,
            created_at=datetime(2024, 1, 15, 10, 0, 0),
            cluster_id="my-cluster",
            cluster_arn="arn:aws:elasticache:us-east-1:123456789012:cluster:my-cluster",
            engine="redis",
            node_type="cache.t3.micro",
        )

        # Verify ARN format
        arn_parts = cluster.cluster_arn.split(":")
        assert arn_parts[0] == "arn"
        assert arn_parts[1] == "aws"
        assert arn_parts[2] == "elasticache"
        assert arn_parts[3] == cluster.region
        assert arn_parts[4] == cluster.account_id
        assert arn_parts[5].startswith("cluster")


class TestElastiCacheDecomposition:
    """Tests for ElastiCache price decomposition (quantity=num_nodes, rate=per-node price)."""

    @pytest.mark.parametrize("num_nodes", [1, 2, 5])
    def test_price_elasticache_quantity_is_num_nodes(self, num_nodes: int) -> None:
        loader = PricingLoader()
        items = loader.price_elasticache(
            node_type="cache.t3.micro", engine="redis", num_nodes=num_nodes, region="us-east-1"
        )
        assert len(items) == 1
        item = items[0]
        assert item.quantity == Decimal(num_nodes)
        assert item.rate == Decimal("0.017")
        assert item.cost == item.quantity * item.rate

    def test_price_elasticache_fallback_quantity_is_num_nodes(self) -> None:
        loader = PricingLoader()
        items = loader.price_elasticache(
            node_type="cache.unknown.type", engine="redis", num_nodes=3, region="us-east-1"
        )
        assert len(items) == 1
        item = items[0]
        assert item.quantity == Decimal(3)
        assert item.rate > Decimal("0")

    def test_price_elasticache_matches_summing_wrapper(self) -> None:
        loader = PricingLoader()
        items = loader.price_elasticache(
            node_type="cache.m5.large", engine="redis", num_nodes=4, region="us-east-1"
        )
        wrapper_price = loader.get_elasticache_hourly_price(
            node_type="cache.m5.large", engine="redis", num_nodes=4, region="us-east-1"
        )
        assert abs(sum_line_items(items) - wrapper_price) < 1e-9
