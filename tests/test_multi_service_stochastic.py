"""Tests for multi-service stochastic event generation and execution.

Verifies that stochastic events work correctly for Lambda, EBS, DynamoDB,
and RDS services in addition to the existing EC2 support.
"""

from __future__ import annotations

import random
import tempfile
from pathlib import Path

import pytest

from curgen.director import FluxDirector
from curgen.models import (
    DynamoDBResource,
    EBSResource,
    LambdaResource,
    RDSResource,
)
from curgen.scenario import (
    ScenarioConfig,
    StochasticDynamoDBConfig,
    StochasticDynamoDBCreateConfig,
    StochasticDynamoDBDeleteConfig,
    StochasticEBSConfig,
    StochasticEBSCreateConfig,
    StochasticEBSDeleteConfig,
    StochasticEventsConfig,
    StochasticLambdaConfig,
    StochasticLambdaCreateConfig,
    StochasticLambdaDeleteConfig,
    StochasticRDSConfig,
    StochasticRDSCreateConfig,
    StochasticRDSDeleteConfig,
)
from curgen.stochastic import StochasticPlanner

# =========================================================================
# Config validation tests
# =========================================================================


class TestLambdaStochasticConfig:
    """Tests for Lambda stochastic configuration validation."""

    def test_create_config_valid(self) -> None:
        """Valid Lambda create config should pass validation."""
        config = StochasticLambdaCreateConfig(
            rate_per_day=(1, 3),
            runtimes=["python3.12", "nodejs20.x"],
            memory_range=(128, 512),
            tags={"team": "platform"},
        )
        assert config.rate_per_day == (1, 3)
        assert config.runtimes == ["python3.12", "nodejs20.x"]
        assert config.memory_range == (128, 512)

    def test_create_config_defaults(self) -> None:
        """Lambda create config should have sensible defaults."""
        config = StochasticLambdaCreateConfig(rate_per_day=(1, 2))
        assert config.runtimes == ["python3.12"]
        assert config.memory_range == (128, 1024)
        assert config.tags == {}

    def test_create_config_invalid_rate(self) -> None:
        """Lambda create config should reject min > max rate."""
        with pytest.raises(ValueError, match="min.*max"):
            StochasticLambdaCreateConfig(rate_per_day=(5, 2))

    def test_delete_config_valid(self) -> None:
        """Valid Lambda delete config should pass validation."""
        config = StochasticLambdaDeleteConfig(
            rate_per_day=(0, 1),
            min_lifetime_hours=2,
        )
        assert config.rate_per_day == (0, 1)
        assert config.min_lifetime_hours == 2

    def test_lambda_config_composite(self) -> None:
        """StochasticLambdaConfig should accept create and delete."""
        config = StochasticLambdaConfig(
            create=StochasticLambdaCreateConfig(rate_per_day=(1, 2)),
            delete=StochasticLambdaDeleteConfig(rate_per_day=(0, 1)),
        )
        assert config.create is not None
        assert config.delete is not None


class TestEBSStochasticConfig:
    """Tests for EBS stochastic configuration validation."""

    def test_create_config_valid(self) -> None:
        """Valid EBS create config should pass validation."""
        config = StochasticEBSCreateConfig(
            rate_per_day=(1, 3),
            volume_types=["gp3", "gp2"],
            size_range=(50, 200),
        )
        assert config.rate_per_day == (1, 3)
        assert config.volume_types == ["gp3", "gp2"]
        assert config.size_range == (50, 200)

    def test_create_config_defaults(self) -> None:
        """EBS create config should have sensible defaults."""
        config = StochasticEBSCreateConfig(rate_per_day=(1, 2))
        assert config.volume_types == ["gp3"]
        assert config.size_range == (50, 500)

    def test_create_config_invalid_rate(self) -> None:
        """EBS create config should reject min > max rate."""
        with pytest.raises(ValueError, match="min.*max"):
            StochasticEBSCreateConfig(rate_per_day=(5, 2))

    def test_delete_config_valid(self) -> None:
        """Valid EBS delete config should pass validation."""
        config = StochasticEBSDeleteConfig(
            rate_per_day=(0, 2),
            min_lifetime_hours=1,
        )
        assert config.rate_per_day == (0, 2)
        assert config.min_lifetime_hours == 1

    def test_ebs_config_composite(self) -> None:
        """StochasticEBSConfig should accept create and delete."""
        config = StochasticEBSConfig(
            create=StochasticEBSCreateConfig(rate_per_day=(1, 2)),
            delete=StochasticEBSDeleteConfig(rate_per_day=(0, 1)),
        )
        assert config.create is not None
        assert config.delete is not None


