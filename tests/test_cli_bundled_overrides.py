"""--days and --start overrides for bundled scenario paths (#102).

An installed CLI runs documented ``scenarios/...`` paths from the packaged data
copy rather than the working directory, and those override flags must still
apply to the bundled YAML.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from curgen import cli

BUNDLED_SCENARIO = "scenarios/teaching/simple_lifecycle.yaml"

LOCAL_SCENARIO = {
    "scenario_name": "Local Override",
    "company": "Local Co",
    "seed": 7,
    "simulation": {
        "start_date": "2024-03-01T00:00:00",
        "duration_hours": 48,
        "accounts": [{"id": "123456789012", "name": "local", "regions": ["us-east-1"]}],
    },
    "scripted_events": [
        {
            "hour": 0,
            "action": "launch_instances",
            "count": 1,
            "instance_type": "t3.micro",
        }
    ],
}


@pytest.fixture
def empty_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A working directory with no scenarios/ folder."""
    workdir = tmp_path / "work"
    workdir.mkdir()
    monkeypatch.chdir(workdir)
    return workdir


@pytest.mark.usefixtures("empty_cwd")
def test_days_override_applies_to_bundled_scenario() -> None:
    scenario, notes = cli.apply_overrides(BUNDLED_SCENARIO, days=1, start=None)

    assert scenario.simulation.duration_hours == 24
    assert all(event.hour < 24 for event in scenario.scripted_events)
    assert any("--days 1 dropped" in note for note in notes)


@pytest.mark.usefixtures("empty_cwd")
def test_days_override_drops_a_flow_that_starts_on_the_second_day() -> None:
    scenario, notes = cli.apply_overrides(
        "scenarios/teaching/inter_region_traffic.yaml", days=1, start=None
    )

    assert scenario.traffic is not None
    assert len(scenario.traffic.inter_region) == 2
    assert notes == ["--days 1 dropped 1 traffic flow starting past the new end"]


@pytest.mark.usefixtures("empty_cwd")
def test_start_override_applies_to_bundled_scenario() -> None:
    scenario, notes = cli.apply_overrides(BUNDLED_SCENARIO, days=None, start="2025-05-05")

    assert scenario.simulation.start_date.isoformat() == "2025-05-05T00:00:00"
    assert scenario.simulation.duration_hours == 168
    assert notes == []


@pytest.mark.usefixtures("empty_cwd")
def test_cli_dry_run_applies_overrides_to_bundled_scenario(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert (
        cli.main(
            [
                "run",
                "--scenario",
                BUNDLED_SCENARIO,
                "--days",
                "1",
                "--start",
                "2025-05-05",
                "--dry-run",
            ]
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "2025-05-05 to 2025-05-06 (1 day)" in out
    assert "2024-01-01" not in out


def test_cli_dry_run_from_temp_directory_subprocess(empty_cwd: Path) -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "curgen.cli",
            "run",
            "--scenario",
            BUNDLED_SCENARIO,
            "--days",
            "1",
            "--start",
            "2025-05-05",
            "--dry-run",
        ],
        capture_output=True,
        text=True,
        cwd=empty_cwd,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "2025-05-05 to 2025-05-06 (1 day)" in result.stdout


@pytest.mark.parametrize("days,start", [(1, None), (None, "2025-05-05"), (1, "2025-05-05")])
def test_local_scenario_wins_over_bundled(
    empty_cwd: Path, days: int | None, start: str | None
) -> None:
    local = empty_cwd / BUNDLED_SCENARIO
    local.parent.mkdir(parents=True)
    local.write_text(yaml.safe_dump(LOCAL_SCENARIO, sort_keys=False), encoding="utf-8")

    scenario, _ = cli.apply_overrides(BUNDLED_SCENARIO, days=days, start=start)

    assert scenario.scenario_name == "Local Override"
    assert scenario.seed == 7
    if days is not None:
        assert scenario.simulation.duration_hours == days * 24
    if start is not None:
        assert scenario.simulation.start_date.isoformat() == f"{start}T00:00:00"


def test_relative_local_scenario_path_works(empty_cwd: Path) -> None:
    local = empty_cwd / "nested" / "custom.yaml"
    local.parent.mkdir()
    local.write_text(yaml.safe_dump(LOCAL_SCENARIO, sort_keys=False), encoding="utf-8")

    scenario, _ = cli.apply_overrides("nested/custom.yaml", days=1, start="2025-05-05")

    assert scenario.scenario_name == "Local Override"
    assert scenario.simulation.duration_hours == 24
    assert scenario.simulation.start_date.isoformat() == "2025-05-05T00:00:00"


@pytest.mark.parametrize(
    "missing",
    ["missing.yaml", "scenarios/teaching/does_not_exist.yaml"],
)
@pytest.mark.usefixtures("empty_cwd")
def test_missing_path_still_raises(missing: str) -> None:
    with pytest.raises(FileNotFoundError, match=missing):
        cli.apply_overrides(missing, days=1, start=None)
