"""Presets, --days/--start overrides, progress modes and the run summary."""

from __future__ import annotations

import io
import json
from datetime import datetime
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
from tests.cli_helpers import TEACHING_DIR, read_manifest, run_cli, simulate, write_scenario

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


@pytest.fixture
def scenario_path(tmp_path: Path) -> Path:
    return write_scenario(tmp_path / "scn.yaml", _SCENARIO)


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

    def test_presets_command_table_and_json(self, capsys: pytest.CaptureFixture[str]) -> None:
        assert cli.main(["presets"]) == 0
        out = capsys.readouterr().out
        assert out.index("Size presets") < out.index("Workload presets")
        assert "~3 people" in out
        assert "curgen run --preset NAME" in out
        assert cli.main(["presets", "--json"]) == 0
        data = json.loads(capsys.readouterr().out)
        assert [d["name"] for d in data] == ["mini", "etl"]

    def test_run_preset_dry_run(self, capsys: pytest.CaptureFixture[str]) -> None:
        assert cli.main(["run", "--preset", "mini", "--dry-run", "--days", "3"]) == 0
        out = capsys.readouterr().out
        assert "mini (preset)" in out
        assert "(3 days)" in out
        assert "dry run" in out


def _event_hours(path: Path, *, days: int | None = None, start: str | None = None) -> list[int]:
    """Hours of every scripted event once patterns are compiled."""
    scenario, _ = cli.apply_overrides(str(path), days=days, start=start)
    return [event.hour for event in scenario.scripted_events]


class TestOverrides:
    """``--days`` and ``--start`` apply before patterns compile, not after."""

    def test_no_override_keeps_the_scenario(self, scenario_path: Path) -> None:
        """The run starts on a Saturday, so the office opens on days 2 to 6 and on day 9."""
        office = [day * 24 + hour for day in (2, 3, 4, 5, 6, 9) for hour in (9, 17)]
        assert _event_hours(scenario_path) == sorted([0, 100, 200, *office])

    def test_shorter_run_drops_what_no_longer_fits_and_says_so(self, tmp_path: Path) -> None:
        anomalies = [
            {
                "name": name,
                "day": day,
                "hour": 0,
                "description": "d",
                "severity": "low",
                "events": [{"action": "launch_instances"}],
            }
            for name, day in (("kept", 3), ("dropped", 4))
        ]
        path = write_scenario(tmp_path / "scn.yaml", _SCENARIO, anomalies=anomalies)
        scenario, notes = cli.apply_overrides(str(path), days=4, start=None)
        assert scenario.simulation.duration_hours == 96
        assert [a.name for a in scenario.anomalies] == ["kept"]
        assert [e.hour for e in scenario.scripted_events] == [0, 57, 65, 72, 81, 89]
        (note,) = notes
        assert note == "--days 4 dropped 2 scripted events, 1 anomaly starting past the new end"

    def test_shorter_run_drops_later_flows_and_subscriptions(self, tmp_path: Path) -> None:
        """Each kind has one entry in the last hour that fits and one just past it."""
        starts = {"kept": 95, "dropped": 96}
        flows = [
            {
                "name": f"flow-{name}",
                "from_selector": "resource_type=ec2",
                "to_selector": "resource_type=ec2",
                "gb_per_hour": 1,
                "start_hour": hour,
            }
            for name, hour in starts.items()
        ]
        subscriptions = [
            {
                "name": name,
                "product_name": "p",
                "seller": "s",
                "hourly_fee": "1",
                "start_hour": hour,
            }
            for name, hour in starts.items()
        ]
        path = write_scenario(
            tmp_path / "scn.yaml",
            _SCENARIO,
            traffic={"inter_az": flows},
            marketplace_subscriptions=subscriptions,
        )
        scenario, (note,) = cli.apply_overrides(str(path), days=4, start=None)
        assert scenario.traffic is not None
        assert [flow.name for flow in scenario.traffic.inter_az] == ["flow-kept"]
        assert [s.name for s in scenario.marketplace_subscriptions] == ["kept"]
        assert "1 traffic flow, 1 Marketplace subscription starting past" in note

    def test_longer_run_extends_patterns_to_the_new_end(self, scenario_path: Path) -> None:
        _, notes = cli.apply_overrides(str(scenario_path), days=30, start=None)
        assert notes == []
        # Day 27 is Friday 16 February, the last weekday before the run ends on Sunday.
        assert _event_hours(scenario_path, days=30)[-2:] == [27 * 24 + 9, 27 * 24 + 17]

    def test_new_start_date_moves_the_weekdays(self, scenario_path: Path) -> None:
        """Starting on a Monday, the office opens on day 0 instead of day 2."""
        assert _event_hours(scenario_path, start="2024-01-22")[:3] == [0, 9, 17]
        scenario, _ = cli.apply_overrides(str(scenario_path), days=None, start="2024-01-22")
        assert scenario.simulation.start_date == datetime(2024, 1, 22)

    def test_validation_error_names_the_users_file(self, tmp_path: Path) -> None:
        """The patched copy lives in a temporary directory the user never sees."""
        path = write_scenario(tmp_path / "scn.yaml", _SCENARIO, seed="x")
        with pytest.raises(cli.ScenarioValidationError) as exc:
            cli.apply_overrides(str(path), days=5, start=None)
        assert exc.value.path == str(path)

    @pytest.mark.parametrize(
        ("content", "message"), [("{", "Invalid YAML syntax"), ("company: x", "Field required")]
    )
    def test_malformed_scenario_is_reported_as_usual(
        self, tmp_path: Path, content: str, message: str
    ) -> None:
        path = tmp_path / "scn.yaml"
        path.write_text(content)
        result = run_cli("run", "--scenario", path, "--days", "5", "--output", tmp_path / "out")
        assert result.code == 1
        assert message in result.err


