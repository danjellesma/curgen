"""Silent run degradation must be visible: logging, zero-match events, refused
actions, --strict.
"""

from __future__ import annotations

import json
import logging
import subprocess
import sys
from pathlib import Path

import pytest

from curgen.director import FluxDirector
from curgen.scenario import ScenarioConfig, ScriptedEvent

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# The review's repro: resources are tagged ``Team``; the event asks for ``team``.
# Tag keys are arbitrary user data, so this can't be rejected at load time. It
# can only be caught when the selection comes back empty.
_TYPO_SCENARIO = """\
scenario_name: zero match repro
company: Test Corp
seed: 42
simulation:
  start_date: "2024-01-01T00:00:00"
  duration_hours: 6
  accounts:
    - id: "123456789012"
      name: test
      regions: [us-east-1]
scripted_events:
  - hour: 0
    action: launch_instances
    count: 2
    instance_type: t3.micro
    tags: {Team: data}
  - hour: 2
    action: terminate_instances
    selector: "tag:team=data"
"""

_CLEAN_SCENARIO = _TYPO_SCENARIO.replace('"tag:team=data"', '"tag:Team=data"')


def _run_cli(tmp_path: Path, yaml_text: str, *flags: str) -> subprocess.CompletedProcess[str]:
    scenario = tmp_path / "scenario.yaml"
    scenario.write_text(yaml_text)
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "curgen.cli",
            "run",
            "--scenario",
            str(scenario),
            "--output",
            str(tmp_path / "out"),
            *flags,
        ],
        capture_output=True,
        text=True,
        cwd=PROJECT_ROOT,
        check=False,
    )


def _manifest(tmp_path: Path) -> dict[str, object]:
    (manifest_path,) = (tmp_path / "out").glob("*/manifest.json")
    loaded: dict[str, object] = json.loads(manifest_path.read_text())
    return loaded


