"""``curgen`` argument handling, exit codes, and which files each flag writes."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from curgen import __version__
from curgen.cur2_files import cur2_parquet_files
from curgen.director import FluxDirector
from curgen.focus_files import focus_filename, focus_parquet_files
from tests.cli_helpers import TEACHING_DIR, read_manifest, run_cli, simulate, write_scenario

SCENARIO = TEACHING_DIR / "simple_lifecycle.yaml"


def test_module_entry_point_reports_its_version() -> None:
    """The one test of ``python -m``; the rest call ``main`` in this process."""
    result = subprocess.run(
        [sys.executable, "-m", "curgen.cli", "--version"], capture_output=True, text=True
    )
    assert result.returncode == 0
    assert __version__ in result.stdout


def test_bare_command_shows_the_quick_start() -> None:
    result = run_cli()
    assert result.code == 0
    for command in ("presets", "run --preset", "new", "query"):
        assert f"curgen {command}" in result.out


class TestUsageErrors:
    """A bad argument exits 2 and names the argument, before anything is written."""

    @pytest.mark.parametrize(
        ("args", "message"),
        [
            (["run"], "--preset NAME"),
            (["run", "--preset", "solo", "--scenario", "x.yaml"], "not allowed with"),
            (["run", "--scenario", "x", "--days", "0"], "--days must be between 1 and 365"),
            (["run", "--scenario", "x", "--days", "366"], "--days must be between 1 and 365"),
            (["run", "--scenario", "x", "--start", "03/01/2024"], "--start must be a date"),
            (["run", "--scenario", "x", "--start", "2024-02-30"], "--start must be a date"),
            (["run", "--scenario", "x", "--jobs", "0"], "--jobs: worker count must be"),
            (["run", "--scenario", "x", "--fidelity", "daily"], "invalid choice"),
            (["run", "--scenario", "x", "--cur-granularity", "weekly"], "invalid choice"),
            (["run", "--scenario", "x", "--focus-version", "1.3"], "invalid choice"),
            (["run", "--scenario", "x", "--cadence", "office"], "invalid choice"),
            (["run", "--preset", "strtup"], "Did you mean 'startup'"),
            (["new", "--force"], "give a TEMPLATE"),
            (["new", "blank", "--json"], "--json only applies when listing"),
        ],
        ids=lambda value: " ".join(value) if isinstance(value, list) else "",
    )
    def test_exit_2(self, args: list[str], message: str) -> None:
        result = run_cli(*args)
        assert result.code == 2
        assert message in result.err
        assert result.out == ""


class TestRunFailures:
    """A failure while running exits 1 with an ``Error:`` line instead of a traceback."""

    @pytest.fixture
    def broken_director(self, monkeypatch: pytest.MonkeyPatch, request: Any) -> None:
        def fail(*_args: Any, **_kwargs: Any) -> None:
            raise request.param[1]

        monkeypatch.setattr(FluxDirector, request.param[0], fail)

    @pytest.mark.parametrize(
        ("broken_director", "message"),
        [
            (("__init__", FileNotFoundError("p.json")), "Error: Pricing data not found: p.json"),
            (("__init__", ValueError("bad")), "Error: Failed to initialize director: bad"),
            (("run", RuntimeError("boom")), "Error: Simulation failed: boom"),
        ],
        indirect=["broken_director"],
    )
    @pytest.mark.usefixtures("broken_director")
    def test_exit_1(self, tmp_path: Path, message: str) -> None:
        result = run_cli("run", "--scenario", SCENARIO, "--output", tmp_path)
        assert result.code == 1
        assert message in result.err
        assert "Traceback" not in result.err
        assert "Done in" not in result.out


class TestDryRun:
    @pytest.mark.parametrize(
        ("flags", "shown", "not_shown"),
        [
            ([], ["2024-01-01 to 2024-01-08 (7 days)"], ["Fidelity", "FOCUS", "Ground truth"]),
            (["--fidelity", "full"], [], ["Fidelity"]),
            (["--fidelity", "aggregated"], ["Fidelity", "before the last 7 days"], []),
            (["--cur-granularity", "daily"], ["Fidelity", "daily rows throughout"], []),
            (["--no-ground-truth"], ["Ground truth off"], []),
            (["--focus-version", "1.5", "--focus-version", "1.4"], ["v1.4, v1.5"], ["daily"]),
            (["--focus-granularity", "daily"], ["v1.5", "daily rows"], []),
            (["--seed", "9"], ["Seed         9"], []),
        ],
        ids=lambda value: " ".join(value) if isinstance(value, list) else "",
    )
    def test_header_shows_only_settings_that_differ(
        self, tmp_path: Path, flags: list[str], shown: list[str], not_shown: list[str]
    ) -> None:
        output = tmp_path / "out"
        result = run_cli("run", "--scenario", SCENARIO, "--output", output, "--dry-run", *flags)
        assert result.code == 0
        assert [text for text in ("dry run", *shown) if text not in result.out] == []
        assert [text for text in not_shown if text in result.out] == []
        assert not output.exists()


_DEFAULT_OUTPUT: dict[str, Any] = {
    "ground_truth_enabled": True,
    "cur": {"aggregation_enabled": False, "hourly_window_days": 7, "compression": "zstd"},
    "focus_enabled": False,
    "focus_versions": [],
    "focus_granularity": None,
    "split_cost_allocation": False,
}
_AGGREGATED = {"cur": _DEFAULT_OUTPUT["cur"] | {"aggregation_enabled": True}}
_DAILY = {"cur": _DEFAULT_OUTPUT["cur"] | {"granularity": "daily"}}
_FOCUS = {
    "focus": {"compression": "zstd"},
    "focus_enabled": True,
    "focus_versions": ["1.5"],
    "focus_granularity": "hourly",
}
_EVERYTHING_ON = {
    "ground_truth_enabled": False,
    "cur": {"aggregation_enabled": True},
    "focus": {"compression": "snappy"},
    "focus_enabled": True,
    "focus_versions": ["1.4"],
    "focus_granularity": "daily",
    "split_cost_allocation": True,
}


@pytest.mark.parametrize(
    ("scenario_output", "flags", "expected"),
    [
        ({}, "", {}),
        ({}, "--no-ground-truth", {"ground_truth_enabled": False}),
        ({}, "--fidelity aggregated", _AGGREGATED),
        ({}, "--cur-granularity daily", _DAILY),
        (
            {"cur": {"granularity": "daily"}},
            "--cur-granularity hourly",
            {},
        ),
        ({}, "--split-cost-allocation", {"split_cost_allocation": True}),
        ({}, "--focus", _FOCUS),
        ({}, "--focus-granularity daily", _FOCUS | {"focus_granularity": "daily"}),
        ({}, "--focus-version 1.4", _FOCUS | {"focus_versions": ["1.4"]}),
        (
            {},
            "--focus-version 1.5 --focus-version 1.4 --focus-version 1.5",
            _FOCUS | {"focus_versions": ["1.4", "1.5"]},
        ),
        ({}, "--focus-version 1.4 --focus-granularity daily --no-focus", {}),
        (
            _EVERYTHING_ON,
            "",
            _AGGREGATED
            | {
                "ground_truth_enabled": False,
                "focus": {"compression": "snappy"},
                "focus_enabled": True,
                "focus_versions": ["1.4"],
                "focus_granularity": "daily",
                "split_cost_allocation": True,
            },
        ),
        (
            _EVERYTHING_ON,
            "--ground-truth --fidelity full --no-focus --no-split-cost-allocation",
            {},
        ),
    ],
    ids=lambda value: value if isinstance(value, str) else "",
)
def test_flags_beat_the_scenario_and_are_recorded(
    tmp_path: Path, scenario_output: dict[str, Any], flags: str, expected: dict[str, Any]
) -> None:
    """The manifest's ``output`` block states the effective settings and the files on disk."""
    scenario = write_scenario(tmp_path / "scenario.yaml", SCENARIO, output=scenario_output)
    run_dir = simulate(scenario, tmp_path / "out", *flags.split())
    manifest = read_manifest(run_dir)
    output = manifest["output"]
    files = output.pop("focus_files")

    assert output == _DEFAULT_OUTPUT | expected
    assert files == [f.relative_to(run_dir).as_posix() for f in focus_parquet_files(run_dir)]
    assert sorted(Path(f).name for f in files) == [
        focus_filename(version, output["focus"]["compression"])
        for version in output["focus_versions"]
    ]
    assert (run_dir / "ground_truth").exists() == output["ground_truth_enabled"]
    assert (run_dir / "focus").exists() == output["focus_enabled"]
    assert cur2_parquet_files(run_dir)
    assert manifest["scenario_path"] == str(scenario)