class TestRunOutput:
    def test_summary_when_not_a_terminal(self, scenario_path: Path, tmp_path: Path) -> None:
        """Piped output is plain lines, and the spend shown is the bill's own total."""
        result = run_cli("run", "--scenario", scenario_path, "--output", tmp_path / "out")
        assert result.code == 0
        assert result.err == ""
        assert "\r" not in result.out
        assert "Writing output files" in result.out
        assert "curgen query" in result.out

        (run_dir,) = (tmp_path / "out").iterdir()
        costs = read_cur2_table(run_dir, ["line_item_unblended_cost"])
        total = sum(costs.column(0).to_pylist())
        summary = {line.split()[0]: line for line in result.out.splitlines() if line.strip()}
        assert f"{fmt_money(total)} total" in summary["Spend"]
        assert f"{fmt_money(total / 240 * 730)}/month" in summary["Spend"]
        assert f"{costs.num_rows:,}" in summary["CUR"]
        assert summary["Resources"].split()[-1] == str(
            read_manifest(run_dir)["total_resources_created"]
        )
        assert "(100%)" in summary["Top"]

    def test_no_progress_and_quiet(self, scenario_path: Path, tmp_path: Path) -> None:
        run = ("run", "--scenario", scenario_path, "--output")
        silent = run_cli(*run, tmp_path / "a", "--no-progress")
        assert "elapsed" not in silent.out
        assert "Done in" in silent.out

        quiet = run_cli(*run, tmp_path / "b", "-q")
        (run_dir,) = (tmp_path / "b").iterdir()
        assert quiet.out == f"{run_dir}\n"

    def test_days_and_start_across_month_boundary(
        self, scenario_path: Path, tmp_path: Path
    ) -> None:
        run_dir = simulate(scenario_path, tmp_path / "out", "--days", "15", "--start", "2024-01-25")
        table = read_cur2_table(
            run_dir, ["bill_billing_period_start_date", "line_item_usage_start_date"]
        )
        assert {str(v)[:7] for v in table.column(0).to_pylist()} == {"2024-01", "2024-02"}
        starts = [value.replace(tzinfo=None) for value in table.column(1).to_pylist()]
        # An instance launched during hour 0 bills from the next full hour.
        assert min(starts) == datetime(2024, 1, 25, 1)
        assert max(starts) == datetime(2024, 2, 8, 23)


class TestSummarizeSpend:
    def test_run_without_cur_files(self, tmp_path: Path) -> None:
        assert cli.summarize_spend(tmp_path) is None

    def test_marketplace_is_named_and_adjustments_only_count_in_the_total(
        self, tmp_path: Path
    ) -> None:
        """A tax or credit row names the product it corrects, so ranking by it would mislead."""
        run_dir = simulate(TEACHING_DIR / "billing_adjustments.yaml", tmp_path)
        rows = read_cur2_table(
            run_dir, ["line_item_line_item_type", "line_item_unblended_cost"]
        ).to_pylist()
        adjustments = [
            r for r in rows if r["line_item_line_item_type"] in ("Credit", "Refund", "Tax")
        ]
        assert adjustments
        spend = cli.summarize_spend(run_dir)
        assert spend is not None
        assert spend["rows"] == len(rows)
        assert spend["total"] == pytest.approx(sum(r["line_item_unblended_cost"] for r in rows))
        assert spend["top"][0][0] == "Acme Observability Pro"
        # Only two services bill here, so the ranked services hold all of the usage.
        usage = sum(r["line_item_unblended_cost"] for r in rows if r not in adjustments)
        assert sum(cost for _, cost in spend["top"]) == pytest.approx(usage)


class TestConsoleHelpers:
    def test_formatters(self) -> None:
        assert [fmt_duration(s) for s in (7, 3723)] == ["0:07", "1:02:03"]
        assert [fmt_wall(s) for s in (0.84, 42, 187)] == ["0.8s", "42s", "3m 07s"]
        assert [fmt_bytes(b) for b in (512, 2048, 5 * 1024**2)] == ["512 B", "2.0 KB", "5.0 MB"]
        assert [fmt_money(a) for a in (18000, 12.345)] == ["$18,000", "$12.35"]

    def test_live_reporter_is_one_in_place_line(self) -> None:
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
        # The clock advances one second per reading and the last reading ends the run.
        assert sim > 0
        assert write > 0
        assert setup + sim + write == next(ticks) - 1


class TestPasteableCommands:
    """Commands we print must work in the shell the user ran us from."""

    def test_uses_uv_run_under_uv(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("UV_RUN_RECURSION_DEPTH", "1")
        assert curgen_command() == "uv run curgen"

    def test_bare_outside_uv(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("UV_RUN_RECURSION_DEPTH", raising=False)
        assert curgen_command() == "curgen"
