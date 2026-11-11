"""Tests for baseline resource schema validation."""

import pytest
from pydantic import ValidationError

from curgen.scenario import BaselineConfig, BaselineResource, WastePattern


class TestBaselineResource:
    def test_minimal_ec2(self):
        r = BaselineResource(service="ec2", instance_type="t3.micro")
        assert r.service == "ec2"
        assert r.count == 1
        assert r.age_days == 0
        assert r.state == "running"

    def test_full_ec2(self):
        r = BaselineResource(
            service="ec2",
            count=10,
            instance_type="m5.large",
            age_days=180,
            state="running",
            tags={"team": "platform", "env": "prod"},
        )
        assert r.count == 10
        assert r.age_days == 180

    def test_ebs_resource(self):
        r = BaselineResource(
            service="ebs",
            count=5,
            volume_type="gp3",
            size_gb=100,
            state="available",
            age_days=90,
        )
        assert r.volume_type == "gp3"

    def test_rds_resource(self):
        r = BaselineResource(
            service="rds",
            db_instance_class="db.r5.xlarge",
            engine="postgres",
            multi_az=True,
            state="available",
            age_days=365,
        )
        assert r.multi_az is True

    def test_lambda_resource(self):
        r = BaselineResource(
            service="lambda",
            runtime="python3.12",
            memory_mb=256,
            count=50,
            state="active",
        )
        assert r.memory_mb == 256

    def test_dynamodb_resource(self):
        r = BaselineResource(
            service="dynamodb",
            billing_mode="PROVISIONED",
            read_capacity_units=100,
            write_capacity_units=50,
            state="active",
        )
        assert r.billing_mode == "PROVISIONED"

    def test_invalid_service_rejected(self):
        with pytest.raises(ValidationError, match="Invalid service"):
            BaselineResource(service="nonexistent")

    def test_not_yet_baseline_service_gets_specific_message(self):
        """A real, implemented AWS service that just has no baseline
        implementation yet gets a more specific message than a bare
        'invalid service', pointing at scripted_events as the alternative."""
        with pytest.raises(
            ValidationError, match="not yet supported as a baseline resource"
        ) as excinfo:
            BaselineResource(service="eks")
        assert "scripted_events" in str(excinfo.value)

    def test_count_must_be_positive(self):
        with pytest.raises(ValidationError):
            BaselineResource(service="ec2", count=0)

    def test_age_days_non_negative(self):
        with pytest.raises(ValidationError):
            BaselineResource(service="ec2", age_days=-1)


class TestWastePattern:
    def test_stopped_instances(self):
        w = WastePattern(
            type="stopped_instances",
            count=8,
            instance_type="m5.large",
            age_days=90,
        )
        assert w.type == "stopped_instances"
        assert w.count == 8

    def test_unattached_ebs(self):
        w = WastePattern(
            type="unattached_ebs",
            count=12,
            volume_type="gp3",
            size_gb=500,
            age_days=60,
        )
        assert w.volume_type == "gp3"

    def test_unused_alb(self):
        w = WastePattern(type="unused_alb", count=3, age_days=45)
        assert w.count == 3

    def test_invalid_waste_type_rejected(self):
        with pytest.raises(ValidationError, match="Invalid waste type"):
            WastePattern(type="invalid_waste")

    def test_untagged_resources_rejected(self):
        """untagged_resources was accepted here but never implemented in the
        director's `_create_single_waste_resource` dispatcher (it fell into
        the `else: logger.warning(...)` branch and silently produced
        nothing). Removed until it has a real implementation."""
        with pytest.raises(ValidationError, match="Invalid waste type"):
            WastePattern(type="untagged_resources")

    def test_old_snapshots_rejected(self):
        """Same as `untagged_resources` -- accepted but never implemented."""
        with pytest.raises(ValidationError, match="Invalid waste type"):
            WastePattern(type="old_snapshots")

    def test_empty_tags_default(self):
        w = WastePattern(type="stopped_instances")
        assert w.tags == {}


class TestBaselineConfig:
    def test_empty_baseline(self):
        b = BaselineConfig()
        assert b.resources == []
        assert b.waste == []

    def test_full_baseline(self):
        b = BaselineConfig(
            resources=[
                BaselineResource(service="ec2", count=10, instance_type="t3.large"),
                BaselineResource(service="rds", db_instance_class="db.r5.large", engine="postgres"),
            ],
            waste=[
                WastePattern(type="stopped_instances", count=5),
            ],
        )
        assert len(b.resources) == 2
        assert len(b.waste) == 1


class TestScenarioConfigWithBaseline:
    def test_scenario_accepts_baseline(self):
        """Verify ScenarioConfig accepts the baseline field."""
        from curgen.scenario import ScenarioConfig

        config = ScenarioConfig(
            company="Test",
            seed=42,
            simulation={
                "start_date": "2024-01-01T00:00:00",
                "duration_hours": 24,
                "accounts": [{"id": "123456789012", "name": "test", "regions": ["us-east-1"]}],
            },
            baseline={
                "resources": [
                    {"service": "ec2", "count": 5, "instance_type": "t3.micro", "age_days": 30},
                ],
                "waste": [
                    {"type": "stopped_instances", "count": 3, "instance_type": "m5.large"},
                ],
            },
        )
        assert config.baseline is not None
        assert len(config.baseline.resources) == 1
        assert len(config.baseline.waste) == 1

    def test_scenario_without_baseline(self):
        """Verify ScenarioConfig works without baseline (backward compatible)."""
        from curgen.scenario import ScenarioConfig

        config = ScenarioConfig(
            company="Test",
            seed=42,
            simulation={
                "start_date": "2024-01-01T00:00:00",
                "duration_hours": 24,
                "accounts": [{"id": "123456789012", "name": "test", "regions": ["us-east-1"]}],
            },
        )
        assert config.baseline is None


class TestBaselineConfigRejectsUnknownKeys:
    def test_misspelled_key_is_rejected(self):
        """A typo under ``baseline:`` fails at load instead of silently dropping resources."""
        with pytest.raises(ValidationError, match="resource"):
            BaselineConfig(resource=[{"service": "ec2", "count": 1}])

    def test_known_keys_still_load(self):
        config = BaselineConfig(resources=[{"service": "ec2", "count": 1}], waste=[])
        assert len(config.resources) == 1
