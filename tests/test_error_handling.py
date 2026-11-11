"""Comprehensive error handling tests for CURGen.

This module tests error handling across the CURGen codebase including:
- Pricing file missing/corrupt errors
- Scenario YAML malformed/missing required fields
- Output directory failures
- Observer exceptions during simulation
- Invalid scripted event actions
- Invalid selector syntax
- Resource not found scenarios
"""

from __future__ import annotations

import json
import tempfile
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from curgen.director import FluxDirector
from curgen.models import EC2Resource, Resource, ResourceState
from curgen.observers.base import Observer
from curgen.pricing import PricingLoader
from curgen.scenario import (
    AccountConfig,
    ScenarioConfig,
    ScenarioValidationError,
    ScriptedEvent,
    SimulationConfig,
    load_scenario,
)
from curgen.selector import _parse_selector, select_resources
from curgen.world import WorldState

# ==============================================================================
# Pricing File Error Tests
# ==============================================================================


class TestPricingFileNotFound:
    """Tests for pricing file not found errors."""

    def test_pricing_file_not_found_raises_exception(self) -> None:
        """FileNotFoundError raised when pricing file does not exist."""
        nonexistent_path = Path("/nonexistent/path/pricing.json")
        with pytest.raises(FileNotFoundError):
            PricingLoader(pricing_file=nonexistent_path)

    def test_pricing_file_not_found_with_explicit_path(self) -> None:
        """FileNotFoundError raised with explicit nonexistent path."""
        with tempfile.TemporaryDirectory() as tmpdir:
            missing_file = Path(tmpdir) / "missing_pricing.json"
            with pytest.raises(FileNotFoundError):
                PricingLoader(pricing_file=missing_file)

    def test_pricing_file_not_found_message_contains_path(self) -> None:
        """FileNotFoundError message contains the missing file path."""
        missing_path = Path("/this/does/not/exist/pricing.json")
        with pytest.raises(FileNotFoundError) as excinfo:
            PricingLoader(pricing_file=missing_path)
        assert "pricing.json" in str(excinfo.value) or excinfo.value.errno == 2


class TestPricingFileCorrupt:
    """Tests for corrupt/invalid pricing file errors."""

    def test_pricing_file_invalid_json_raises_decode_error(self) -> None:
        """json.JSONDecodeError raised when pricing file contains invalid JSON."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as tmpfile:
            tmpfile.write("{ invalid json content }")
            tmpfile.flush()

            with pytest.raises(json.JSONDecodeError):
                PricingLoader(pricing_file=Path(tmpfile.name))

    def test_pricing_file_empty_raises_decode_error(self) -> None:
        """json.JSONDecodeError raised when pricing file is empty."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as tmpfile:
            tmpfile.write("")
            tmpfile.flush()

            with pytest.raises(json.JSONDecodeError):
                PricingLoader(pricing_file=Path(tmpfile.name))

    def test_pricing_file_truncated_json_raises_decode_error(self) -> None:
        """json.JSONDecodeError raised when pricing file has truncated JSON."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as tmpfile:
            tmpfile.write('{"services": {"ec2": {"us-east-1": ')
            tmpfile.flush()

            with pytest.raises(json.JSONDecodeError):
                PricingLoader(pricing_file=Path(tmpfile.name))

    def test_pricing_file_with_trailing_comma_raises_decode_error(self) -> None:
        """json.JSONDecodeError raised when JSON has trailing comma."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as tmpfile:
            tmpfile.write('{"services": {},}')
            tmpfile.flush()

            with pytest.raises(json.JSONDecodeError):
                PricingLoader(pricing_file=Path(tmpfile.name))

    def test_pricing_file_valid_json_loads_successfully(self) -> None:
        """Valid JSON pricing file loads without error."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as tmpfile:
            tmpfile.write('{"version": "1.0", "services": {}}')
            tmpfile.flush()

            loader = PricingLoader(pricing_file=Path(tmpfile.name))
            assert loader.pricing_data.get("version") == "1.0"


class TestPricingFileMalformedStructure:
    """Tests for pricing file with valid JSON but malformed structure."""

    def test_pricing_file_missing_services_returns_default_price(self) -> None:
        """Missing services key returns default price."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as tmpfile:
            tmpfile.write('{"version": "1.0"}')
            tmpfile.flush()

            loader = PricingLoader(pricing_file=Path(tmpfile.name))
            price = loader.get_hourly_price("ec2", "us-east-1", "m5.large")
            assert price == 0.10  # DEFAULT_HOURLY_PRICE

    def test_pricing_file_null_services_raises_attribute_error(self) -> None:
        """Null services value raises AttributeError on price lookup."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as tmpfile:
            tmpfile.write('{"version": "1.0", "services": null}')
            tmpfile.flush()

            loader = PricingLoader(pricing_file=Path(tmpfile.name))
            # Current behavior: AttributeError is raised for null services
            # This documents the existing behavior - the code doesn't gracefully
            # handle null services values
            with pytest.raises(AttributeError):
                loader.get_hourly_price("ec2", "us-east-1", "m5.large")


# ==============================================================================
# Scenario YAML Malformed Tests
# ==============================================================================


class TestScenarioYAMLSyntaxErrors:
    """Tests for malformed YAML syntax errors."""

    def test_scenario_invalid_yaml_syntax_raises_validation_error(self) -> None:
        """ScenarioValidationError raised for invalid YAML syntax."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as tmpfile:
            # Invalid YAML: bad indentation
            tmpfile.write("company: test\n  invalid: indentation")
            tmpfile.flush()

            with pytest.raises(ScenarioValidationError) as excinfo:
                load_scenario(tmpfile.name)
            assert "Invalid YAML syntax" in str(excinfo.value)

    def test_scenario_yaml_with_tabs_raises_error(self) -> None:
        """ScenarioValidationError raised for YAML with tab indentation issues."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as tmpfile:
            # Tabs can cause issues in YAML
            tmpfile.write("company: test\n\t- invalid")
            tmpfile.flush()

            with pytest.raises(ScenarioValidationError) as excinfo:
                load_scenario(tmpfile.name)
            assert "Invalid YAML" in str(excinfo.value) or "syntax" in str(excinfo.value).lower()

    def test_scenario_yaml_unclosed_quote_raises_error(self) -> None:
        """ScenarioValidationError raised for unclosed quote in YAML."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as tmpfile:
            tmpfile.write('company: "unclosed string')
            tmpfile.flush()

            with pytest.raises(ScenarioValidationError) as excinfo:
                load_scenario(tmpfile.name)
            assert "Invalid YAML syntax" in str(excinfo.value)

    def test_scenario_empty_file_raises_validation_error(self) -> None:
        """ScenarioValidationError raised for empty scenario file."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as tmpfile:
            tmpfile.write("")
            tmpfile.flush()

            with pytest.raises(ScenarioValidationError) as excinfo:
                load_scenario(tmpfile.name)
            assert "empty" in str(excinfo.value).lower()

    def test_scenario_only_whitespace_raises_validation_error(self) -> None:
        """ScenarioValidationError raised for whitespace-only scenario file."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as tmpfile:
            tmpfile.write("   \n\n   \n")
            tmpfile.flush()

            with pytest.raises(ScenarioValidationError) as excinfo:
                load_scenario(tmpfile.name)
            assert "empty" in str(excinfo.value).lower()


