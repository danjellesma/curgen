"""``--fidelity aggregated``: daily rows before the last ``hourly_window_days`` days.

Usage that starts before ``midnight(sim_end) - hourly_window_days`` is rolled
up to one row per day for each distinct combination of resource, usage type,
operation, rate, pricing unit, descriptive attributes and tag set. A daily
row's start and end are clamped to the hours actually billed. Everything
from the cutoff on stays hourly.
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from curgen.billing_interval import IntervalLedger
from curgen.cli import run_simulation
from curgen.cur2_files import cur2_parquet_files, read_cur2_table
from curgen.director import FluxDirector
from curgen.models import EC2Resource, ResourceState
from curgen.observers.cur2 import CUR2Observer, hourly_cutoff
from curgen.pricing import PricingLoader
from curgen.scenario import (
    AccountConfig,
    ScenarioConfig,
    SimulationConfig,
    load_scenario,
)
from curgen.world import WorldState

SCENARIOS = Path(__file__).parent.parent / "scenarios"
ACCOUNT_ID = "123456789012"
T0 = datetime(2024, 1, 1)


def _scenario(hours: int, *, start: datetime = T0, window_days: int = 1) -> ScenarioConfig:
    scenario = ScenarioConfig(
        company="TestCo",
        seed=42,
        simulation=SimulationConfig(
            start_date=start,
            duration_hours=hours,
            accounts=[AccountConfig(id=ACCOUNT_ID, name="test", regions=["us-east-1"])],
        ),
    )
    scenario.output.cur.aggregation_enabled = True
    scenario.output.cur.hourly_window_days = window_days
    return scenario


def _ec2(start: datetime, **tags: str) -> EC2Resource:
    return EC2Resource(
        id="i-1",
        account_id=ACCOUNT_ID,
        region="us-east-1",
        state=ResourceState.RUNNING,
        created_at=start,
        tags=dict(tags),
        instance_type="t3.micro",
        launch_time=start,
    )


def _render(tmp_path: Path, scenario: ScenarioConfig, ledger: IntervalLedger) -> list[dict]:
    CUR2Observer(tmp_path, WorldState(seed=1), PricingLoader(), ledger, scenario).finalize()
    return read_cur2_table(tmp_path).to_pylist()


def _run_scenario(relpath: str, out: Path, *, aggregated: bool, window_days: int) -> Path:
    scenario = load_scenario(str(SCENARIOS / relpath))
    scenario.output.cur.aggregation_enabled = aggregated
    scenario.output.cur.hourly_window_days = window_days
    director = FluxDirector(scenario=scenario, output_dir=out)
    director.add_observer(
        CUR2Observer(
            out, director.world, director.pricing_loader, director.interval_ledger, scenario
        )
    )
    director.run()
    return out


def _totals_by_day(run_dir: Path) -> dict[tuple[str, str, str], tuple[float, float]]:
    totals: dict[tuple[str, str, str], list[float]] = defaultdict(lambda: [0.0, 0.0])
    for row in read_cur2_table(run_dir).to_pylist():
        key = (
            row["line_item_resource_id"],
            row["line_item_usage_type"],
            row["line_item_usage_start_date"].date().isoformat(),
        )
        totals[key][0] += row["line_item_unblended_cost"]
        totals[key][1] += row["line_item_usage_amount"]
    return {k: (c, q) for k, (c, q) in totals.items()}


class TestHourlyCutoff:
    def test_last_n_days_before_midnight_of_the_end(self) -> None:
        end = datetime(2024, 1, 15, tzinfo=UTC)
        assert hourly_cutoff(end, 7) == datetime(2024, 1, 8, tzinfo=UTC)

    def test_mid_day_end_keeps_the_partial_day_hourly(self) -> None:
        end = datetime(2024, 1, 15, 6, tzinfo=UTC)
        assert hourly_cutoff(end, 1) == datetime(2024, 1, 14, tzinfo=UTC)


class TestDailyRows:
    def test_days_before_the_cutoff_become_one_row_each(self, tmp_path: Path) -> None:
        ledger = IntervalLedger()
        ledger.record_change(_ec2(T0), T0)
        ledger.close_all(T0 + timedelta(hours=72))

        rows = _render(tmp_path, _scenario(72, window_days=1), ledger)

        daily = [r for r in rows if r["line_item_usage_amount"] > 1]
        hourly = [r for r in rows if r["line_item_usage_amount"] == 1]
        assert [r["line_item_usage_amount"] for r in daily] == [24.0, 24.0]
        assert len(hourly) == 24
        assert daily[0]["identity_time_interval"] == "2024-01-01T00:00:00Z/2024-01-02T00:00:00Z"
        assert daily[0]["line_item_unblended_cost"] == pytest.approx(
            24 * hourly[0]["line_item_unblended_cost"]
        )
        assert daily[0]["line_item_unblended_rate"] == hourly[0]["line_item_unblended_rate"]
        assert [r["identity_line_item_id"] for r in rows] == [str(i) for i in range(1, 27)]
        starts = [r["line_item_usage_start_date"] for r in rows]
        assert starts == sorted(starts)

    def test_mid_day_tag_change_splits_the_day(self, tmp_path: Path) -> None:
        ledger = IntervalLedger()
        resource = _ec2(T0, team="a")
        ledger.record_change(resource, T0)
        resource.tags = {"team": "b"}
        ledger.record_change(resource, T0 + timedelta(hours=10))
        ledger.close_all(T0 + timedelta(hours=48))

        rows = _render(tmp_path, _scenario(48, window_days=1), ledger)

        day_one = [r for r in rows if r["line_item_usage_start_date"].date() == T0.date()]
        assert [(r["line_item_usage_amount"], dict(r["resource_tags"])) for r in day_one] == [
            (10.0, {"user_team": "a"}),
            (14.0, {"user_team": "b"}),
        ]
        assert day_one[1]["identity_time_interval"] == ("2024-01-01T10:00:00Z/2024-01-02T00:00:00Z")

    def test_stop_and_start_with_same_tags_and_rate_is_one_row(self, tmp_path: Path) -> None:
        ledger = IntervalLedger()
        resource = _ec2(T0)
        ledger.record_change(resource, T0)
        resource.state = ResourceState.STOPPED
        ledger.record_change(resource, T0 + timedelta(hours=6))
        resource.state = ResourceState.RUNNING
        ledger.record_change(resource, T0 + timedelta(hours=9))
        ledger.close_all(T0 + timedelta(hours=48))

        rows = _render(tmp_path, _scenario(48, window_days=1), ledger)

        day_one = [r for r in rows if r["line_item_usage_start_date"].date() == T0.date()]
        assert len(day_one) == 1
        assert day_one[0]["line_item_usage_amount"] == 21.0

    def test_partial_first_day_is_clamped_to_billed_hours(self, tmp_path: Path) -> None:
        start = datetime(2024, 1, 1, 20)
        ledger = IntervalLedger()
        ledger.record_change(_ec2(start), start)
        ledger.close_all(start + timedelta(hours=52))

        rows = _render(tmp_path, _scenario(52, start=start, window_days=1), ledger)

        assert rows[0]["identity_time_interval"] == "2024-01-01T20:00:00Z/2024-01-02T00:00:00Z"
        assert rows[0]["line_item_usage_amount"] == 4.0

    def test_no_daily_row_crosses_a_month(self, tmp_path: Path) -> None:
        start = datetime(2024, 1, 30)
        ledger = IntervalLedger()
        ledger.record_change(_ec2(start), start)
        ledger.close_all(start + timedelta(hours=24 * 6))

        _render(tmp_path, _scenario(24 * 6, start=start, window_days=1), ledger)

        files = cur2_parquet_files(tmp_path)
        assert [f.parent.name for f in files] == [
            "BILLING_PERIOD=2024-01",
            "BILLING_PERIOD=2024-02",
        ]
        rows = read_cur2_table(tmp_path).to_pylist()
        assert any(r["line_item_usage_amount"] == 24.0 for r in rows), "expected daily rows"
        for row in rows:
            last_instant = row["line_item_usage_end_date"] - timedelta(microseconds=1)
            assert last_instant.month == row["line_item_usage_start_date"].month, row[
                "identity_time_interval"
            ]


@pytest.mark.slow
class TestAggregatedMatchesFull:
    @pytest.mark.parametrize(
        "relpath", ["teaching/ec2_ebs_lifecycle.yaml", "archetypes/saas_startup.yaml"]
    )
    def test_daily_totals_equal_hourly_totals(self, relpath: str, tmp_path: Path) -> None:
        full = _run_scenario(relpath, tmp_path / "full", aggregated=False, window_days=1)
        agg = _run_scenario(relpath, tmp_path / "agg", aggregated=True, window_days=1)

        assert read_cur2_table(agg).num_rows < read_cur2_table(full).num_rows
        expected, actual = _totals_by_day(full), _totals_by_day(agg)
        assert expected.keys() == actual.keys()
        for key, (cost, amount) in expected.items():
            assert actual[key][0] == pytest.approx(cost, rel=1e-9, abs=1e-9), key
            assert actual[key][1] == pytest.approx(amount, rel=1e-9, abs=1e-9), key

    def test_window_covering_the_run_is_byte_identical_to_full(self, tmp_path: Path) -> None:
        relpath = "teaching/cost_change_detection.yaml"
        full = _run_scenario(relpath, tmp_path / "full", aggregated=False, window_days=7)
        agg = _run_scenario(relpath, tmp_path / "agg", aggregated=True, window_days=7)

        def digest(run: Path) -> list[str]:
            return [hashlib.sha256(p.read_bytes()).hexdigest() for p in cur2_parquet_files(run)]

        assert digest(full) == digest(agg)

    def test_aggregated_output_is_deterministic(self, tmp_path: Path) -> None:
        relpath = "archetypes/saas_startup.yaml"
        a = _run_scenario(relpath, tmp_path / "a", aggregated=True, window_days=2)
        b = _run_scenario(relpath, tmp_path / "b", aggregated=True, window_days=2)
        assert [p.read_bytes() for p in cur2_parquet_files(a)] == [
            p.read_bytes() for p in cur2_parquet_files(b)
        ]


class TestFidelityPrecedence:
    @pytest.mark.parametrize(
        ("scenario_setting", "flag", "expected"),
        [
            (False, None, "full"),
            (True, None, "aggregated"),
            (True, "full", "full"),
            (False, "aggregated", "aggregated"),
        ],
    )
    def test_flag_beats_scenario_and_none_defers(
        self,
        scenario_setting: bool,
        flag: str | None,
        expected: str,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        source = (SCENARIOS / "teaching" / "cost_change_detection.yaml").read_text()
        assert "\noutput:" not in source, "fixture scenario gained an output block; adapt test"
        path = tmp_path / "s.yaml"
        setting = str(scenario_setting).lower()
        path.write_text(f"{source}\noutput:\n  cur:\n    aggregation_enabled: {setting}\n")

        assert run_simulation(str(path), str(tmp_path / "out"), fidelity=flag, dry_run=True) == 0
        out = capsys.readouterr().out
        assert ("Fidelity     aggregated (" in out) == (expected == "aggregated")
        assert ("Fidelity" in out) == (expected == "aggregated")
