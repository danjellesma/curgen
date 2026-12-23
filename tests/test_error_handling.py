"""Bad input fails loudly and early: pricing files, scenario files, observers, output paths."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

from curgen.cli import run_simulation
from curgen.director import FluxDirector
from curgen.models import EC2Resource, ELBResource, Resource, ResourceState
from curgen.observers.base import Observer
from curgen.pricing import PricingLoader
from curgen.scenario import ScenarioConfig, ScenarioValidationError, load_scenario
from curgen.world import WorldState

_NOW = datetime(2024, 1, 15)


def _scenario(**overrides: Any) -> dict[str, Any]:
    """A minimal valid scenario as a YAML author would write it."""
    return {
        "company": "TestCorp",
        "seed": 42,
        "simulation": {
            "start_date": "2024-01-15T00:00:00",
            "duration_hours": 2,
            "accounts": [{"id": "123456789012", "name": "Test", "regions": ["us-east-1"]}],
        },
        **overrides,
    }


def _simulation(**overrides: Any) -> dict[str, Any]:
    return {"simulation": _scenario()["simulation"] | overrides}


@pytest.fixture
def director(tmp_path: Path) -> FluxDirector:
    """A director with an empty world."""
    return FluxDirector(
        scenario=ScenarioConfig.model_validate(_scenario()), output_dir=tmp_path / "out"
    )


class TestPricingFile:
    def test_missing_file_names_the_path(self, tmp_path: Path) -> None:
        with pytest.raises(FileNotFoundError, match=r"missing\.json"):
            PricingLoader(pricing_file=tmp_path / "missing.json")

    @pytest.mark.parametrize("content", ["", '{"services": {"ec2": '], ids=["empty", "truncated"])
    def test_corrupt_file_is_not_silently_replaced(self, tmp_path: Path, content: str) -> None:
        """Falling back to default prices here would produce a plausible but wrong bill."""
        path = tmp_path / "pricing.json"
        path.write_text(content)
        with pytest.raises(json.JSONDecodeError):
            PricingLoader(pricing_file=path)


class TestLoadScenario:
    @pytest.mark.parametrize(
        ("content", "message"),
        [
            ("company: test\n  invalid: indentation", "Invalid YAML syntax"),
            ('company: "unclosed string', "Invalid YAML syntax"),
            ("", "empty"),
            ("   \n\n   \n", "empty"),
            ("- item1\n- item2", "must be a YAML mapping, got: list"),
            ("just a string", "must be a YAML mapping, got: str"),
        ],
        ids=["indentation", "quote", "empty", "whitespace", "list", "scalar"],
    )
    def test_unreadable_yaml_is_rejected(self, tmp_path: Path, content: str, message: str) -> None:
        path = tmp_path / "scenario.yaml"
        path.write_text(content)
        with pytest.raises(ScenarioValidationError, match=message):
            load_scenario(str(path))

    @pytest.mark.parametrize("field", ["company", "seed", "simulation"])
    def test_missing_required_field_is_named(self, tmp_path: Path, field: str) -> None:
        scenario = _scenario()
        del scenario[field]
        path = tmp_path / "scenario.yaml"
        path.write_text(yaml.safe_dump(scenario))
        with pytest.raises(ScenarioValidationError, match=f"{field}: Field required"):
            load_scenario(str(path))

    @pytest.mark.parametrize(
        ("overrides", "message"),
        [
            (_simulation(accounts=[]), r"simulation\.accounts: "),
            (
                _simulation(accounts=[{"id": "123", "name": "T", "regions": ["us-east-1"]}]),
                r"simulation\.accounts\.0\.id: .*12-digit",
            ),
            (
                _simulation(accounts=[{"id": "123456789012", "name": "T", "regions": ["mars-1"]}]),
                r"simulation\.accounts\.0\.regions: .*mars-1",
            ),
            (_simulation(duration_hours=0), r"simulation\.duration_hours: "),
            (_simulation(duration_hours=8761), r"simulation\.duration_hours: "),
            (
                {"scripted_events": [{"hour": 0, "action": "luanch_instances"}]},
                r"scripted_events\.0\.action: .*luanch_instances",
            ),
            (
                {"scripted_events": [{"hour": -1, "action": "launch_instances"}]},
                r"scripted_events\.0\.hour: ",
            ),
            (
                {"scripted_events": [{"hour": 0, "action": "launch_instances", "count": 0}]},
                r"scripted_events\.0\.count: ",
            ),
            (
                {
                    "scripted_events": [
                        {"hour": 1, "action": "launch_instances"},
                        {"hour": 0, "action": "launch_instances"},
                    ]
                },
                "chronological",
            ),
            ({"growth_curve": {"type": "exponentail"}}, r"growth_curve\.type: .*exponentail"),
            ({"output": {"cur": {"format": "csv"}}}, r"output\.cur\.format: "),
            ({"scripted_event": []}, "scripted_event: "),
        ],
    )
    def test_bad_value_is_reported_with_its_location(
        self, tmp_path: Path, overrides: dict[str, Any], message: str
    ) -> None:
        """The message carries the YAML path, so an author can find the line to fix."""
        path = tmp_path / "scenario.yaml"
        path.write_text(yaml.safe_dump(_scenario(**overrides)))
        with pytest.raises(ScenarioValidationError, match=message):
            load_scenario(str(path))

    def test_longest_allowed_run_is_a_year(self, tmp_path: Path) -> None:
        path = tmp_path / "scenario.yaml"
        path.write_text(yaml.safe_dump(_scenario(**_simulation(duration_hours=8760))))
        assert load_scenario(str(path)).simulation.duration_hours == 8760

    def test_missing_file_and_directory(self, tmp_path: Path) -> None:
        with pytest.raises(FileNotFoundError, match=r"nope\.yaml"):
            load_scenario(str(tmp_path / "nope.yaml"))
        with pytest.raises(ScenarioValidationError, match="not a file"):
            load_scenario(str(tmp_path))

    @pytest.mark.parametrize(
        ("accounts", "expected"),
        [
            (2, [("100000000000", ["eu-west-1"]), ("100000000001", ["eu-west-1"])]),
            (
                [{"id": "123456789012", "name": "A", "regions": ["us-west-2"]}],
                [("123456789012", ["us-west-2"])],
            ),
        ],
        ids=["count", "list"],
    )
    def test_company_mapping_supplies_accounts_and_duration(
        self, tmp_path: Path, accounts: Any, expected: list[tuple[str, list[str]]]
    ) -> None:
        """The `company:` mapping form is shorthand for accounts under `simulation`."""
        path = tmp_path / "scenario.yaml"
        path.write_text(
            yaml.safe_dump(
                {
                    "company": {"name": "Acme", "accounts": accounts, "regions": ["eu-west-1"]},
                    "seed": 1,
                    "simulation": {"start_date": "2024-01-15T00:00:00", "duration_days": 3},
                }
            )
        )
        config = load_scenario(str(path))
        assert config.company == "Acme"
        assert config.simulation.duration_hours == 72
        assert [(a.id, a.regions) for a in config.simulation.accounts] == expected


class _FailingObserver(Observer):
    """Raises from one chosen callback."""

    def __init__(self, output_dir: Path, world_state: WorldState, fail_on: str) -> None:
        super().__init__(output_dir, world_state)
        self._fail_on = fail_on

    def _maybe_fail(self, callback: str) -> None:
        if callback == self._fail_on:
            raise RuntimeError(f"{callback} failed")

    def on_state_change(
        self,
        resource: Resource,  # noqa: ARG002
        old_state: ResourceState,  # noqa: ARG002
        new_state: ResourceState,  # noqa: ARG002
        timestamp: datetime,  # noqa: ARG002
    ) -> None:
        self._maybe_fail("state_change")

    def on_hour_boundary(self, hour: int, timestamp: datetime) -> None:  # noqa: ARG002
        self._maybe_fail("hour_boundary")

    def on_tag_change(
        self,
        resource: Resource,  # noqa: ARG002
        old_tags: dict[str, str],  # noqa: ARG002
        new_tags: dict[str, str],  # noqa: ARG002
        timestamp: datetime,  # noqa: ARG002
    ) -> None:
        self._maybe_fail("tag_change")

    def finalize(self) -> None:
        self._maybe_fail("finalize")


@pytest.mark.parametrize("callback", ["state_change", "hour_boundary", "tag_change", "finalize"])
def test_observer_failure_stops_the_run(tmp_path: Path, callback: str) -> None:
    """A swallowed observer error would leave a partial bill that looks complete."""
    scenario = ScenarioConfig.model_validate(
        _scenario(
            scripted_events=[
                {"hour": 0, "action": "launch_instances", "instance_type": "t3.micro"},
                {"hour": 1, "action": "modify_tags", "selector": "all", "tags": {"a": "b"}},
            ]
        )
    )
    director = FluxDirector(scenario=scenario, output_dir=tmp_path)
    director.add_observer(_FailingObserver(tmp_path, director.world, callback))
    with pytest.raises(RuntimeError, match=f"{callback} failed"):
        director.run()


class TestRefusedOperations:
    """An operation that cannot apply returns False and says why in the log."""

    @pytest.mark.parametrize(
        "operation",
        [
            lambda d: d.terminate_instance("nope"),
            lambda d: d.stop_instance("nope"),
            lambda d: d.start_instance("nope"),
            lambda d: d.modify_tags("nope", {"Key": "Value"}),
            lambda d: d.delete_load_balancer("nope"),
        ],
        ids=["terminate", "stop", "start", "modify_tags", "delete_load_balancer"],
    )
    def test_unknown_resource(
        self,
        director: FluxDirector,
        caplog: pytest.LogCaptureFixture,
        operation: Callable[[FluxDirector], bool],
    ) -> None:
        with caplog.at_level(logging.WARNING):
            assert operation(director) is False
        assert "nope" in caplog.text
        assert "not found" in caplog.text

    @pytest.mark.parametrize("operation", ["terminate_instance", "stop_instance", "start_instance"])
    def test_wrong_resource_type(
        self, director: FluxDirector, caplog: pytest.LogCaptureFixture, operation: str
    ) -> None:
        elb = ELBResource(
            id="elb-1",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            created_at=_NOW,
            load_balancer_arn="arn",
            load_balancer_name="lb",
            lb_type="application",
            scheme="internal",
            dns_name="lb.example.com",
        )
        director.world.add_resource(elb)
        with caplog.at_level(logging.WARNING):
            assert getattr(director, operation)("elb-1") is False
        assert "ELBResource" in caplog.text
        assert elb.state == ResourceState.ACTIVE

    def test_wrong_state(self, director: FluxDirector, caplog: pytest.LogCaptureFixture) -> None:
        director.world.add_resource(
            EC2Resource(
                id="i-1",
                account_id="123456789012",
                region="us-east-1",
                state=ResourceState.STOPPED,
                created_at=_NOW,
                instance_type="t3.micro",
                launch_time=_NOW,
            )
        )
        with caplog.at_level(logging.WARNING):
            assert director.stop_instance("i-1") is False
        assert "expected RUNNING" in caplog.text


class TestRunSimulationExitCode:
    """The CLI entry point turns each failure into exit code 1 and a message on stderr."""

    def test_missing_and_invalid_scenarios(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        output = tmp_path / "out"
        assert run_simulation(str(tmp_path / "nope.yaml"), str(output)) == 1
        assert "nope.yaml" in capsys.readouterr().err

        invalid = tmp_path / "invalid.yaml"
        invalid.write_text("invalid: scenario")
        assert run_simulation(str(invalid), str(output)) == 1
        assert "company: Field required" in capsys.readouterr().err
        assert not output.exists()

    def test_output_path_blocked_by_a_file(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        scenario = tmp_path / "scenario.yaml"
        scenario.write_text(yaml.safe_dump(_scenario()))
        blocker = tmp_path / "blocker"
        blocker.write_text("a file, not a directory")
        assert run_simulation(str(scenario), str(blocker / "out")) == 1
        assert "blocker" in capsys.readouterr().err