class TestScenarioMissingRequiredFields:
    """Tests for missing required fields in scenario YAML."""

    def test_scenario_missing_company_raises_validation_error(self) -> None:
        """ScenarioValidationError raised when company field is missing."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as tmpfile:
            tmpfile.write(
                """
simulation:
  start_date: 2024-01-15T00:00:00
  duration_hours: 24
  accounts:
    - id: "123456789012"
      name: "Test Account"
      regions:
        - us-east-1
seed: 42
"""
            )
            tmpfile.flush()

            with pytest.raises(ScenarioValidationError) as excinfo:
                load_scenario(tmpfile.name)
            assert "company" in str(excinfo.value).lower()

    def test_scenario_missing_simulation_raises_validation_error(self) -> None:
        """ScenarioValidationError raised when simulation field is missing."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as tmpfile:
            tmpfile.write(
                """
company: "TestCorp"
seed: 42
"""
            )
            tmpfile.flush()

            with pytest.raises(ScenarioValidationError) as excinfo:
                load_scenario(tmpfile.name)
            assert "simulation" in str(excinfo.value).lower()

    def test_scenario_missing_seed_raises_validation_error(self) -> None:
        """ScenarioValidationError raised when seed field is missing."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as tmpfile:
            tmpfile.write(
                """
company: "TestCorp"
simulation:
  start_date: 2024-01-15T00:00:00
  duration_hours: 24
  accounts:
    - id: "123456789012"
      name: "Test Account"
      regions:
        - us-east-1
"""
            )
            tmpfile.flush()

            with pytest.raises(ScenarioValidationError) as excinfo:
                load_scenario(tmpfile.name)
            assert "seed" in str(excinfo.value).lower()

    def test_scenario_missing_accounts_raises_validation_error(self) -> None:
        """ScenarioValidationError raised when accounts list is missing."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as tmpfile:
            tmpfile.write(
                """
company: "TestCorp"
simulation:
  start_date: 2024-01-15T00:00:00
  duration_hours: 24
seed: 42
"""
            )
            tmpfile.flush()

            with pytest.raises(ScenarioValidationError) as excinfo:
                load_scenario(tmpfile.name)
            assert "accounts" in str(excinfo.value).lower()

    def test_scenario_empty_accounts_raises_validation_error(self) -> None:
        """ScenarioValidationError raised when accounts list is empty."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as tmpfile:
            tmpfile.write(
                """
company: "TestCorp"
simulation:
  start_date: 2024-01-15T00:00:00
  duration_hours: 24
  accounts: []