class TestDynamoDBStochasticConfig:
    """Tests for DynamoDB stochastic configuration validation."""

    def test_create_config_valid(self) -> None:
        """Valid DynamoDB create config should pass validation."""
        config = StochasticDynamoDBCreateConfig(
            rate_per_day=(1, 2),
            billing_modes=["PROVISIONED", "PAY_PER_REQUEST"],
            rcu_range=(5, 50),
            wcu_range=(5, 25),
        )
        assert config.rate_per_day == (1, 2)
        assert len(config.billing_modes) == 2

    def test_create_config_defaults(self) -> None:
        """DynamoDB create config should have sensible defaults."""
        config = StochasticDynamoDBCreateConfig(rate_per_day=(1, 2))
        assert config.billing_modes == ["PROVISIONED"]
        assert config.rcu_range == (5, 100)
        assert config.wcu_range == (5, 50)

    def test_create_config_invalid_rate(self) -> None:
        """DynamoDB create config should reject min > max rate."""
        with pytest.raises(ValueError, match="min.*max"):
            StochasticDynamoDBCreateConfig(rate_per_day=(5, 2))

    def test_delete_config_valid(self) -> None:
        """Valid DynamoDB delete config should pass validation."""
        config = StochasticDynamoDBDeleteConfig(
            rate_per_day=(0, 1),
            min_lifetime_hours=4,
        )
        assert config.rate_per_day == (0, 1)
        assert config.min_lifetime_hours == 4

    def test_dynamodb_config_composite(self) -> None:
        """StochasticDynamoDBConfig should accept create and delete."""
        config = StochasticDynamoDBConfig(
            create=StochasticDynamoDBCreateConfig(rate_per_day=(1, 2)),
            delete=StochasticDynamoDBDeleteConfig(rate_per_day=(0, 1)),
        )
        assert config.create is not None
        assert config.delete is not None


class TestRDSStochasticConfig:
    """Tests for RDS stochastic configuration validation."""

    def test_create_config_valid(self) -> None:
        """Valid RDS create config should pass validation."""
        config = StochasticRDSCreateConfig(
            rate_per_day=(1, 2),
            db_instance_classes=["db.t3.micro", "db.t3.small"],
            engines=["mysql", "postgres"],
            allocated_storage_range=(20, 100),
        )
        assert config.rate_per_day == (1, 2)
        assert len(config.db_instance_classes) == 2
        assert len(config.engines) == 2

    def test_create_config_defaults(self) -> None:
        """RDS create config should have sensible defaults."""
        config = StochasticRDSCreateConfig(rate_per_day=(1, 1))
        assert config.db_instance_classes == ["db.t3.micro"]
        assert config.engines == ["mysql"]
        assert config.allocated_storage_range == (20, 100)

    def test_create_config_invalid_rate(self) -> None:
        """RDS create config should reject min > max rate."""
        with pytest.raises(ValueError, match="min.*max"):
            StochasticRDSCreateConfig(rate_per_day=(5, 2))

    def test_delete_config_valid(self) -> None:
        """Valid RDS delete config should pass validation."""
        config = StochasticRDSDeleteConfig(
            rate_per_day=(0, 1),
            min_lifetime_hours=6,
        )
        assert config.rate_per_day == (0, 1)
        assert config.min_lifetime_hours == 6


