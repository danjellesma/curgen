"""Tests for scenario output configuration."""

from datetime import datetime
from pathlib import Path

import pytest

from curgen.scenario import (
    AccountConfig,
    CUROutputConfig,
    OutputConfig,
    ScenarioConfig,
    SimulationConfig,
    load_scenario,
)


class TestOutputConfig:
    """Test output configuration parsing."""

    def test_default_output_config(self) -> None:
        """Missing output config should use defaults."""
        scenario = ScenarioConfig(
            company="Test Corp",
            seed=42,
            simulation=SimulationConfig(
                start_date=datetime(2024, 1, 1, 0, 0, 0),
                duration_hours=72,
                accounts=[AccountConfig(id="123456789012", name="Test", regions=["us-east-1"])],
            ),
        )

        assert scenario.output is not None
        assert scenario.output.cur.aggregation_enabled is False  # full hourly detail
        assert scenario.output.cur.hourly_window_days == 7
        # Ground truth is on by default; a CUR-only run opts out explicitly.
        assert scenario.output.ground_truth_enabled is True

    def test_ground_truth_can_be_disabled(self) -> None:
        """output.ground_truth_enabled=false should be honoured."""
        scenario = ScenarioConfig(
            company="Test Corp",
            seed=42,
            simulation=SimulationConfig(
                start_date=datetime(2024, 1, 1, 0, 0, 0),
                duration_hours=72,
                accounts=[AccountConfig(id="123456789012", name="Test", regions=["us-east-1"])],
            ),
            output=OutputConfig(ground_truth_enabled=False),
        )

        assert scenario.output.ground_truth_enabled is False

    def test_ground_truth_parsed_from_yaml(self, tmp_path: Path) -> None:
        """A scenario YAML with ground_truth_enabled: false should load."""
        scenario_path = tmp_path / "cur_only.yaml"
        scenario_path.write_text(
            "company: Test Corp\n"
            "seed: 42\n"
            "simulation:\n"
            "  start_date: '2024-01-01T00:00:00'\n"
            "  duration_hours: 24\n"
            "  accounts:\n"
            "    - id: '123456789012'\n"
            "      name: Test\n"
            "      regions: ['us-east-1']\n"
            "output:\n"
            "  ground_truth_enabled: false\n",
            encoding="utf-8",
        )

        scenario = load_scenario(str(scenario_path))

        assert scenario.output.ground_truth_enabled is False

    def test_custom_output_config(self) -> None:
        """Custom output config should override defaults."""
        scenario = ScenarioConfig(
            company="Test Corp",
            seed=42,
            simulation=SimulationConfig(
                start_date=datetime(2024, 1, 1, 0, 0, 0),
                duration_hours=72,
                accounts=[AccountConfig(id="123456789012", name="Test", regions=["us-east-1"])],
            ),
            output=OutputConfig(
                cur=CUROutputConfig(
                    aggregation_enabled=False,
                )
            ),
        )

        assert scenario.output.cur.aggregation_enabled is False


class TestCUROutputConfig:
    """Test CUR-specific output configuration."""

    def test_default_values(self) -> None:
        """CUROutputConfig should have sensible defaults."""
        config = CUROutputConfig()

        assert config.compression == "zstd"
        assert config.aggregation_enabled is False  # full hourly detail
        assert config.hourly_window_days == 7

    def test_hourly_window_days_validation(self) -> None:
        """hourly_window_days should be between 1 and 30."""
        # Valid values
        config = CUROutputConfig(hourly_window_days=1)
        assert config.hourly_window_days == 1

        config = CUROutputConfig(hourly_window_days=30)
        assert config.hourly_window_days == 30

        # Invalid values should raise
        with pytest.raises(ValueError):
            CUROutputConfig(hourly_window_days=0)

        with pytest.raises(ValueError):
            CUROutputConfig(hourly_window_days=31)


class TestOutputConfigComplete:
    """Test complete OutputConfig with all sub-configs."""

    def test_default_nested_configs(self) -> None:
        """OutputConfig should have default values for all nested configs."""
        config = OutputConfig()

        assert isinstance(config.cur, CUROutputConfig)

    def test_partial_override(self) -> None:
        """Partial config override should use defaults for unspecified fields."""
        config = OutputConfig(
            cur=CUROutputConfig(aggregation_enabled=True),
        )

        assert config.cur.aggregation_enabled is True
        # Unspecified sibling fields keep their defaults.
        assert config.ground_truth_enabled is True