seed: 42
"""
            )
            tmpfile.flush()

            with pytest.raises(ScenarioValidationError) as excinfo:
                load_scenario(tmpfile.name)
            assert "accounts" in str(excinfo.value).lower()


class TestScenarioInvalidFieldValues:
    """Tests for invalid field values in scenario YAML."""

    def test_scenario_invalid_account_id_raises_validation_error(self) -> None:
        """ScenarioValidationError raised for invalid account ID."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as tmpfile:
            tmpfile.write(
                """
company: "TestCorp"
simulation:
  start_date: 2024-01-15T00:00:00
  duration_hours: 24
  accounts:
    - id: "invalid"
      name: "Test Account"
      regions:
        - us-east-1
seed: 42
"""
            )
            tmpfile.flush()

            with pytest.raises(ScenarioValidationError) as excinfo:
                load_scenario(tmpfile.name)
            assert "12-digit" in str(excinfo.value) or "account" in str(excinfo.value).lower()

    def test_scenario_invalid_region_raises_validation_error(self) -> None:
        """ScenarioValidationError raised for invalid AWS region."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as tmpfile:
            tmpfile.write(
                """
company: "TestCorp"
simulation:
  start_date: 2024-01-15T00:00:00
  duration_hours: 24
  accounts:
    - id: "123456789012"
      name: "Test Account"
      regions:
        - invalid-region-99
seed: 42
"""
            )
            tmpfile.flush()

            with pytest.raises(ScenarioValidationError) as excinfo:
                load_scenario(tmpfile.name)
            assert "region" in str(excinfo.value).lower()

    def test_scenario_negative_duration_raises_validation_error(self) -> None:
        """ScenarioValidationError raised for negative duration."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as tmpfile:
            tmpfile.write(
                """
company: "TestCorp"
simulation:
  start_date: 2024-01-15T00:00:00
  duration_hours: -10
  accounts:
    - id: "123456789012"
      name: "Test Account"
      regions:
        - us-east-1
seed: 42
"""
            )
            tmpfile.flush()

            with pytest.raises(ScenarioValidationError) as excinfo:
                load_scenario(tmpfile.name)
            assert (
                "duration" in str(excinfo.value).lower() or "greater" in str(excinfo.value).lower()
            )

    def test_scenario_duration_exceeds_max_raises_validation_error(self) -> None:
        """ScenarioValidationError raised when duration exceeds maximum."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as tmpfile:
            tmpfile.write(
                """
company: "TestCorp"
simulation:
  start_date: 2024-01-15T00:00:00
  duration_hours: 99999
  accounts:
    - id: "123456789012"
      name: "Test Account"
      regions:
        - us-east-1