class TestZeroMatchEvents:
    def test_director_records_and_warns(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        scenario = ScenarioConfig(
            scenario_name="direct",
            company="Test Corp",
            seed=42,
            simulation={
                "start_date": "2024-01-01T00:00:00",
                "duration_hours": 1,
                "accounts": [{"id": "123456789012", "name": "t", "regions": ["us-east-1"]}],
            },
        )
        director = FluxDirector(scenario=scenario, output_dir=tmp_path)
        event = ScriptedEvent(
            hour=0, action="terminate_instances", count=1, selector="tag:team=data"
        )
        with caplog.at_level(logging.WARNING, logger="curgen.director.core"):
            director._execute_scripted_event(event)

        assert director.zero_match_events == [
            {"hour": 0, "action": "terminate_instances", "selector": "tag:team=data"}
        ]
        assert "matched no resources" in caplog.text
        # Still counted as executed: the event ran, it just did nothing.
        assert director.total_events_executed == 1

    def test_cli_reports_warns_and_records_in_manifest(self, tmp_path: Path) -> None:
        result = _run_cli(tmp_path, _TYPO_SCENARIO)

        assert result.returncode == 0, result.stderr
        assert "[CURGen] WARNING" in result.stderr
        assert "matched no resources" in result.stderr
        assert "2 scheduled, 2 executed, 1 matched no resources" in result.stdout
        diagnostics = _manifest(tmp_path)["diagnostics"]
        assert diagnostics == {
            "zero_match_events": [
                {"hour": 2, "action": "terminate_instances", "selector": "tag:team=data"}
            ],
            "refused_actions": [],
            "pricing_fallbacks": [],
        }

    def test_strict_exits_nonzero_but_still_writes_output(self, tmp_path: Path) -> None:
        result = _run_cli(tmp_path, _TYPO_SCENARIO, "--strict")

        assert result.returncode == 3, result.stdout + result.stderr
        assert "--strict" in result.stderr
        assert _manifest(tmp_path)["diagnostics"]

    def test_strict_passes_a_clean_run(self, tmp_path: Path) -> None:
        result = _run_cli(tmp_path, _CLEAN_SCENARIO, "--strict")

        assert result.returncode == 0, result.stderr
        assert "matched no resources" not in result.stdout  # diagnostics only when non-zero


# The selector matches both instances, but the second stop finds them already
# stopped, so stop_instance refuses each one. Before #27 this was a log line only.
_REFUSED_SCENARIO = _CLEAN_SCENARIO.replace(
    """  - hour: 2
    action: terminate_instances
    selector: "tag:Team=data"
""",
    """  - hour: 1
    action: stop_instances
    count: 2
    selector: "tag:Team=data"
  - hour: 3
    action: stop_instances
    count: 2
    selector: "tag:Team=data"
""",
)


class TestRefusedActions:
    def test_cli_records_refusals_in_manifest_and_summary(self, tmp_path: Path) -> None:
        result = _run_cli(tmp_path, _REFUSED_SCENARIO)

        assert result.returncode == 0, result.stderr
        assert "0 matched no resources, 2 refused on a selected resource" in result.stdout
        refused = _manifest(tmp_path)["diagnostics"]["refused_actions"]  # type: ignore[index]
        assert [(r["hour"], r["action"], r["resource_type"], r["state"]) for r in refused] == [
            (3, "stop_instances", "ec2", "stopped"),
            (3, "stop_instances", "ec2", "stopped"),
        ]
        assert len({r["resource_id"] for r in refused}) == 2

    def test_strict_rejects_a_refusal(self, tmp_path: Path) -> None:
        result = _run_cli(tmp_path, _REFUSED_SCENARIO, "--strict")

        assert result.returncode == 3, result.stdout + result.stderr
        assert "2 refused actions" in result.stderr


class TestLoggingAndHonestOutput:
    def test_quiet_suppresses_warnings(self, tmp_path: Path) -> None:
        result = _run_cli(tmp_path, _TYPO_SCENARIO, "-q")

        assert result.returncode == 0
        assert "WARNING" not in result.stderr

    def test_parallel_flag_is_rejected(self, tmp_path: Path) -> None:
        """--parallel was removed in 0.4.0; a stale invocation fails rather than being ignored."""
        result = _run_cli(tmp_path, _CLEAN_SCENARIO, "--parallel")

        assert result.returncode == 2
        assert "unrecognized arguments: --parallel" in result.stderr

    def test_run_reports_full_fidelity_by_default(self, tmp_path: Path) -> None:
        """No --fidelity and no aggregation_enabled in the scenario means hourly throughout."""
        result = _run_cli(tmp_path, _CLEAN_SCENARIO)

        assert "Fidelity" not in result.stdout  # the default is not mentioned

    def test_importing_cli_does_not_configure_logging(self) -> None:
        code = (
            "import logging, curgen.cli; "
            "assert not logging.getLogger().handlers, logging.getLogger().handlers"
        )
        subprocess.run([sys.executable, "-c", code], check=True, cwd=PROJECT_ROOT)


_UNPRICED_REGION_SCENARIO = """\
scenario_name: unpriced region
company: Test Corp
seed: 42
simulation:
  start_date: "2024-01-01T00:00:00"
  duration_hours: 3
  accounts:
    - id: "123456789012"
      name: test
      regions: [eu-west-4]
scripted_events:
  - hour: 0
    action: create_volumes
    count: 1
    volume_type: gp3
    size_gb: 100
"""


class TestPricingFallbackEndToEnd:
    """EBS has no eu-west-4 pricing data, so the lookup falls back and is recorded."""

    def test_fallback_is_logged_counted_and_recorded(self, tmp_path: Path) -> None:
        result = _run_cli(tmp_path, _UNPRICED_REGION_SCENARIO)

        assert result.returncode == 0, result.stderr
        assert "[CURGen] WARNING" in result.stderr
        assert "Pricing fallback:" in result.stderr
        assert "Pricing fallbacks: 0" not in result.stdout
        fallbacks = _manifest(tmp_path)["diagnostics"]["pricing_fallbacks"]  # type: ignore[index]
        assert any(entry[:2] == ["ebs", "eu-west-4"] for entry in fallbacks)

    def test_strict_rejects_a_fallback(self, tmp_path: Path) -> None:
        result = _run_cli(tmp_path, _UNPRICED_REGION_SCENARIO, "--strict")

        assert result.returncode == 3, result.stdout + result.stderr
