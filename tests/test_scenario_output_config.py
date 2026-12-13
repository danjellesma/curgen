"""Tests for scenario output configuration."""

from datetime import datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from curgen.scenario import (
    AccountConfig,
    CUROutputConfig,
    OutputConfig,
    ScenarioConfig,
    SimulationConfig,
    load_scenario,
    normalize_focus_versions,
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


class TestFocusVersionConfig:
    """FOCUS output versions are validated, deduplicated and canonically ordered."""

    def test_defaults_to_latest(self) -> None:
        """No explicit versions means the latest supported version."""
        assert OutputConfig().focus_versions == ["1.5"]

    def test_unknown_version_rejected(self) -> None:
        """An unsupported version fails at load time and names the supported set."""
        with pytest.raises(ValidationError, match="supported: 1.4, 1.5"):
            OutputConfig(focus_versions=["1.3"])

    def test_empty_list_rejected(self) -> None:
        """An empty list is not a valid request: no version would be written."""
        with pytest.raises(ValidationError, match="at least one FOCUS version"):
            OutputConfig(focus_versions=[])

    def test_duplicates_removed_and_order_canonicalised(self) -> None:
        """Duplicates collapse and 1.4 comes before 1.5 regardless of input order."""
        config = OutputConfig(focus_versions=["1.5", "1.4", "1.5"])
        assert config.focus_versions == ["1.4", "1.5"]

    def test_normalizer_is_reusable_after_assignment(self) -> None:
        """The module-level helper applies the same rules to CLI overrides."""
        assert normalize_focus_versions(["1.5", "1.4", "1.4"]) == ["1.4", "1.5"]
        with pytest.raises(ValueError, match="supported: 1.4, 1.5"):
            normalize_focus_versions(["1.6"])
        with pytest.raises(ValueError, match="at least one FOCUS version"):
            normalize_focus_versions([])

    def test_focus_versions_are_ignored_unless_focus_is_enabled(self) -> None:
        """A list without focus_enabled does not turn FOCUS output on."""
        config = OutputConfig(focus_versions=["1.4"])
        assert config.focus_enabled is False


class TestFocusGranularityConfig:
    """FOCUS row granularity defaults to hourly and accepts daily."""

    def test_defaults_to_hourly(self) -> None:
        assert OutputConfig().focus_granularity == "hourly"

    def test_daily_is_accepted(self) -> None:
        assert OutputConfig(focus_granularity="daily").focus_granularity == "daily"

    def test_unknown_granularity_is_rejected(self) -> None:
        with pytest.raises(ValidationError, match="focus_granularity"):
            OutputConfig(focus_granularity="weekly")  # type: ignore[arg-type]

    def test_granularity_is_ignored_unless_focus_is_enabled(self) -> None:
        """Setting a granularity alone does not turn FOCUS output on."""
        config = OutputConfig(focus_granularity="daily")
        assert config.focus_enabled is False

    def test_granularity_is_independent_of_cur_aggregation(self) -> None:
        """Daily FOCUS never changes how CUR renders."""
        config = OutputConfig(focus_granularity="daily")
        assert config.cur.aggregation_enabled is False


class TestSplitCostAllocationConfig:
    """CUR split cost allocation rows are opt-in and off by default."""

    def test_defaults_to_off(self) -> None:
        assert OutputConfig().split_cost_allocation is False

    def test_can_be_enabled(self) -> None:
        assert OutputConfig(split_cost_allocation=True).split_cost_allocation is True

    def test_is_independent_of_focus(self) -> None:
        """Enabling split cost allocation emits no FOCUS output."""
        config = OutputConfig(split_cost_allocation=True)
        assert config.focus_enabled is False
        assert config.cur.aggregation_enabled is False


class TestCUROutputConfig:
    """Test CUR-specific output configuration."""

    def test_default_values(self) -> None:
        """CUROutputConfig should have sensible defaults."""
        config = CUROutputConfig()

        assert config.compression == "zstd"
        assert config.aggregation_enabled is False  # full hourly detail
        assert config.hourly_window_days == 7

    def test_compression_defaults_to_zstd(self) -> None:
        """The benchmark-chosen codec stays the default."""
        assert CUROutputConfig().compression == "zstd"

    def test_compression_accepts_snappy(self) -> None:
        """Any codec the Parquet writer knows is accepted from the scenario."""
        assert CUROutputConfig(compression="snappy").compression == "snappy"

    def test_unknown_compression_is_rejected(self) -> None:
        """An unknown codec fails validation instead of reaching the writer."""
        with pytest.raises(ValueError, match="compression"):
            CUROutputConfig(compression="lzo")  # type: ignore[arg-type]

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