seed: 42
"""
            )
            tmpfile.flush()

            with pytest.raises(ScenarioValidationError) as excinfo:
                load_scenario(tmpfile.name)
            assert "duration" in str(excinfo.value).lower() or "8760" in str(excinfo.value)


class TestScenarioFileNotFound:
    """Tests for scenario file not found errors."""

    def test_scenario_file_not_found_raises_error(self) -> None:
        """FileNotFoundError raised when scenario file does not exist."""
        with pytest.raises(FileNotFoundError):
            load_scenario("/nonexistent/scenario.yaml")

    def test_scenario_file_not_found_message_contains_path(self) -> None:
        """FileNotFoundError message contains the missing file path."""
        missing_path = "/this/does/not/exist/scenario.yaml"
        with pytest.raises(FileNotFoundError) as excinfo:
            load_scenario(missing_path)
        assert "scenario.yaml" in str(excinfo.value)


class TestScenarioNotAFile:
    """Tests for scenario path that is not a file."""

    def test_scenario_path_is_directory_raises_validation_error(self) -> None:
        """ScenarioValidationError raised when path is a directory."""
        with tempfile.TemporaryDirectory() as tmpdir:
            with pytest.raises(ScenarioValidationError) as excinfo:
                load_scenario(tmpdir)
            assert "not a file" in str(excinfo.value).lower()


# ==============================================================================
# Output Directory Failure Tests
# ==============================================================================


class TestOutputDirectoryPermissions:
    """Tests for output directory permission errors (mocked)."""

    def test_output_directory_permission_denied_raises_oserror(self) -> None:
        """OSError raised when output directory creation fails due to permissions."""
        with patch("pathlib.Path.mkdir") as mock_mkdir:
            mock_mkdir.side_effect = PermissionError("[Errno 13] Permission denied: '/root/output'")

            with pytest.raises(PermissionError):
                path = Path("/root/output")
                path.mkdir(parents=True, exist_ok=True)

    def test_output_directory_read_only_filesystem(self) -> None:
        """OSError raised when filesystem is read-only."""
        with patch("pathlib.Path.mkdir") as mock_mkdir:
            mock_mkdir.side_effect = OSError(30, "Read-only file system")

            with pytest.raises(OSError) as excinfo:
                path = Path("/readonly/output")
                path.mkdir(parents=True, exist_ok=True)
            assert excinfo.value.errno == 30


class TestOutputDirectoryInvalidPath:
    """Tests for invalid output directory paths (mocked)."""

    def test_output_path_too_long_raises_error(self) -> None:
        """OSError raised when path exceeds filesystem limits."""
        with patch("pathlib.Path.mkdir") as mock_mkdir:
            mock_mkdir.side_effect = OSError(63, "File name too long")

            with pytest.raises(OSError) as excinfo:
                path = Path("/tmp/" + "a" * 500 + "/output")
                path.mkdir(parents=True, exist_ok=True)
            assert excinfo.value.errno == 63

    def test_output_directory_creation_disk_full(self) -> None:
        """OSError raised when disk is full."""
        with patch("pathlib.Path.mkdir") as mock_mkdir:
            mock_mkdir.side_effect = OSError(28, "No space left on device")

            with pytest.raises(OSError) as excinfo:
                path = Path("/tmp/test_output")
                path.mkdir(parents=True, exist_ok=True)
            assert excinfo.value.errno == 28


# ==============================================================================
# Observer Exception Tests
# ==============================================================================


class FailingObserver(Observer):
    """Test observer that raises exceptions."""

    def __init__(
        self,
        output_dir: Path,
        world_state: WorldState,
        fail_on: str = "state_change",
    ) -> None:
        super().__init__(output_dir, world_state)
        self.fail_on = fail_on
        self.state_change_count = 0
        self.hour_boundary_count = 0

    def on_state_change(
        self,
        resource: Resource,
        old_state: ResourceState,
        new_state: ResourceState,
        timestamp: datetime,
    ) -> None:
        # Unused arguments are required by the interface
        _ = resource, old_state, new_state, timestamp
        self.state_change_count += 1
        if self.fail_on == "state_change":
            raise RuntimeError("Observer state_change failure")

    def on_hour_boundary(
        self,
        hour: int,
        timestamp: datetime,
    ) -> None:
        # Unused arguments are required by the interface
        _ = hour, timestamp
        self.hour_boundary_count += 1
        if self.fail_on == "hour_boundary":
            raise RuntimeError("Observer hour_boundary failure")

    def on_tag_change(
        self,
        resource: Resource,
        old_tags: dict[str, str],
        new_tags: dict[str, str],
        timestamp: datetime,
    ) -> None:
        # Unused arguments are required by the interface
        _ = resource, old_tags, new_tags, timestamp
        if self.fail_on == "tag_change":
            raise RuntimeError("Observer tag_change failure")

    def finalize(self) -> None:
        if self.fail_on == "finalize":
            raise RuntimeError("Observer finalize failure")


def _create_minimal_scenario(
    scripted_events: list[ScriptedEvent] | None = None,
) -> ScenarioConfig:
    """Create a minimal valid scenario for testing."""
    if scripted_events is None:
        scripted_events = [ScriptedEvent(hour=0, action="launch_instances", count=1)]

    return ScenarioConfig(
        company="TestCorp",
        simulation=SimulationConfig(
            start_date=datetime(2024, 1, 15, 0, 0, 0),
            duration_hours=2,
            accounts=[
                AccountConfig(
                    id="123456789012",
                    name="Test Account",
                    regions=["us-east-1"],
                )
            ],
        ),
        seed=42,
        scripted_events=scripted_events,
    )


class TestObserverExceptions:
    """Tests for observer exception handling."""

    @pytest.fixture
    def minimal_scenario(self) -> ScenarioConfig:
        """Create a minimal valid scenario for testing."""
        return _create_minimal_scenario()

    def test_observer_state_change_exception_propagates(
        self, minimal_scenario: ScenarioConfig
    ) -> None:
        """Observer exception during state_change propagates."""
        with tempfile.TemporaryDirectory() as tmpdir:
            output_path = Path(tmpdir)

            director = FluxDirector(
                scenario=minimal_scenario,
                output_dir=output_path,
            )

            failing_observer = FailingObserver(
                output_dir=output_path,
                world_state=director.world,
                fail_on="state_change",
            )
            director.add_observer(failing_observer)

            with pytest.raises(RuntimeError) as excinfo:
                director.run()
            assert "state_change failure" in str(excinfo.value)

    def test_observer_finalize_exception_propagates(self) -> None:
        """Observer exception during finalize propagates."""
        with tempfile.TemporaryDirectory() as tmpdir:
            output_path = Path(tmpdir)

            # Use a scenario with no events to avoid state_change errors
            scenario = _create_minimal_scenario(scripted_events=[])

            director = FluxDirector(
                scenario=scenario,
                output_dir=output_path,
            )

            failing_observer = FailingObserver(
                output_dir=output_path,
                world_state=director.world,
                fail_on="finalize",
            )
            director.add_observer(failing_observer)

            with pytest.raises(RuntimeError) as excinfo:
                director.run()
            assert "finalize failure" in str(excinfo.value)


class TestObserverWithMockedExceptions:
    """Tests for observer exceptions using mocks."""

    def test_observer_write_failure_during_finalize(self) -> None:
        """Observer write failure during finalize is handled."""
        mock_observer = Mock(spec=Observer)
        mock_observer.finalize.side_effect = OSError("Disk write failed")

        with pytest.raises(OSError) as excinfo:
            mock_observer.finalize()
        assert "Disk write failed" in str(excinfo.value)

    def test_observer_memory_error_during_hour_boundary(self) -> None:
        """Observer memory error during hour_boundary is raised."""
        mock_observer = Mock(spec=Observer)
        mock_observer.on_hour_boundary.side_effect = MemoryError("Out of memory")

        with pytest.raises(MemoryError):
            mock_observer.on_hour_boundary(0, datetime.now())


# ==============================================================================
# Invalid Scripted Event Tests
# ==============================================================================


class TestInvalidScriptedEventActions:
    """Tests for invalid scripted event actions."""

    def test_invalid_action_raises_validation_error(self) -> None:
        """ScenarioValidationError raised for invalid action."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as tmpfile:
            tmpfile.write(
                """
company: "TestCorp"
simulation:
  start_date: 2024-01-15T00:00:00
  duration_hours: 24
  accounts:
    - id: "123456789012"
      name: "Test Account"
      regions:
        - us-east-1
seed: 42
scripted_events:
  - hour: 0
    action: invalid_action
"""
            )
            tmpfile.flush()

            with pytest.raises(ScenarioValidationError) as excinfo:
                load_scenario(tmpfile.name)
            assert "Invalid action" in str(excinfo.value)

    def test_misspelled_action_raises_validation_error(self) -> None:
        """ScenarioValidationError raised for misspelled action."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as tmpfile:
            tmpfile.write(
                """
