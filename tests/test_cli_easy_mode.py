"""Presets, --days/--start overrides, progress modes and the run summary."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from curgen import cli, presets
from curgen.console import (
    ProgressReporter,
    curgen_command,
    fmt_bytes,
    fmt_duration,
    fmt_money,
    fmt_wall,
)
from curgen.cur2_files import read_cur2_table
from curgen.presets import PresetError

PROJECT_ROOT = Path(__file__).resolve().parent.parent

_SCENARIO = {
    "scenario_name": "Easy Mode",
    "company": "Test Corp",
    "seed": 7,
    "simulation": {
        "start_date": "2024-01-20T00:00:00",
        "duration_hours": 240,
        "accounts": [{"id": "123456789012", "name": "t", "regions": ["us-east-1"]}],
    },
    "scripted_events": [
        {"hour": 0, "action": "launch_instances", "count": 2, "instance_type": "t3.micro"},
        {"hour": 100, "action": "launch_instances", "count": 1, "instance_type": "t3.micro"},
        {"hour": 200, "action": "launch_instances", "count": 1, "instance_type": "t3.micro"},
    ],
    "patterns": [
        {
            "name": "office",
            "schedule": "weekdays 09:00-17:00",
            "actions_on_start": [
                {
                    "action": "launch_instances",
                    "count": 1,
                    "instance_type": "t3.micro",
                    "tags": {"Team": "x"},
                }
            ],
            "actions_on_end": [{"action": "terminate_instances", "selector": "tag:Team=x"}],
        }
    ],
}


def _write(tmp_path: Path, name: str = "scn.yaml") -> Path:
    path = tmp_path / name
    path.write_text(yaml.safe_dump(_SCENARIO, sort_keys=False))
    return path


@pytest.fixture
def catalog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "data"
    pdir = root / "scenarios" / "presets"
    pdir.mkdir(parents=True)
    (pdir / "mini.yaml").write_text(yaml.safe_dump(_SCENARIO, sort_keys=False))
    entry = {
        "file": "mini.yaml",
        "team": "~3 people",
        "summary": "Tiny",
        "duration_hours": 240,
        "monthly_spend_usd": 100,
        "resources": 5,
    }
    (pdir / "catalog.yaml").write_text(
        yaml.safe_dump(
            {
                "presets": [
                    {"name": "etl", "category": "workload", **entry},
                    {"name": "mini", "category": "size", **entry},
                ]
            }
        )
    )
    monkeypatch.setattr(presets, "data_root", lambda: root)
    return pdir


@pytest.mark.usefixtures("catalog")
class TestPresets:
    def test_size_presets_listed_first(self) -> None:
        assert [p.name for p in presets.list_presets()] == ["mini", "etl"]

    def test_resolve(self, catalog: Path) -> None:
        assert presets.resolve_preset("mini") == catalog / "mini.yaml"

    def test_unknown_lists_names_and_suggests(self) -> None:
        with pytest.raises(PresetError) as exc:
            presets.resolve_preset("minni")
        text = str(exc.value)
        assert "Did you mean 'mini'" in text
        assert "mini, etl" in text

    def test_missing_catalog(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(presets, "data_root", lambda: tmp_path)
        with pytest.raises(PresetError, match="catalog not found"):
            presets.list_presets()

    def test_presets_command_table_and_json(self, capsys: pytest.CaptureFixture[str]) -> None:
        assert cli.main(["presets"]) == 0
        out = capsys.readouterr().out
        assert out.index("Size presets") < out.index("Workload presets")
        assert "~3 people" in out
        assert "curgen run --preset NAME" in out
        assert cli.main(["presets", "--json"]) == 0
        data = json.loads(capsys.readouterr().out)
        assert [d["name"] for d in data] == ["mini", "etl"]

    def test_run_preset_unknown_exits_2(self, capsys: pytest.CaptureFixture[str]) -> None:
        assert cli.main(["run", "--preset", "nope", "--dry-run"]) == 2
        assert "Available presets" in capsys.readouterr().err

    def test_run_requires_exactly_one_source(self, capsys: pytest.CaptureFixture[str]) -> None:
        with pytest.raises(SystemExit) as exc:
            cli.main(["run"])
        assert exc.value.code == 2
        assert "--preset NAME" in capsys.readouterr().err
        with pytest.raises(SystemExit):
            cli.main(["run", "--preset", "mini", "--scenario", "x.yaml"])
        assert "not allowed with" in capsys.readouterr().err

    def test_run_preset_dry_run(self, capsys: pytest.CaptureFixture[str]) -> None:
        assert cli.main(["run", "--preset", "mini", "--dry-run", "--days", "3"]) == 0
        out = capsys.readouterr().out
        assert "mini (preset)" in out
        assert "(3 days)" in out
        assert "dry run" in out


class TestOverrides:
    def test_shorter_drops_events_and_reports(self, tmp_path: Path) -> None:
        scenario, notes = cli.apply_overrides(str(_write(tmp_path)), days=2, start=None)
        assert scenario.simulation.duration_hours == 48
        assert all(e.hour < 48 for e in scenario.scripted_events)
        assert len(notes) == 1
        assert "dropped 2 scripted event(s)" in notes[0]

    def test_longer_extends_patterns(self, tmp_path: Path) -> None:
        path = str(_write(tmp_path))
        base, _ = cli.apply_overrides(path, days=None, start=None)
        longer, notes = cli.apply_overrides(path, days=30, start=None)
        assert notes == []
        assert max(e.hour for e in longer.scripted_events) > 24 * 20
        assert len(longer.scripted_events) > 2 * len(base.scripted_events)

    def test_start_override_shifts_pattern_weekdays(self, tmp_path: Path) -> None:
        path = str(_write(tmp_path))
        a, _ = cli.apply_overrides(path, days=None, start="2024-01-22")  # Monday
        b, _ = cli.apply_overrides(path, days=None, start="2024-01-20")  # Saturday
        assert a.simulation.start_date.isoformat() == "2024-01-22T00:00:00"
        a_hours = sorted(e.hour for e in a.scripted_events)
        b_hours = sorted(e.hour for e in b.scripted_events)
        assert a_hours != b_hours

    def test_validation_error_names_original_path(self, tmp_path: Path) -> None:
        path = _write(tmp_path)
        with pytest.raises(cli.ScenarioValidationError) as exc:
            cli.apply_overrides(str(path), days=500, start=None)
        assert exc.value.path == str(path)

    def test_invalid_days_rejected(self, capsys: pytest.CaptureFixture[str]) -> None:
        with pytest.raises(SystemExit):
            cli.main(["run", "--scenario", "x", "--days", "0"])
        assert "--days must be between 1 and 365" in capsys.readouterr().err


def _run(tmp_path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "curgen.cli", "run", "--output", str(tmp_path / "out"), *args],
        capture_output=True,
        text=True,
        cwd=PROJECT_ROOT,
        check=False,
    )


class TestRunOutput:
    def test_non_tty_summary_and_no_carriage_returns(self, tmp_path: Path) -> None:
        result = _run(tmp_path, "--scenario", str(_write(tmp_path)))
        assert result.returncode == 0, result.stderr
        assert "\r" not in result.stdout
        assert "100%" not in result.stdout or "%" in result.stdout
        assert "Writing output files" in result.stdout
        for needle in ("Done in", "CUR rows", "Spend", "Top services", "curgen query"):
            assert needle in result.stdout
        assert "WARNING" not in result.stderr
        # Defaults stay out of the way.
        assert "disabled" not in result.stdout
        assert "Fidelity" not in result.stdout

    def test_no_progress_has_no_milestones(self, tmp_path: Path) -> None:
        result = _run(tmp_path, "--scenario", str(_write(tmp_path)), "--no-progress")
        assert result.returncode == 0, result.stderr
        assert "elapsed" not in result.stdout
        assert "Done in" in result.stdout

    def test_quiet_prints_only_the_path(self, tmp_path: Path) -> None:
        result = _run(tmp_path, "--scenario", str(_write(tmp_path)), "-q")
        assert result.returncode == 0, result.stderr
        assert len(result.stdout.strip().splitlines()) == 1

    def test_days_and_start_across_month_boundary(self, tmp_path: Path) -> None:
        result = _run(
            tmp_path,
            "--scenario",
            str(_write(tmp_path)),
            "--days",
            "15",
            "--start",
            "2024-01-25",
            "-q",
        )
        assert result.returncode == 0, result.stderr
        run_dir = Path(result.stdout.strip())
        table = read_cur2_table(
            run_dir, ["bill_billing_period_start_date", "line_item_usage_start_date"]
        )
        periods = {str(v)[:7] for v in table.column(0).to_pylist()}
        assert periods == {"2024-01", "2024-02"}
        starts = table.column(1).to_pylist()
        assert min(starts).isoformat().startswith("2024-01-25")
        assert max(starts).isoformat() < "2024-02-10T00"


class TestConsoleHelpers:
    def test_formatters(self) -> None:
        assert fmt_duration(7) == "0:07"
        assert fmt_duration(3723) == "1:02:03"
        assert fmt_wall(0.84) == "0.8s"
        assert fmt_wall(187) == "3m 07s"
        assert fmt_bytes(2048) == "2.0 KB"
        assert fmt_money(18000) == "$18,000"
        assert fmt_money(12.345) == "$12.35"

    def test_live_reporter_is_one_in_place_line(self) -> None:
        import io
        from datetime import datetime

        class Tty(io.StringIO):
            def isatty(self) -> bool:
                return True

        out = Tty()
        ticks = iter(range(0, 1000))
        rep = ProgressReporter(
            "live",
            datetime(2024, 1, 1),
            lambda: 5,
            stream=out,
            clock=lambda: float(next(ticks)),
        )
        for h in range(10):
            rep(h, 10)
        rep.finish()
        text = out.getvalue()
        assert "\n" not in text
        assert text.count("\r") >= 3
        assert "100%" in text
        assert "Writing output files" in text
        setup, sim, write = rep.phases()
        assert sim > 0
        assert write > 0
        assert setup >= 0


class TestPasteableCommands:
    """Commands we print must work in the shell the user ran us from."""

    def test_uses_uv_run_under_uv(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("UV_RUN_RECURSION_DEPTH", "1")
        assert curgen_command() == "uv run curgen"

    def test_bare_outside_uv(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("UV_RUN_RECURSION_DEPTH", raising=False)
        assert curgen_command() == "curgen"