def test_ground_truth_and_focus_never_change_the_bill(tmp_path: Path) -> None:
    """Both are extra renderings of the same ledger, so turning them on must be free."""

    def cur_bytes(name: str, *flags: str) -> list[bytes]:
        run_dir = simulate(SCENARIO, tmp_path / name, *flags)
        return [f.read_bytes() for f in cur2_parquet_files(run_dir)]

    bare = cur_bytes("bare", "--no-ground-truth")
    assert bare
    assert cur_bytes("ground_truth", "--ground-truth") == bare
    assert cur_bytes("focus", "--no-ground-truth", "--focus") == bare


def test_seed_flag_replaces_the_scenario_seed(tmp_path: Path) -> None:
    flagged = simulate(SCENARIO, tmp_path / "flag", "--seed", "7")
    scenario = write_scenario(tmp_path / "seven.yaml", SCENARIO, seed=7)
    declared = simulate(scenario, tmp_path / "declared")
    default = simulate(SCENARIO, tmp_path / "default")

    def rows(run_dir: Path) -> list[bytes]:
        return [f.read_bytes() for f in cur2_parquet_files(run_dir)]

    assert read_manifest(flagged)["seed"] == 7
    assert rows(flagged) == rows(declared)
    assert rows(flagged) != rows(default)


def test_cadence_flag_replaces_the_scenario_profile(tmp_path: Path) -> None:
    """``business`` also turns demand on; ``none`` switches back to the three-block curve."""
    functions = [
        {"hour": 0, "action": "create_functions", "count": 1, "invocations_per_hour": 100000}
    ]

    def bill(name: str, demand: dict[str, Any], *flags: str) -> list[bytes]:
        path = write_scenario(
            tmp_path / f"{name}.yaml", SCENARIO, scripted_events=functions, demand=demand
        )
        return [f.read_bytes() for f in cur2_parquet_files(simulate(path, tmp_path / name, *flags))]

    business = {"enabled": True, "cadence": {"profile": "business"}}
    declared = bill("declared", business)
    assert bill("flag", {"enabled": False}, "--cadence", "business") == declared
    without = bill("without", {"enabled": True, "cadence": {"profile": "none"}})
    assert bill("removed", business, "--cadence", "none") == without
    assert declared != without