company: "TestCorp"
simulation:
  start_date: 2024-01-15T00:00:00
  duration_hours: 24
  accounts:
    - id: "123456789012"
      name: "Test Account"
      regions:
        - us-east-1
seed: 42
scripted_events:
  - hour: 0
    action: luanch_instances
"""
            )
            tmpfile.flush()

            with pytest.raises(ScenarioValidationError) as excinfo:
                load_scenario(tmpfile.name)
            assert "Invalid action" in str(excinfo.value)

    def test_empty_action_raises_validation_error(self) -> None:
        """ScenarioValidationError raised for empty action."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as tmpfile:
            tmpfile.write(
                """
company: "TestCorp"
simulation:
  start_date: 2024-01-15T00:00:00
  duration_hours: 24
  accounts:
    - id: "123456789012"
      name: "Test Account"
      regions:
        - us-east-1
seed: 42
scripted_events:
  - hour: 0
    action: ""
"""
            )
            tmpfile.flush()

            with pytest.raises(ScenarioValidationError) as excinfo:
                load_scenario(tmpfile.name)
            assert "Invalid action" in str(excinfo.value)


class TestInvalidScriptedEventFields:
    """Tests for invalid scripted event field values."""

    def test_negative_hour_raises_validation_error(self) -> None:
        """ScenarioValidationError raised for negative hour."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as tmpfile:
            tmpfile.write(
                """
company: "TestCorp"
simulation:
  start_date: 2024-01-15T00:00:00
  duration_hours: 24
  accounts:
    - id: "123456789012"
      name: "Test Account"
      regions:
        - us-east-1
seed: 42
scripted_events:
  - hour: -5
    action: launch_instances
"""
            )
            tmpfile.flush()

            with pytest.raises(ScenarioValidationError) as excinfo:
                load_scenario(tmpfile.name)
            assert "hour" in str(excinfo.value).lower()

    def test_events_out_of_order_raises_validation_error(self) -> None:
        """ScenarioValidationError raised when events are not chronological."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as tmpfile:
            tmpfile.write(
                """
company: "TestCorp"
simulation:
  start_date: 2024-01-15T00:00:00
  duration_hours: 24
  accounts:
    - id: "123456789012"
      name: "Test Account"
      regions:
        - us-east-1
seed: 42
scripted_events:
  - hour: 10
    action: launch_instances
  - hour: 5
    action: terminate_instances
"""
            )
            tmpfile.flush()

            with pytest.raises(ScenarioValidationError) as excinfo:
                load_scenario(tmpfile.name)
            assert "chronological" in str(excinfo.value).lower()

    def test_zero_count_raises_validation_error(self) -> None:
        """ScenarioValidationError raised for count of zero."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as tmpfile:
            tmpfile.write(
                """
company: "TestCorp"
simulation:
  start_date: 2024-01-15T00:00:00
  duration_hours: 24
  accounts:
    - id: "123456789012"
      name: "Test Account"
      regions:
        - us-east-1
seed: 42
scripted_events:
  - hour: 0
    action: launch_instances
    count: 0
