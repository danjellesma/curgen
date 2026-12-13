"""Tests for CLI options and commands.

This module tests the CURGen CLI functionality including argument parsing,
dry-run mode, and fidelity options.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from curgen import __version__
from curgen.cur2_files import cur2_parquet_files
from curgen.focus_files import focus_filename, focus_parquet_files

# Get the project root for scenario paths
PROJECT_ROOT = Path(__file__).parent.parent
SCENARIOS_DIR = PROJECT_ROOT / "scenarios" / "teaching"


class TestCLIHelp:
    """Test CLI help and version commands."""

    def test_help_shows_usage(self) -> None:
        """--help should display usage information."""
        result = subprocess.run(
            [sys.executable, "-m", "curgen.cli", "--help"],
            capture_output=True,
            text=True,
            cwd=PROJECT_ROOT,
        )
        assert result.returncode == 0
        assert "curgen" in result.stdout.lower()
        assert "run" in result.stdout

    def test_version_shows_version(self) -> None:
        """--version should display version information."""
        result = subprocess.run(
            [sys.executable, "-m", "curgen.cli", "--version"],
            capture_output=True,
            text=True,
            cwd=PROJECT_ROOT,
        )
        assert result.returncode == 0
        assert __version__ in result.stdout

    def test_run_help_shows_options(self) -> None:
        """run --help should show all available options."""
        result = subprocess.run(
            [sys.executable, "-m", "curgen.cli", "run", "--help"],
            capture_output=True,
            text=True,
            cwd=PROJECT_ROOT,
        )
        assert result.returncode == 0
        assert "--scenario" in result.stdout
        assert "--output" in result.stdout
        assert "--fidelity" in result.stdout
        assert "--dry-run" in result.stdout


class TestCLIDryRun:
    """Test CLI dry-run mode."""

    @pytest.fixture
    def scenario_path(self) -> str:
        """Get path to a test scenario."""
        path = SCENARIOS_DIR / "simple_lifecycle.yaml"
        if not path.exists():
            pytest.skip("Test scenario not found")
        return str(path)

    def test_dry_run_shows_configuration(self, scenario_path: str) -> None:
        """--dry-run should show configuration without running simulation."""
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "curgen.cli",
                "run",
                "--scenario",
                scenario_path,
                "--output",
                "/tmp/curgen-test",
                "--dry-run",
            ],
            capture_output=True,
            text=True,
            cwd=PROJECT_ROOT,
        )
        assert result.returncode == 0
        assert "dry run" in result.stdout.lower()
        assert "period" in result.stdout.lower()
        assert "output" in result.stdout.lower()

    def test_dry_run_with_fidelity_full(self, scenario_path: str) -> None:
        """--fidelity full reports hourly detail throughout."""
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "curgen.cli",
                "run",
                "--scenario",
                scenario_path,
                "--output",
                "/tmp/curgen-test",
                "--fidelity",
                "full",
                "--dry-run",
            ],
            capture_output=True,
            text=True,
            cwd=PROJECT_ROOT,
        )
        assert result.returncode == 0
        assert "fidelity" not in result.stdout.lower()  # the default is not mentioned

    def test_dry_run_with_fidelity_aggregated(self, scenario_path: str) -> None:
        """--fidelity aggregated reports the daily rollup and its window."""
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "curgen.cli",
                "run",
                "--scenario",
                scenario_path,
                "--output",
                "/tmp/curgen-test",
                "--fidelity",
                "aggregated",
                "--dry-run",
            ],
            capture_output=True,
            text=True,
            cwd=PROJECT_ROOT,
        )
        assert result.returncode == 0
        assert "fidelity     aggregated (daily rows before the last 7 days" in result.stdout.lower()


class TestCLIFidelityOption:
    """Test CLI --fidelity option."""

    def test_fidelity_accepts_full(self) -> None:
        """--fidelity should accept 'full' value."""
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "curgen.cli",
                "run",
                "--scenario",
                "nonexistent.yaml",
                "--fidelity",
                "full",
            ],
            capture_output=True,
            text=True,
            cwd=PROJECT_ROOT,
        )
        # Should fail with file not found, not invalid argument
        assert "invalid choice" not in result.stderr.lower()

    def test_fidelity_accepts_aggregated(self) -> None:
        """--fidelity should accept 'aggregated' value."""
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "curgen.cli",
                "run",
                "--scenario",
                "nonexistent.yaml",
                "--fidelity",
                "aggregated",
            ],
            capture_output=True,
            text=True,
            cwd=PROJECT_ROOT,
        )
        # Should fail with file not found, not invalid argument
        assert "invalid choice" not in result.stderr.lower()

    def test_fidelity_rejects_invalid(self) -> None:
        """--fidelity should reject invalid values."""
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "curgen.cli",
                "run",
                "--scenario",
                "test.yaml",
                "--fidelity",
                "invalid",
            ],
            capture_output=True,
            text=True,
            cwd=PROJECT_ROOT,
        )
        assert result.returncode != 0
        assert "invalid choice" in result.stderr.lower()


class TestCLIErrorHandling:
    """Test CLI error handling."""

    def test_missing_scenario_file_returns_error(self) -> None:
        """Missing scenario file should return error."""
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "curgen.cli",
                "run",
                "--scenario",
                "nonexistent_scenario.yaml",
            ],
            capture_output=True,
            text=True,
            cwd=PROJECT_ROOT,
        )
        assert result.returncode != 0
        assert "not found" in result.stderr.lower() or "error" in result.stderr.lower()

    def test_no_command_shows_help(self) -> None:
        """No command should show help text."""
        result = subprocess.run(
            [sys.executable, "-m", "curgen.cli"],
            capture_output=True,
            text=True,
            cwd=PROJECT_ROOT,
        )
        assert result.returncode == 0
        assert "usage" in result.stdout.lower() or "curgen" in result.stdout.lower()


class TestCLIOptInObservers:
    """Test CLI opt-in observer behavior."""

    @pytest.fixture
    def scenario_path(self) -> str:
        """Get path to a test scenario."""
        path = SCENARIOS_DIR / "simple_lifecycle.yaml"
        if not path.exists():
            pytest.skip("Test scenario not found")
        return str(path)

    def _find_run_dir(self, output_dir: Path) -> Path:
        """Find the timestamped run directory created by the CLI."""
        subdirs = [d for d in output_dir.iterdir() if d.is_dir()]
        assert len(subdirs) == 1, f"Expected 1 run directory, found {len(subdirs)}"
        return subdirs[0]

    def test_default_run_emits_billing_and_ground_truth_only(
        self, scenario_path: str, tmp_path: Path
    ) -> None:
        """Default simulation run should emit CUR, ground truth and the manifest."""
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "curgen.cli",
                "run",
                "--scenario",
                scenario_path,
                "--output",
                str(tmp_path),
            ],
            capture_output=True,
            text=True,
            cwd=PROJECT_ROOT,
        )
        assert result.returncode == 0

        run_dir = self._find_run_dir(tmp_path)
        assert (run_dir / "cur2").exists(), "cur2/ directory should exist"
        assert (run_dir / "ground_truth").exists(), "ground_truth/ directory should exist"
        assert (run_dir / "manifest.json").exists(), "manifest.json should exist"
        manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
        assert manifest["scenario_path"] == scenario_path

    def _run(self, scenario_path: str, output_dir: Path, *extra: str) -> str:
        """Run the CLI and assert it succeeded; return the run directory."""
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "curgen.cli",
                "run",
                "--scenario",
                scenario_path,
                "--output",
                str(output_dir),
                *extra,
            ],
            capture_output=True,
            text=True,
            cwd=PROJECT_ROOT,
        )
        assert result.returncode == 0, result.stderr
        return str(self._find_run_dir(output_dir))

    def test_no_ground_truth_skips_ground_truth_dir(
        self, scenario_path: str, tmp_path: Path
    ) -> None:
        """--no-ground-truth should emit CUR but no ground_truth/ directory."""
        run_dir = Path(self._run(scenario_path, tmp_path, "--no-ground-truth"))

        assert cur2_parquet_files(run_dir), "CUR parquet should still exist"
        assert not (run_dir / "ground_truth").exists(), "ground_truth/ should not be created"
        assert (run_dir / "manifest.json").exists(), "manifest.json should still be written"

    def test_no_ground_truth_reports_in_output(self, scenario_path: str, tmp_path: Path) -> None:
        """The run should state that ground truth was disabled."""
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "curgen.cli",
                "run",
                "--scenario",
                scenario_path,
                "--output",
                str(tmp_path),
                "--no-ground-truth",
            ],
            capture_output=True,
            text=True,
            cwd=PROJECT_ROOT,
        )
        assert result.returncode == 0, result.stderr
        assert "Ground truth off" in result.stdout

    def test_dry_run_reports_ground_truth_state(self, scenario_path: str) -> None:
        """--dry-run should preview whether ground truth will be written."""
        base = [sys.executable, "-m", "curgen.cli", "run", "--scenario", scenario_path, "--dry-run"]

        enabled = subprocess.run(base, capture_output=True, text=True, cwd=PROJECT_ROOT)
        assert enabled.returncode == 0, enabled.stderr
        assert "Ground truth" not in enabled.stdout  # on is the default; only "off" is shown

        disabled = subprocess.run(
            [*base, "--no-ground-truth"], capture_output=True, text=True, cwd=PROJECT_ROOT
        )
        assert disabled.returncode == 0, disabled.stderr
        assert "Ground truth off" in disabled.stdout

    def test_ground_truth_flag_overrides_scenario_opt_out(
        self, scenario_path: str, tmp_path: Path
    ) -> None:
        """--ground-truth should win over output.ground_truth_enabled: false."""
        cur_only = tmp_path / "cur_only.yaml"
        cur_only.write_text(
            Path(scenario_path).read_text(encoding="utf-8")
            + "\noutput:\n  ground_truth_enabled: false\n",
            encoding="utf-8",
        )

        # Scenario alone opts out.
        scenario_dir = tmp_path / "scenario_only"
        run_dir = Path(self._run(str(cur_only), scenario_dir))
        assert not (run_dir / "ground_truth").exists()

        # Explicit --ground-truth overrides the scenario.
        forced_dir = tmp_path / "forced"
        run_dir = Path(self._run(str(cur_only), forced_dir, "--ground-truth"))
        assert (run_dir / "ground_truth").exists(), "--ground-truth should force the answer key on"

    def test_cur_output_identical_with_and_without_ground_truth(
        self, scenario_path: str, tmp_path: Path
    ) -> None:
        """CUR rows must not depend on whether ground truth was emitted.

        This is the invariant that makes the flag safe: CUR is rendered from the
        interval ledger, so skipping the GroundTruthObserver must not change a
        single CUR row.
        """
        import duckdb

        with_dir = Path(self._run(scenario_path, tmp_path / "with"))
        without_dir = Path(self._run(scenario_path, tmp_path / "without", "--no-ground-truth"))

        def summarize(run_dir: Path) -> tuple[int, float]:
            files = ", ".join(f"'{path}'" for path in cur2_parquet_files(run_dir))
            (row,) = duckdb.execute(
                "SELECT count(*), sum(line_item_unblended_cost) "
                f"FROM read_parquet([{files}], hive_partitioning=false)"
            ).fetchall()
            return int(row[0]), float(row[1] or 0.0)

        assert summarize(with_dir) == summarize(without_dir)


class TestManifestOutputBlock:
    """The manifest's ``output`` block records the effective output configuration."""

    @pytest.fixture
    def scenario_path(self) -> str:
        """Get path to a test scenario."""
        path = SCENARIOS_DIR / "simple_lifecycle.yaml"
        if not path.exists():
            pytest.skip("Test scenario not found")
        return str(path)

    def _run(self, scenario_path: str, output_dir: Path, *extra: str) -> Path:
        """Run the CLI and assert it succeeded; return the run directory."""
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "curgen.cli",
                "run",
                "--scenario",
                scenario_path,
                "--output",
                str(output_dir),
                *extra,
            ],
            capture_output=True,
            text=True,
            cwd=PROJECT_ROOT,
        )
        assert result.returncode == 0, result.stderr
        subdirs = [d for d in output_dir.iterdir() if d.is_dir()]
        assert len(subdirs) == 1, f"Expected 1 run directory, found {len(subdirs)}"
        return subdirs[0]

    def _manifest(self, run_dir: Path) -> dict:
        return json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))

    def _focus_files(self, run_dir: Path) -> list[str]:
        """FOCUS files as sorted run-relative POSIX paths, straight from disk."""
        return [path.relative_to(run_dir).as_posix() for path in focus_parquet_files(run_dir)]

    def test_default_run_records_effective_defaults(
        self, scenario_path: str, tmp_path: Path
    ) -> None:
        """A default run reports the config defaults, with no FOCUS output."""
        run_dir = self._run(scenario_path, tmp_path)
        output = self._manifest(run_dir)["output"]

        assert output == {
            "ground_truth_enabled": True,
            "cur": {
                "aggregation_enabled": False,
                "hourly_window_days": 7,
                "compression": "zstd",
            },
            "focus_enabled": False,
            "focus_versions": [],
            "focus_granularity": None,
            "split_cost_allocation": False,
            "focus_files": [],
        }

    def test_no_ground_truth_is_recorded(self, scenario_path: str, tmp_path: Path) -> None:
        """--no-ground-truth flips the manifest flag without touching anything else."""
        run_dir = self._run(scenario_path, tmp_path, "--no-ground-truth")
        output = self._manifest(run_dir)["output"]

        assert output["ground_truth_enabled"] is False
        assert output["focus_enabled"] is False
        assert output["focus_versions"] == []
        assert output["focus_granularity"] is None
        assert output["split_cost_allocation"] is False
        assert output["focus_files"] == []

    def test_fidelity_aggregated_is_recorded(self, scenario_path: str, tmp_path: Path) -> None:
        """--fidelity aggregated is reflected in cur, with the configured window."""
        run_dir = self._run(scenario_path, tmp_path, "--fidelity", "aggregated")
        output = self._manifest(run_dir)["output"]

        assert output["cur"] == {
            "aggregation_enabled": True,
            "hourly_window_days": 7,
            "compression": "zstd",
        }

    def test_focus_is_recorded_with_default_version(
        self, scenario_path: str, tmp_path: Path
    ) -> None:
        """--focus records the version written and the files it wrote."""
        run_dir = self._run(scenario_path, tmp_path, "--focus")
        output = self._manifest(run_dir)["output"]

        assert output["focus_enabled"] is True
        assert output["focus_versions"] == ["1.5"]
        assert output["focus_granularity"] == "hourly"
        assert output["focus_files"] == self._focus_files(run_dir)
        assert output["focus_files"], "a focused run should list its FOCUS parquet files"
        assert all((run_dir / path).is_file() for path in output["focus_files"])
        assert all(Path(path).name == focus_filename("1.5") for path in output["focus_files"])

    def test_focus_granularity_implies_focus(self, scenario_path: str, tmp_path: Path) -> None:
        """--focus-granularity daily alone turns FOCUS on and is recorded."""
        run_dir = self._run(scenario_path, tmp_path, "--focus-granularity", "daily")
        output = self._manifest(run_dir)["output"]

        assert output["focus_enabled"] is True
        assert output["focus_versions"] == ["1.5"]
        assert output["focus_granularity"] == "daily"
        assert output["focus_files"] == self._focus_files(run_dir)

    def test_no_focus_wins_over_focus_granularity(self, scenario_path: str, tmp_path: Path) -> None:
        """--no-focus still disables FOCUS, so granularity is reported as null."""
        run_dir = self._run(scenario_path, tmp_path, "--focus-granularity", "daily", "--no-focus")
        output = self._manifest(run_dir)["output"]

        assert output["focus_enabled"] is False
        assert output["focus_versions"] == []
        assert output["focus_granularity"] is None
        assert output["focus_files"] == []

    def test_split_cost_allocation_flag_is_recorded(
        self, scenario_path: str, tmp_path: Path
    ) -> None:
        """--split-cost-allocation turns split cost rows on and is recorded."""
        run_dir = self._run(scenario_path, tmp_path, "--split-cost-allocation")
        output = self._manifest(run_dir)["output"]

        assert output["split_cost_allocation"] is True
        # It is a CUR-only feature: the other output switches are untouched.
        assert output["focus_enabled"] is False
        assert output["cur"]["aggregation_enabled"] is False

    def test_no_split_cost_allocation_flag_is_recorded(
        self, scenario_path: str, tmp_path: Path
    ) -> None:
        """--no-split-cost-allocation forces it off and is recorded as false."""
        run_dir = self._run(scenario_path, tmp_path, "--no-split-cost-allocation")
        output = self._manifest(run_dir)["output"]

        assert output["split_cost_allocation"] is False

    def test_no_split_cost_allocation_beats_the_scenario(
        self, scenario_path: str, tmp_path: Path
    ) -> None:
        """A scenario that enables split cost is overridden by --no-split-cost-allocation."""
        scenario = tmp_path / "split_scenario.yaml"
        scenario.write_text(
            Path(scenario_path).read_text(encoding="utf-8")
            + "\noutput:\n  split_cost_allocation: true\n",
            encoding="utf-8",
        )

        default_run = self._run(str(scenario), tmp_path / "default")
        assert self._manifest(default_run)["output"]["split_cost_allocation"] is True

        overridden = self._run(str(scenario), tmp_path / "overridden", "--no-split-cost-allocation")
        assert self._manifest(overridden)["output"]["split_cost_allocation"] is False

    def test_focus_version_implies_focus(self, scenario_path: str, tmp_path: Path) -> None:
        """--focus-version 1.4 alone turns FOCUS on and records that version."""
        run_dir = self._run(scenario_path, tmp_path, "--focus-version", "1.4")
        output = self._manifest(run_dir)["output"]

        assert output["focus_enabled"] is True
        assert output["focus_versions"] == ["1.4"]
        assert output["focus_files"] == self._focus_files(run_dir)
        assert all(Path(path).name == focus_filename("1.4") for path in output["focus_files"])

    def test_multiple_focus_versions_are_canonical(
        self, scenario_path: str, tmp_path: Path
    ) -> None:
        """Repeated --focus-version values are reported once each, in canonical order."""
        run_dir = self._run(
            scenario_path, tmp_path, "--focus-version", "1.5", "--focus-version", "1.4"
        )
        output = self._manifest(run_dir)["output"]

        assert output["focus_enabled"] is True
        assert output["focus_versions"] == ["1.4", "1.5"]
        files = output["focus_files"]
        assert files == self._focus_files(run_dir)
        assert files == sorted(files)
        assert all((run_dir / path).is_file() for path in files)
        partitions = {Path(path).parent for path in files}
        for version in ("1.4", "1.5"):
            per_version = [path for path in files if Path(path).name == focus_filename(version)]
            assert per_version, f"expected files for version {version}"
            assert {Path(path).parent for path in per_version} == partitions

    def test_no_focus_wins_over_focus_version(self, scenario_path: str, tmp_path: Path) -> None:
        """--no-focus still disables FOCUS, so the manifest reports no versions or files."""
        run_dir = self._run(scenario_path, tmp_path, "--focus-version", "1.4", "--no-focus")
        output = self._manifest(run_dir)["output"]

        assert output["focus_enabled"] is False
        assert output["focus_versions"] == []
        assert output["focus_files"] == []

    def test_scenario_focus_settings_are_recorded(self, scenario_path: str, tmp_path: Path) -> None:
        """A scenario that enables FOCUS is recorded with no CLI flags at all."""
        scenario = tmp_path / "focus_scenario.yaml"
        scenario.write_text(
            Path(scenario_path).read_text(encoding="utf-8")
            + '\noutput:\n  focus_enabled: true\n  focus_versions: ["1.4"]\n'
            + "  focus_granularity: daily\n",
            encoding="utf-8",
        )

        run_dir = self._run(str(scenario), tmp_path / "output")
        output = self._manifest(run_dir)["output"]

        assert output["focus_enabled"] is True
        assert output["focus_versions"] == ["1.4"]
        assert output["focus_granularity"] == "daily"
        assert output["focus_files"] == self._focus_files(run_dir)
        assert all(Path(path).name == focus_filename("1.4") for path in output["focus_files"])