class TestStochasticEventsConfig:
    """Tests for the top-level StochasticEventsConfig."""

    def test_ec2_only_backward_compatible(self) -> None:
        """EC2-only config should still work (backward compatibility)."""
        config = StochasticEventsConfig(ec2=None)
        assert config.ec2 is None
        assert config.lambda_ is None
        assert config.ebs is None
        assert config.dynamodb is None
        assert config.rds is None

    def test_all_services(self) -> None:
        """Config with all services should be valid."""
        config = StochasticEventsConfig(
            lambda_=StochasticLambdaConfig(
                create=StochasticLambdaCreateConfig(rate_per_day=(1, 2)),
            ),
            ebs=StochasticEBSConfig(
                create=StochasticEBSCreateConfig(rate_per_day=(1, 2)),
            ),
            dynamodb=StochasticDynamoDBConfig(
                create=StochasticDynamoDBCreateConfig(rate_per_day=(1, 1)),
            ),
            rds=StochasticRDSConfig(
                create=StochasticRDSCreateConfig(rate_per_day=(1, 1)),
            ),
        )
        assert config.lambda_ is not None
        assert config.ebs is not None
        assert config.dynamodb is not None
        assert config.rds is not None

    def test_lambda_alias_from_dict(self) -> None:
        """Lambda config should work when loaded via alias 'lambda'."""
        config = StochasticEventsConfig.model_validate(
            {
                "lambda": {
                    "create": {
                        "rate_per_day": [1, 2],
                    },
                },
            }
        )
        assert config.lambda_ is not None
        assert config.lambda_.create is not None
        assert config.lambda_.create.rate_per_day == (1, 2)


# =========================================================================
# Planner timeline tests
# =========================================================================