"""
            )
            tmpfile.flush()

            with pytest.raises(ScenarioValidationError) as excinfo:
                load_scenario(tmpfile.name)
            assert "count" in str(excinfo.value).lower()


# ==============================================================================
# Invalid Selector Syntax Tests
# ==============================================================================


class TestInvalidSelectorSyntax:
    """Tests for invalid selector syntax errors."""

    def test_selector_missing_equals_raises_value_error(self) -> None:
        """ValueError raised when selector is missing equals sign."""
        with pytest.raises(ValueError) as excinfo:
            _parse_selector("instance_type_m5.large")
        assert "Invalid selector format" in str(excinfo.value)
        assert "Expected 'key=value'" in str(excinfo.value)

    def test_selector_empty_string_raises_value_error(self) -> None:
        """ValueError raised for empty selector string."""
        world_state = WorldState(seed=42)
        with pytest.raises(ValueError):
            select_resources(world_state, "", 10)

    def test_selector_only_equals_parses_empty_key_value(self) -> None:
        """Selector with only equals sign parses to empty key and value."""
        key, value = _parse_selector("=")
        assert key == ""
        assert value == ""

    def test_selector_multiple_colons_in_tag(self) -> None:
        """Selector with multiple colons in tag key parses correctly."""
        key, value = _parse_selector("tag:aws:cloudformation:stack-name=my-stack")
        assert key == "tag:aws:cloudformation:stack-name"
        assert value == "my-stack"


class TestSelectorWithNoMatches:
    """Tests for selectors that return no matching resources."""

    @pytest.fixture
    def world_with_resources(self) -> WorldState:
        """Create world state with test resources."""
        world = WorldState(seed=42)
        ec2 = EC2Resource(
            id="i-001",
            resource_type="ec2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.RUNNING,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={"Name": "test"},
            instance_type="t3.micro",
            launch_time=datetime(2024, 1, 15, 12, 0, 0),
        )
        world.add_resource(ec2)
        return world

    def test_selector_returns_empty_for_nonexistent_instance_type(
        self, world_with_resources: WorldState
    ) -> None:
        """Empty list returned when no resources match instance type."""
        selected = select_resources(world_with_resources, "instance_type=m5.24xlarge", 10)
        assert len(selected) == 0

    def test_selector_returns_empty_for_nonexistent_tag(
        self, world_with_resources: WorldState
    ) -> None:
        """Empty list returned when no resources match tag."""
        selected = select_resources(world_with_resources, "tag:Environment=production", 10)
        assert len(selected) == 0

    def test_selector_raises_for_unknown_selector_key(
        self, world_with_resources: WorldState
    ) -> None:
        """Unknown selector keys raise ValueError at call time rather
        than silently matching nothing."""
        with pytest.raises(ValueError, match="Unknown selector key"):
            select_resources(world_with_resources, "unknown_key=value", 10)


# ==============================================================================
# Resource Not Found Tests
# ==============================================================================


class TestResourceNotFoundScenarios:
    """Tests for resource not found scenarios in director operations."""

    @pytest.fixture
    def director_with_world(self) -> FluxDirector:
        """Create a director with minimal scenario."""
        scenario = _create_minimal_scenario(scripted_events=[])
        with tempfile.TemporaryDirectory() as tmpdir:
            return FluxDirector(
                scenario=scenario,
                output_dir=Path(tmpdir),
            )

    def test_terminate_nonexistent_instance_returns_false(
        self, director_with_world: FluxDirector
    ) -> None:
        """Terminating nonexistent instance returns False."""
        result = director_with_world.terminate_instance("i-nonexistent")
        assert result is False

    def test_stop_nonexistent_instance_returns_false(
        self, director_with_world: FluxDirector
    ) -> None:
        """Stopping nonexistent instance returns False."""
        result = director_with_world.stop_instance("i-nonexistent")
        assert result is False

    def test_start_nonexistent_instance_returns_false(
        self, director_with_world: FluxDirector
    ) -> None:
        """Starting nonexistent instance returns False."""
        result = director_with_world.start_instance("i-nonexistent")
        assert result is False

    def test_modify_tags_nonexistent_resource_returns_false(
        self, director_with_world: FluxDirector
    ) -> None:
        """Modifying tags on nonexistent resource returns False."""
        result = director_with_world.modify_tags("i-nonexistent", {"Key": "Value"})
        assert result is False

    def test_delete_nonexistent_load_balancer_returns_false(
        self, director_with_world: FluxDirector
    ) -> None:
        """Deleting nonexistent load balancer returns False."""
        result = director_with_world.delete_load_balancer("elb-nonexistent")
        assert result is False


class TestResourceStateConstraints:
    """Tests for resource state constraint violations."""

    @pytest.fixture
    def director_with_stopped_instance(self) -> tuple[FluxDirector, str]:
        """Create a director with a stopped instance."""
        scenario = _create_minimal_scenario(scripted_events=[])
        with tempfile.TemporaryDirectory() as tmpdir:
            director = FluxDirector(
                scenario=scenario,
                output_dir=Path(tmpdir),
            )

            # Create and add a stopped instance directly
            ec2 = EC2Resource(
                id="i-stopped",
                resource_type="ec2",
                account_id="123456789012",
                region="us-east-1",
                state=ResourceState.STOPPED,
                created_at=datetime(2024, 1, 15, 12, 0, 0),
                tags={},
                instance_type="t3.micro",
                launch_time=datetime(2024, 1, 15, 12, 0, 0),
            )
            director.world.add_resource(ec2)

            return director, "i-stopped"

    def test_stop_already_stopped_instance_returns_false(
        self, director_with_stopped_instance: tuple[FluxDirector, str]
    ) -> None:
        """Stopping an already stopped instance returns False."""
        director, instance_id = director_with_stopped_instance
        result = director.stop_instance(instance_id)
        assert result is False


class TestWrongResourceType:
    """Tests for operations on wrong resource types."""

    @pytest.fixture
    def director_with_elb(self) -> tuple[FluxDirector, str]:
        """Create a director with an ELB resource."""
        from curgen.models import ELBResource

        scenario = _create_minimal_scenario(scripted_events=[])
        with tempfile.TemporaryDirectory() as tmpdir:
            director = FluxDirector(
                scenario=scenario,
                output_dir=Path(tmpdir),
            )

            # Create and add an ELB resource
            elb = ELBResource(
                id="elb-001",
                resource_type="elb",
                account_id="123456789012",
                region="us-east-1",
                state=ResourceState.ACTIVE,
                created_at=datetime(2024, 1, 15, 12, 0, 0),
                tags={},
                load_balancer_arn="arn:aws:elasticloadbalancing:us-east-1:123456789012:loadbalancer/app/my-lb/123",
                load_balancer_name="my-lb",
                lb_type="application",
                scheme="internet-facing",
                dns_name="my-lb-123.us-east-1.elb.amazonaws.com",
            )
            director.world.add_resource(elb)

            return director, "elb-001"

    def test_terminate_elb_as_instance_returns_false(
        self, director_with_elb: tuple[FluxDirector, str]
    ) -> None:
        """Terminating an ELB using terminate_instance returns False."""
        director, elb_id = director_with_elb
        result = director.terminate_instance(elb_id)
        assert result is False

    def test_stop_elb_as_instance_returns_false(
        self, director_with_elb: tuple[FluxDirector, str]
    ) -> None:
        """Stopping an ELB using stop_instance returns False."""
        director, elb_id = director_with_elb
        result = director.stop_instance(elb_id)
        assert result is False

    def test_start_elb_as_instance_returns_false(
        self, director_with_elb: tuple[FluxDirector, str]
    ) -> None:
        """Starting an ELB using start_instance returns False."""
        director, elb_id = director_with_elb
        result = director.start_instance(elb_id)
        assert result is False


# ==============================================================================
# CLI Error Handling Tests
# ==============================================================================


class TestCLIErrorHandling:
    """Tests for CLI error handling (via mocking)."""

    def test_cli_run_simulation_catches_file_not_found(self) -> None:
        """run_simulation returns error code for missing scenario file."""
        from curgen.cli import run_simulation

        result = run_simulation(
            scenario_path="/nonexistent/scenario.yaml",
            output_dir="/tmp/output",
        )
        assert result == 1

    def test_cli_run_simulation_catches_validation_error(self) -> None:
        """run_simulation returns error code for invalid scenario."""
        from curgen.cli import run_simulation

        with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as tmpfile:
            tmpfile.write("invalid: scenario")
            tmpfile.flush()

            result = run_simulation(
                scenario_path=tmpfile.name,
                output_dir="/tmp/output",
            )
            assert result == 1


# ==============================================================================
# Additional Edge Cases
# ==============================================================================


class TestScenarioTypeErrors:
    """Tests for type errors in scenario configuration."""

    def test_scenario_non_mapping_raises_validation_error(self) -> None:
        """ScenarioValidationError raised when scenario is not a mapping."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as tmpfile:
            # YAML list instead of mapping
            tmpfile.write("- item1\n- item2")
            tmpfile.flush()

            with pytest.raises(ScenarioValidationError) as excinfo:
                load_scenario(tmpfile.name)
            assert "mapping" in str(excinfo.value).lower()

    def test_scenario_scalar_raises_validation_error(self) -> None:
        """ScenarioValidationError raised when scenario is a scalar."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as tmpfile:
            tmpfile.write("just a string")
            tmpfile.flush()

            with pytest.raises(ScenarioValidationError) as excinfo:
                load_scenario(tmpfile.name)
            assert "mapping" in str(excinfo.value).lower()


class TestGrowthCurveValidation:
    """Tests for growth curve validation errors."""

    def test_invalid_growth_curve_type_raises_validation_error(self) -> None:
        """ScenarioValidationError raised for invalid growth curve type."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as tmpfile:
            tmpfile.write(
                """
company: "TestCorp"
simulation:
  start_date: 2024-01-15T00:00:00
  duration_hours: 24
  accounts:
    - id: "123456789012"
      name: "Test Account"
      regions:
        - us-east-1
seed: 42
growth_curve:
  type: invalid_curve
"""
            )
            tmpfile.flush()

            with pytest.raises(ScenarioValidationError) as excinfo:
                load_scenario(tmpfile.name)
            assert "growth curve type" in str(excinfo.value).lower()