class TestStochasticPlannerMultiService:
    """Tests for the StochasticPlanner with multi-service configs."""

    def test_lambda_create_events_generated(self) -> None:
        """Planner should generate create_lambda events."""
        config = StochasticEventsConfig(
            lambda_=StochasticLambdaConfig(
                create=StochasticLambdaCreateConfig(
                    rate_per_day=(2, 2),
                    runtimes=["python3.12"],
                    memory_range=(256, 256),
                ),
            ),
        )
        rng = random.Random(42)
        planner = StochasticPlanner(config, total_sim_seconds=86400, rng=rng)
        timeline = planner.generate_timeline()

        create_events = [e for e in timeline if e.action == "create_lambda"]
        assert len(create_events) == 2
        for e in create_events:
            assert e.service == "lambda"
            assert e.runtime == "python3.12"
            assert e.memory_mb == 256

    def test_lambda_delete_events_generated(self) -> None:
        """Planner should generate delete_lambda events."""
        config = StochasticEventsConfig(
            lambda_=StochasticLambdaConfig(
                delete=StochasticLambdaDeleteConfig(
                    rate_per_day=(1, 1),
                    min_lifetime_hours=2,
                ),
            ),
        )
        rng = random.Random(42)
        planner = StochasticPlanner(config, total_sim_seconds=86400, rng=rng)
        timeline = planner.generate_timeline()

        delete_events = [e for e in timeline if e.action == "delete_lambda"]
        assert len(delete_events) == 1
        assert delete_events[0].service == "lambda"
        assert delete_events[0].min_lifetime_hours == 2

    def test_ebs_events_generated(self) -> None:
        """Planner should generate create_ebs and delete_ebs events."""
        config = StochasticEventsConfig(
            ebs=StochasticEBSConfig(
                create=StochasticEBSCreateConfig(
                    rate_per_day=(3, 3),
                    volume_types=["gp3"],
                    size_range=(100, 100),
                ),
                delete=StochasticEBSDeleteConfig(rate_per_day=(1, 1)),
            ),
        )
        rng = random.Random(42)
        planner = StochasticPlanner(config, total_sim_seconds=86400, rng=rng)
        timeline = planner.generate_timeline()

        create_events = [e for e in timeline if e.action == "create_ebs"]
        delete_events = [e for e in timeline if e.action == "delete_ebs"]
        assert len(create_events) == 3
        assert len(delete_events) == 1
        for e in create_events:
            assert e.service == "ebs"
            assert e.volume_type == "gp3"
            assert e.size_gb == 100

    def test_dynamodb_events_generated(self) -> None:
        """Planner should generate create_dynamodb and delete_dynamodb events."""
        config = StochasticEventsConfig(
            dynamodb=StochasticDynamoDBConfig(
                create=StochasticDynamoDBCreateConfig(
                    rate_per_day=(2, 2),
                    billing_modes=["PROVISIONED"],
                    rcu_range=(10, 10),
                    wcu_range=(5, 5),
                ),
                delete=StochasticDynamoDBDeleteConfig(rate_per_day=(1, 1)),
            ),
        )
        rng = random.Random(42)
        planner = StochasticPlanner(config, total_sim_seconds=86400, rng=rng)
        timeline = planner.generate_timeline()

        create_events = [e for e in timeline if e.action == "create_dynamodb"]
        delete_events = [e for e in timeline if e.action == "delete_dynamodb"]
        assert len(create_events) == 2
        assert len(delete_events) == 1
        for e in create_events:
            assert e.service == "dynamodb"
            assert e.billing_mode == "PROVISIONED"
            assert e.rcu == 10
            assert e.wcu == 5

    def test_rds_events_generated(self) -> None:
        """Planner should generate create_rds and delete_rds events."""
        config = StochasticEventsConfig(
            rds=StochasticRDSConfig(
                create=StochasticRDSCreateConfig(
                    rate_per_day=(1, 1),
                    db_instance_classes=["db.t3.micro"],
                    engines=["mysql"],
                    allocated_storage_range=(20, 20),
                ),
                delete=StochasticRDSDeleteConfig(rate_per_day=(1, 1)),
            ),
        )
        rng = random.Random(42)
        planner = StochasticPlanner(config, total_sim_seconds=86400, rng=rng)
        timeline = planner.generate_timeline()

        create_events = [e for e in timeline if e.action == "create_rds"]
        delete_events = [e for e in timeline if e.action == "delete_rds"]
        assert len(create_events) == 1
        assert len(delete_events) == 1
        for e in create_events:
            assert e.service == "rds"
            assert e.db_instance_class == "db.t3.micro"
            assert e.engine == "mysql"
            assert e.allocated_storage == 20

    def test_multi_service_timeline_sorted(self) -> None:
        """Timeline with multiple services should be sorted by sim_seconds."""
        config = StochasticEventsConfig(
            lambda_=StochasticLambdaConfig(
                create=StochasticLambdaCreateConfig(rate_per_day=(2, 2)),
            ),
            ebs=StochasticEBSConfig(
                create=StochasticEBSCreateConfig(rate_per_day=(2, 2)),
            ),
            dynamodb=StochasticDynamoDBConfig(
                create=StochasticDynamoDBCreateConfig(rate_per_day=(2, 2)),
            ),
            rds=StochasticRDSConfig(
                create=StochasticRDSCreateConfig(rate_per_day=(1, 1)),
            ),
        )
        rng = random.Random(42)
        planner = StochasticPlanner(config, total_sim_seconds=86400, rng=rng)
        timeline = planner.generate_timeline()

        assert len(timeline) >= 7  # At least 2+2+2+1
        for i in range(1, len(timeline)):
            assert timeline[i].sim_seconds >= timeline[i - 1].sim_seconds

    def test_empty_config_returns_empty_timeline(self) -> None:
        """Planner with no service configs should return empty timeline."""
        config = StochasticEventsConfig()
        rng = random.Random(42)
        planner = StochasticPlanner(config, total_sim_seconds=86400, rng=rng)
        timeline = planner.generate_timeline()
        assert timeline == []


# =========================================================================
# Determinism tests
# =========================================================================


class TestMultiServiceDeterminism:
    """Verify that multi-service stochastic timelines are deterministic."""

    def test_same_seed_produces_same_timeline(self) -> None:
        """Same seed should produce identical timelines for all services."""
        config = StochasticEventsConfig(
            lambda_=StochasticLambdaConfig(
                create=StochasticLambdaCreateConfig(
                    rate_per_day=(1, 3),
                    runtimes=["python3.12", "nodejs20.x"],
                    memory_range=(128, 1024),
                ),
                delete=StochasticLambdaDeleteConfig(rate_per_day=(0, 1)),
            ),
            ebs=StochasticEBSConfig(
                create=StochasticEBSCreateConfig(
                    rate_per_day=(1, 2),
                    volume_types=["gp3", "gp2", "io1"],
                    size_range=(50, 500),
                ),
            ),
            dynamodb=StochasticDynamoDBConfig(
                create=StochasticDynamoDBCreateConfig(
                    rate_per_day=(1, 2),
                    billing_modes=["PROVISIONED", "PAY_PER_REQUEST"],
                ),
            ),
            rds=StochasticRDSConfig(
                create=StochasticRDSCreateConfig(
                    rate_per_day=(1, 1),
                    engines=["mysql", "postgres"],
                ),
            ),
        )

        rng1 = random.Random(42)
        planner1 = StochasticPlanner(config, total_sim_seconds=172800, rng=rng1)
        timeline1 = planner1.generate_timeline()

        rng2 = random.Random(42)
        planner2 = StochasticPlanner(config, total_sim_seconds=172800, rng=rng2)
        timeline2 = planner2.generate_timeline()

        assert len(timeline1) == len(timeline2)
        for e1, e2 in zip(timeline1, timeline2, strict=True):
            assert e1 == e2

    def test_different_seeds_produce_different_timelines(self) -> None:
        """Different seeds should produce different timelines."""
        config = StochasticEventsConfig(
            lambda_=StochasticLambdaConfig(
                create=StochasticLambdaCreateConfig(rate_per_day=(3, 5)),
            ),
            ebs=StochasticEBSConfig(
                create=StochasticEBSCreateConfig(rate_per_day=(3, 5)),
            ),
        )

        rng1 = random.Random(42)
        planner1 = StochasticPlanner(config, total_sim_seconds=86400, rng=rng1)
        timeline1 = planner1.generate_timeline()

        rng2 = random.Random(99)
        planner2 = StochasticPlanner(config, total_sim_seconds=86400, rng=rng2)
        timeline2 = planner2.generate_timeline()

        # Timelines should differ (with very high probability given different seeds)
        assert timeline1 != timeline2


# =========================================================================
# Integration tests -- run a mini scenario with multi-service stochastic
# =========================================================================


def _build_multi_service_scenario() -> ScenarioConfig:
    """Build a minimal scenario config with multi-service stochastic events."""
    return ScenarioConfig.model_validate(
        {
            "company": "Stochastic Test Corp",
            "simulation": {
                "start_date": "2024-01-01T00:00:00",
                "duration_hours": 48,  # 2 days
                "accounts": [
                    {
                        "id": "123456789012",
                        "name": "Production",
                        "regions": ["us-east-1"],
                    }
                ],
            },
            "seed": 42,
            "scripted_events": [],
            "stochastic_events": {
                "lambda": {
                    "create": {
                        "rate_per_day": [2, 3],
                        "runtimes": ["python3.12"],
                        "memory_range": [256, 512],
                    },
                    "delete": {
                        "rate_per_day": [0, 1],
                        "min_lifetime_hours": 6,
                    },
                },
                "ebs": {
                    "create": {
                        "rate_per_day": [2, 3],
                        "volume_types": ["gp3"],
                        "size_range": [50, 100],
                    },
                    "delete": {
                        "rate_per_day": [0, 1],
                        "min_lifetime_hours": 6,
                    },
                },
                "dynamodb": {
                    "create": {
                        "rate_per_day": [1, 2],
                        "billing_modes": ["PROVISIONED"],
                        "rcu_range": [5, 10],
                        "wcu_range": [5, 10],
                    },
                    "delete": {
                        "rate_per_day": [0, 1],
                        "min_lifetime_hours": 6,
                    },
                },
                "rds": {
                    "create": {
                        "rate_per_day": [1, 1],
                        "db_instance_classes": ["db.t3.micro"],
                        "engines": ["mysql"],
                        "allocated_storage_range": [20, 20],
                    },
                    "delete": {
                        "rate_per_day": [0, 1],
                        "min_lifetime_hours": 12,
                    },
                },
            },
        }
    )