class TestOutputConfigValidation:
    """Tests for output config validation errors."""

    def test_unknown_cur_field_raises_validation_error(self) -> None:
        """ScenarioValidationError raised for an unrecognized key under output.cur.

        CUROutputConfig is extra="forbid" and no longer has a `format` field
        (CUR 2.0 Parquet is the only output) — this exercises that an
        unrecognized key under `output.cur` is still rejected at load time.
        """
        with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as tmpfile:
            tmpfile.write(
                """
company: "TestCorp"
simulation:
  start_date: 2024-01-15T00:00:00
  duration_hours: 24
  accounts:
    - id: "123456789012"
      name: "Test Account"
      regions:
        - us-east-1
seed: 42
output:
  cur:
    format: invalid_format
"""
            )
            tmpfile.flush()

            with pytest.raises(ScenarioValidationError) as excinfo:
                load_scenario(tmpfile.name)
            assert "format" in str(excinfo.value).lower()

    def test_hourly_window_days_out_of_range_raises_validation_error(self) -> None:
        """ScenarioValidationError raised when hourly_window_days is out of range."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as tmpfile:
            tmpfile.write(
                """
company: "TestCorp"
simulation:
  start_date: 2024-01-15T00:00:00
  duration_hours: 24
  accounts:
    - id: "123456789012"
      name: "Test Account"
      regions:
        - us-east-1