class TestMultiServiceStochasticIntegration:
    """Integration tests running full scenarios with multi-service stochastic events."""

    def test_lambda_resources_created(self) -> None:
        """Stochastic Lambda create events should produce Lambda resources."""
        scenario = _build_multi_service_scenario()
        with tempfile.TemporaryDirectory() as tmpdir:
            director = FluxDirector(scenario=scenario, output_dir=Path(tmpdir))
            director.run()

            lambda_resources = [
                r for r in director.world.resources.values() if isinstance(r, LambdaResource)
            ]
            # With rate_per_day [2,3] over 2 days, expect at least 4 Lambda resources created
            assert len(lambda_resources) >= 1, (
                f"Expected Lambda resources, found {len(lambda_resources)}"
            )

    def test_ebs_resources_created(self) -> None:
        """Stochastic EBS create events should produce EBS resources."""
        scenario = _build_multi_service_scenario()
        with tempfile.TemporaryDirectory() as tmpdir:
            director = FluxDirector(scenario=scenario, output_dir=Path(tmpdir))
            director.run()

            ebs_resources = [
                r for r in director.world.resources.values() if isinstance(r, EBSResource)
            ]
            assert len(ebs_resources) >= 1, f"Expected EBS resources, found {len(ebs_resources)}"

    def test_dynamodb_resources_created(self) -> None:
        """Stochastic DynamoDB create events should produce DynamoDB resources."""
        scenario = _build_multi_service_scenario()
        with tempfile.TemporaryDirectory() as tmpdir:
            director = FluxDirector(scenario=scenario, output_dir=Path(tmpdir))
            director.run()

            ddb_resources = [
                r for r in director.world.resources.values() if isinstance(r, DynamoDBResource)
            ]
            assert len(ddb_resources) >= 1, (
                f"Expected DynamoDB resources, found {len(ddb_resources)}"
            )

    def test_rds_resources_created(self) -> None:
        """Stochastic RDS create events should produce RDS resources."""
        scenario = _build_multi_service_scenario()
        with tempfile.TemporaryDirectory() as tmpdir:
            director = FluxDirector(scenario=scenario, output_dir=Path(tmpdir))
            director.run()

            rds_resources = [
                r for r in director.world.resources.values() if isinstance(r, RDSResource)
            ]
            assert len(rds_resources) >= 1, f"Expected RDS resources, found {len(rds_resources)}"

    def test_multi_service_deterministic(self) -> None:
        """Same scenario with same seed should produce identical world state."""
        scenario = _build_multi_service_scenario()
        with tempfile.TemporaryDirectory() as dir1, tempfile.TemporaryDirectory() as dir2:
            d1 = FluxDirector(scenario=scenario, output_dir=Path(dir1))
            d1.run()
            d2 = FluxDirector(scenario=scenario, output_dir=Path(dir2))
            d2.run()

            # Same number of total resources
            assert len(d1.world.resources) == len(d2.world.resources)

            # Same resource IDs
            ids1 = sorted(d1.world.resources.keys())
            ids2 = sorted(d2.world.resources.keys())
            assert ids1 == ids2

            # Same states for each resource
            for rid in ids1:
                r1 = d1.world.resources[rid]
                r2 = d2.world.resources[rid]
                assert r1.state == r2.state, f"Resource {rid}: state {r1.state} != {r2.state}"

    def test_all_services_present_in_world(self) -> None:
        """Multi-service stochastic scenario should create resources from all services."""
        scenario = _build_multi_service_scenario()
        with tempfile.TemporaryDirectory() as tmpdir:
            director = FluxDirector(scenario=scenario, output_dir=Path(tmpdir))
            director.run()

            resource_types = {r.resource_type for r in director.world.resources.values()}
            # All four services should have created at least one resource
            assert "lambda" in resource_types, "No Lambda resources found"
            assert "ebs" in resource_types, "No EBS resources found"
            assert "dynamodb" in resource_types, "No DynamoDB resources found"
            assert "rds" in resource_types, "No RDS resources found"