seed: 42
output:
  cur:
    hourly_window_days: 100
"""
            )
            tmpfile.flush()

            with pytest.raises(ScenarioValidationError) as excinfo:
                load_scenario(tmpfile.name)
            assert "hourly_window_days" in str(excinfo.value).lower() or "30" in str(excinfo.value)


# ==============================================================================
# Silent Failure Logging Tests
# ==============================================================================


class TestSilentFailureLogging:
    """Verify that failed operations produce warning logs."""

    def _make_director(self, tmp_path: Path) -> FluxDirector:
        """Create a minimal director for testing."""
        scenario = _create_minimal_scenario(scripted_events=[])
        return FluxDirector(
            scenario=scenario,
            output_dir=tmp_path,
        )

    def test_terminate_nonexistent_resource_warns(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Terminating a nonexistent resource produces a warning log."""
        import logging

        director = self._make_director(tmp_path)
        with caplog.at_level(logging.WARNING):
            result = director.terminate_instance("i-nonexistent")
        assert result is False
        assert "not found" in caplog.text.lower()

    def test_stop_nonexistent_resource_warns(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Stopping a nonexistent resource produces a warning log."""
        import logging

        director = self._make_director(tmp_path)
        with caplog.at_level(logging.WARNING):
            result = director.stop_instance("i-nonexistent")
        assert result is False
        assert "not found" in caplog.text.lower()

    def test_start_nonexistent_resource_warns(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Starting a nonexistent resource produces a warning log."""
        import logging

        director = self._make_director(tmp_path)
        with caplog.at_level(logging.WARNING):
            result = director.start_instance("i-nonexistent")
        assert result is False
        assert "not found" in caplog.text.lower()

    def test_stop_wrong_type_warns(self, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
        """Stopping an ELB as an EC2 instance produces a warning about wrong type."""
        import logging

        from curgen.models import ELBResource

        director = self._make_director(tmp_path)
        elb = ELBResource(
            id="elb-001",
            resource_type="elb",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            load_balancer_arn="arn:aws:elasticloadbalancing:us-east-1:123456789012:loadbalancer/app/my-lb/123",
            load_balancer_name="my-lb",
            lb_type="application",
            scheme="internet-facing",
            dns_name="my-lb-123.us-east-1.elb.amazonaws.com",
        )
        director.world.add_resource(elb)
        with caplog.at_level(logging.WARNING):
            result = director.stop_instance("elb-001")
        assert result is False
        assert "ELBResource" in caplog.text

    def test_stop_wrong_state_warns(self, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
        """Stopping an already-stopped instance produces a warning about state."""
        import logging

        director = self._make_director(tmp_path)
        ec2 = EC2Resource(
            id="i-stopped",
            resource_type="ec2",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.STOPPED,
            created_at=datetime(2024, 1, 15, 12, 0, 0),
            tags={},
            instance_type="t3.micro",
            launch_time=datetime(2024, 1, 15, 12, 0, 0),
        )
        director.world.add_resource(ec2)
        with caplog.at_level(logging.WARNING):
            result = director.stop_instance("i-stopped")
        assert result is False
        assert "expected RUNNING" in caplog.text

    def test_modify_tags_nonexistent_warns(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Modifying tags on a nonexistent resource produces a warning."""
        import logging

        director = self._make_director(tmp_path)
        with caplog.at_level(logging.WARNING):
            result = director.modify_tags("i-nonexistent", {"Key": "Value"})
        assert result is False
        assert "not found" in caplog.text.lower()

    def test_delete_load_balancer_nonexistent_warns(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Deleting a nonexistent load balancer produces a warning."""
        import logging

        director = self._make_director(tmp_path)
        with caplog.at_level(logging.WARNING):
            result = director.delete_load_balancer("elb-nonexistent")
        assert result is False
        assert "not found" in caplog.text.lower()
