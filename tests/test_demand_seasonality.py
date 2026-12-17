"""Guards long-term demand variation: yearly seasonality, month-end peaks and trend.

The short-term curve (:func:`curgen.demand.demand_factor`) varies by weekday, business hours
and day-to-day noise. These tests cover the slow half added on top of it: a smooth yearly
seasonality profile interpolated between mid-month points, compound growth or decline anchored
at the simulation start, and a month-end multiplier on the last three UTC calendar days. The
multiplier is constant within a UTC day, does not apply to storage attributes, and is exactly
`1.0` when all three knobs are at their defaults so existing output stays byte-identical.
"""

from __future__ import annotations

import json
import math
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from curgen.cur2_files import read_cur2_table
from curgen.demand import (
    DemandOverride,
    DemandPolicy,
    SeasonalityPolicy,
    effective_monthly_values,
    long_term_factor,
    storage_daily_growth,
)
from curgen.director import FluxDirector
from curgen.observers.cur2 import CUR2Observer
from curgen.observers.ground_truth import GroundTruthObserver
from curgen.scenario import DemandConfig, ScenarioConfig, load_scenario
from tests.test_ground_truth_reconciliation import _reconciliation_errors

#: The scenario seed used by the integration runs.
SEED = 42


def _at(day: date) -> datetime:
    """Noon UTC on ``day``, for a long-term factor lookup."""
    return datetime(day.year, day.month, day.day, 12, tzinfo=UTC)


def _factor(
    policy: DemandPolicy,
    day: datetime,
    run_start: datetime = datetime(2024, 1, 1, tzinfo=UTC),
    *,
    resource_type: str | None = None,
) -> float:
    return long_term_factor(policy, day, run_start, resource_type=resource_type)


# ---------------------------------------------------------------------------
# Pure curve
# ---------------------------------------------------------------------------


class TestSeasonality:
    """The yearly profile: mid-month anchors, linear interpolation and wrapping."""

    def test_retail_anchors_at_mid_month(self) -> None:
        policy = DemandPolicy(seasonality=SeasonalityPolicy(profile="retail"))
        assert _factor(policy, _at(date(2024, 12, 15))) == pytest.approx(1.5)
        assert _factor(policy, _at(date(2024, 1, 15))) == pytest.approx(0.85)

    def test_b2b_anchors_at_mid_month(self) -> None:
        policy = DemandPolicy(seasonality=SeasonalityPolicy(profile="b2b"))
        assert _factor(policy, _at(date(2024, 1, 15))) == pytest.approx(1.05)
        assert _factor(policy, _at(date(2024, 8, 15))) == pytest.approx(0.85)

    def test_interpolates_linearly_between_adjacent_mid_months(self) -> None:
        # April 15 to May 15 is 30 days, so April 30 is exactly halfway.
        monthly = [1.0] * 12
        monthly[3] = 1.0  # April
        monthly[4] = 3.0  # May
        policy = DemandPolicy(seasonality=SeasonalityPolicy(monthly=tuple(monthly)))
        assert _factor(policy, _at(date(2024, 4, 15))) == pytest.approx(1.0)
        assert _factor(policy, _at(date(2024, 4, 30))) == pytest.approx(2.0)
        assert _factor(policy, _at(date(2024, 5, 15))) == pytest.approx(3.0)

    def test_wraps_december_to_january_across_the_year_boundary(self) -> None:
        policy = DemandPolicy(seasonality=SeasonalityPolicy(profile="retail"))
        # Dec 15 -> Jan 15 is 31 days; Dec 30 is 15 days in, Jan 5 is 21 days in.
        dec_30 = 1.5 + (0.85 - 1.5) * (15 / 31)
        jan_5 = 1.5 + (0.85 - 1.5) * (21 / 31)
        assert _factor(policy, _at(date(2024, 12, 30))) == pytest.approx(dec_30)
        assert _factor(policy, _at(date(2025, 1, 5))) == pytest.approx(jan_5)
        # The step across the month boundary is the daily interpolation increment, not a jump.
        dec_31 = 1.5 + (0.85 - 1.5) * (16 / 31)
        jan_1 = 1.5 + (0.85 - 1.5) * (17 / 31)
        assert _factor(policy, _at(date(2024, 12, 31))) == pytest.approx(dec_31)
        assert _factor(policy, _at(date(2025, 1, 1))) == pytest.approx(jan_1)
        daily_step = (1.5 - 0.85) / 31
        assert (dec_30 - dec_31) == pytest.approx(daily_step, abs=1e-12)
        assert (dec_31 - jan_1) == pytest.approx(daily_step, abs=1e-12)

    def test_amplitude_zero_flattens_to_exactly_one(self) -> None:
        policy = DemandPolicy(seasonality=SeasonalityPolicy(profile="retail", amplitude=0.0))
        assert _factor(policy, _at(date(2024, 12, 15))) == 1.0

    def test_amplitude_two_doubles_the_deviation(self) -> None:
        policy = DemandPolicy(seasonality=SeasonalityPolicy(profile="retail", amplitude=2.0))
        assert _factor(policy, _at(date(2024, 12, 15))) == pytest.approx(1.0 + 2 * (1.5 - 1.0))
        assert _factor(policy, _at(date(2024, 1, 15))) == pytest.approx(1.0 + 2 * (0.85 - 1.0))

    def test_custom_monthly_overrides_the_named_profile(self) -> None:
        policy = DemandPolicy(
            seasonality=SeasonalityPolicy(
                profile="retail", monthly=tuple([2.0] * 12), amplitude=0.5
            )
        )
        assert _factor(policy, _at(date(2024, 12, 15))) == pytest.approx(1.5)
        assert effective_monthly_values(policy.seasonality) == (1.5,) * 12

    def test_constant_within_one_utc_calendar_day(self) -> None:
        policy = DemandPolicy(
            seasonality=SeasonalityPolicy(profile="retail"),
            trend_pct_per_month=5.0,
            month_end_factor=1.4,
        )
        day = date(2024, 12, 31)
        for hour in (0, 6, 12, 23):
            assert _factor(
                policy, datetime(day.year, day.month, day.day, hour, tzinfo=UTC)
            ) == _factor(policy, _at(day))


class TestTrend:
    """Compound growth or decline anchored at the simulation start date."""

    def test_day_zero_is_baseline_and_thirty_days_is_one_month(self) -> None:
        policy = DemandPolicy(trend_pct_per_month=5.0)
        run_start = datetime(2024, 1, 1, tzinfo=UTC)
        assert _factor(policy, _at(date(2024, 1, 1)), run_start) == 1.0
        assert _factor(policy, _at(date(2024, 1, 31)), run_start) == pytest.approx(1.05)
        assert _factor(policy, _at(date(2024, 3, 1)), run_start) == pytest.approx(1.05**2)

    def test_negative_trend_declines(self) -> None:
        policy = DemandPolicy(trend_pct_per_month=-10.0)
        run_start = datetime(2024, 1, 1, tzinfo=UTC)
        assert _factor(policy, _at(date(2024, 1, 1)), run_start) == 1.0
        assert _factor(policy, _at(date(2024, 1, 31)), run_start) == pytest.approx(0.9)
        assert _factor(policy, _at(date(2024, 3, 1)), run_start) == pytest.approx(0.81)

    def test_zero_trend_is_exactly_one_on_any_date(self) -> None:
        policy = DemandPolicy(trend_pct_per_month=0.0)
        assert _factor(policy, _at(date(2024, 7, 19))) == 1.0


class TestMonthEnd:
    """The month-end factor applies only on the last three UTC calendar days."""

    @pytest.mark.parametrize(
        ("day", "expected"),
        [
            (date(2024, 1, 28), 1.0),
            (date(2024, 1, 29), 1.5),
            (date(2024, 1, 30), 1.5),
            (date(2024, 1, 31), 1.5),
            # 2024 is a leap year, so February ends on the 29th.
            (date(2024, 2, 25), 1.0),
            (date(2024, 2, 26), 1.0),
            (date(2024, 2, 27), 1.5),
            (date(2024, 2, 28), 1.5),
            (date(2024, 2, 29), 1.5),
            # A normal February ends on the 28th.
            (date(2023, 2, 25), 1.0),
            (date(2023, 2, 26), 1.5),
            (date(2023, 2, 28), 1.5),
        ],
    )
    def test_last_three_days_only(self, day: date, expected: float) -> None:
        policy = DemandPolicy(month_end_factor=1.5)
        assert _factor(policy, _at(day)) == pytest.approx(expected)

    def test_combines_multiplicatively_with_seasonality_and_trend(self) -> None:
        policy = DemandPolicy(
            seasonality=SeasonalityPolicy(profile="retail"),
            trend_pct_per_month=5.0,
            month_end_factor=1.5,
        )
        run_start = datetime(2024, 1, 1, tzinfo=UTC)
        # Jan 30 is 29 days into the run, inside the Jan 15 -> Feb 15 flat span at 0.85.
        expected = 0.85 * (1.05 ** (29 / 30)) * 1.5
        assert _factor(policy, _at(date(2024, 1, 30)), run_start) == pytest.approx(expected)


class TestDefaultsAndOverrides:
    """Defaults are exactly 1.0, disabled is exactly 1.0, and overrides stay per type."""

    def test_all_defaults_return_exactly_one(self) -> None:
        policy = DemandPolicy()
        for day in (date(2024, 1, 1), date(2024, 12, 15), date(2024, 12, 31)):
            assert _factor(policy, _at(day)) == 1.0

    def test_disabled_returns_exactly_one_even_with_long_term_knobs(self) -> None:
        policy = DemandPolicy(
            enabled=False,
            trend_pct_per_month=50.0,
            month_end_factor=5.0,
            seasonality=SeasonalityPolicy(profile="retail", amplitude=3.0),
        )
        assert _factor(policy, _at(date(2024, 12, 31))) == 1.0

    def test_override_applies_only_to_the_named_type(self) -> None:
        policy = DemandPolicy(
            overrides={
                "sqs": DemandOverride(
                    trend_pct_per_month=10.0,
                    month_end_factor=2.0,
                    seasonality=SeasonalityPolicy(profile="retail"),
                )
            }
        )
        run_start = datetime(2024, 1, 1, tzinfo=UTC)
        block = _at(date(2024, 1, 31))
        sqs = _factor(policy, block, run_start, resource_type="sqs")
        assert sqs == pytest.approx(0.85 * 1.1 * 2.0)
        assert _factor(policy, block, run_start, resource_type="lambda") == 1.0

    def test_seasonality_override_replaces_the_whole_block(self) -> None:
        base = DemandPolicy(
            seasonality=SeasonalityPolicy(profile="retail", amplitude=2.0),
            overrides={"sqs": DemandOverride(seasonality=SeasonalityPolicy(profile="b2b"))},
        )
        merged = base.for_resource_type("sqs")
        assert merged.seasonality == SeasonalityPolicy(profile="b2b")
        assert merged.seasonality.amplitude == 1.0
        jan_15 = _at(date(2024, 1, 15))
        assert _factor(base, jan_15, resource_type="lambda") == pytest.approx(0.7)
        assert _factor(base, jan_15, resource_type="sqs") == pytest.approx(1.05)

    def test_numeric_override_merges_field_by_field(self) -> None:
        base = DemandPolicy(
            trend_pct_per_month=5.0,
            month_end_factor=1.5,
            seasonality=SeasonalityPolicy(profile="retail", amplitude=2.0),
            overrides={"sqs": DemandOverride(trend_pct_per_month=10.0)},
        )
        merged = base.for_resource_type("sqs")
        assert merged.trend_pct_per_month == 10.0
        assert merged.month_end_factor == 1.5
        assert merged.seasonality == base.seasonality


# ---------------------------------------------------------------------------
# Configuration validation
# ---------------------------------------------------------------------------


class TestSeasonalityConfigValidation:
    """Reject seasonality and long-term knobs that would be nonsensical."""

    def test_defaults_mean_no_effect(self) -> None:
        config = DemandConfig()
        assert config.trend_pct_per_month == 0.0
        assert config.month_end_factor == 1.0
        assert config.seasonality.profile == "none"
        assert config.seasonality.amplitude == 1.0
        assert config.seasonality.monthly is None
        policy = config.to_policy()
        assert policy.trend_pct_per_month == 0.0
        assert policy.month_end_factor == 1.0
        assert policy.seasonality == SeasonalityPolicy()

    @pytest.mark.parametrize("monthly", [[1.0] * 11, [1.0] * 13, []])
    def test_monthly_must_have_twelve_entries(self, monthly: list[float]) -> None:
        with pytest.raises(ValidationError, match="exactly 12"):
            DemandConfig(seasonality={"monthly": monthly})

    @pytest.mark.parametrize("value", [0.0, -1.0])
    def test_monthly_values_must_be_positive(self, value: float) -> None:
        monthly = [1.0] * 11 + [value]
        with pytest.raises(ValidationError, match="greater than 0"):
            DemandConfig(seasonality={"monthly": monthly})

    def test_unknown_profile_is_rejected(self) -> None:
        with pytest.raises(ValidationError):
            DemandConfig(seasonality={"profile": "summer"})

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"trend_pct_per_month": -50.1},
            {"trend_pct_per_month": 100.1},
            {"month_end_factor": 0.09},
            {"month_end_factor": 5.1},
            {"seasonality": {"amplitude": -0.1}},
            {"seasonality": {"amplitude": 3.1}},
        ],
    )
    def test_out_of_range_values_are_rejected(self, kwargs: dict[str, Any]) -> None:
        with pytest.raises(ValidationError):
            DemandConfig(**kwargs)

    def test_unknown_key_is_rejected(self) -> None:
        with pytest.raises(ValidationError):
            DemandConfig(seasonality={"profile": "retail", "month": 12})
        with pytest.raises(ValidationError):
            DemandConfig(overrides={"sqs": {"seasonality": {"bogus": 1}}})

    def test_overrides_convert_and_replace_whole_seasonality_block(self) -> None:
        config = DemandConfig(
            trend_pct_per_month=5.0,
            month_end_factor=1.2,
            seasonality={"profile": "retail", "amplitude": 0.5},
            overrides={
                "sqs": {
                    "trend_pct_per_month": -2.0,
                    "month_end_factor": 0.5,
                    "seasonality": {"profile": "b2b", "monthly": [1.0] * 12},
                }
            },
        )
        policy = config.to_policy()
        assert policy.seasonality == SeasonalityPolicy(profile="retail", amplitude=0.5)
        sqs = policy.for_resource_type("sqs")
        assert sqs.trend_pct_per_month == -2.0
        assert sqs.month_end_factor == 0.5
        assert sqs.seasonality == SeasonalityPolicy(profile="b2b", monthly=tuple([1.0] * 12))
        assert sqs.seasonality.amplitude == 1.0

    def test_yaml_scenario_loads_the_new_block(self) -> None:
        scenario = ScenarioConfig.model_validate(
            {
                "seed": SEED,
                "company": "test-company",
                "simulation": {
                    "start_date": "2024-01-01T00:00:00Z",
                    "duration_hours": 24,
                    "accounts": [{"id": "123456789012", "name": "test", "regions": ["us-east-1"]}],
                },
                "scripted_events": [],
                "demand": {
                    "trend_pct_per_month": 5,
                    "month_end_factor": 1.2,
                    "seasonality": {"profile": "retail", "amplitude": 1.5},
                },
            }
        )
        assert scenario.demand.trend_pct_per_month == 5.0
        assert scenario.demand.seasonality.amplitude == 1.5


# ---------------------------------------------------------------------------
# Integration: a real quarter of billing
# ---------------------------------------------------------------------------

#: February, March and April 2024: 29 + 31 + 30 = 90 full days.
RUN_START = "2024-02-01T00:00:00"
RUN_DAYS = 90
RUN_HOURS = RUN_DAYS * 24
STORED_BYTES = 100 * 1024**3

_SCENARIO_YAML = f"""\
scenario_name: demand-seasonality-trend
company: Test Corp
seed: {SEED}
simulation:
  start_date: "{RUN_START}"
  duration_hours: {RUN_HOURS}
  accounts:
    - id: "123456789012"
      name: Production
      regions: [us-east-1]
demand:
  weekend_factor: 1
  off_hours_factor: 1
  noise: 0
  seasonality:
    profile: retail
  trend_pct_per_month: 5
scripted_events:
  - hour: 0
    action: create_sqs_queues
    count: 1
  - hour: 0
    action: create_log_groups
    count: 1
    retention_days: 30
    stored_bytes: {STORED_BYTES}
    ingested_bytes_per_month: 0
"""


@dataclass(frozen=True)
class _Run:
    """One completed director run with CUR 2.0 and ground truth loaded."""

    output: Path
    director: FluxDirector
    cur_rows: list[dict[str, Any]]
    ground_truth: list[dict[str, Any]]


def _run_scenario(base: Path, yaml_text: str) -> _Run:
    """Run one scenario with CUR 2.0 and ground truth observers."""
    base.mkdir(parents=True, exist_ok=True)
    scenario_path = base / "scenario.yaml"
    scenario_path.write_text(yaml_text, encoding="utf-8")
    scenario = load_scenario(str(scenario_path))
    output = base / "run"
    output.mkdir()

    director = FluxDirector(scenario=scenario, output_dir=output, scenario_path=str(scenario_path))
    director.add_observer(
        CUR2Observer(
            output_dir=output,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
            interval_ledger=director.interval_ledger,
            scenario=scenario,
            commitment_ledger=director.commitment_ledger,
        )
    )
    director.add_observer(
        GroundTruthObserver(
            output_dir=output,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
        )
    )
    director.run()

    records: list[dict[str, Any]] = []
    for path in sorted((output / "ground_truth").glob("*.jsonl")):
        for line in path.read_text().splitlines():
            if line.strip():
                records.append(json.loads(line))
    return _Run(
        output=output,
        director=director,
        cur_rows=read_cur2_table(output).to_pylist(),
        ground_truth=records,
    )


def _normalized_output_tree(output: Path) -> dict[str, bytes]:
    """Every output file's bytes, with the manifest's scenario_path normalized away."""
    tree: dict[str, bytes] = {}
    for path in sorted(p for p in output.rglob("*") if p.is_file()):
        relative = path.relative_to(output).as_posix()
        if relative == "manifest.json":
            manifest = json.loads(path.read_text(encoding="utf-8"))
            manifest.pop("scenario_path", None)
            tree[relative] = json.dumps(manifest, sort_keys=True).encode("utf-8")
        else:
            tree[relative] = path.read_bytes()
    return tree


def _sqs_month_totals(
    rows: list[dict[str, Any]],
) -> tuple[dict[tuple[int, int], float], dict[date, set[datetime]]]:
    """Sum SQS cost by (year, month) and collect the billed hours of each UTC day."""
    totals: dict[tuple[int, int], float] = defaultdict(float)
    hours_by_day: dict[date, set[datetime]] = defaultdict(set)
    for row in rows:
        if row["line_item_product_code"] != "AWSQueueService":
            continue
        started = row["line_item_usage_start_date"]
        totals[(started.year, started.month)] += float(row["line_item_unblended_cost"] or 0.0)
        hours_by_day[started.date()].add(started)
    return dict(totals), dict(hours_by_day)


@pytest.fixture(scope="module")
def trend_run(tmp_path_factory: pytest.TempPathFactory) -> _Run:
    """The 90-day retail-plus-5%-trend scenario, shared by the assertions about it."""
    return _run_scenario(tmp_path_factory.mktemp("seasonality"), _SCENARIO_YAML)


class TestLongTermIntegration:
    """The long-term factor moves elastic cost, leaves storage alone and reconciles."""

    def test_monthly_sqs_cost_follows_the_long_term_factors(self, trend_run: _Run) -> None:
        totals, hours_by_day = _sqs_month_totals(trend_run.cur_rows)
        months = sorted(totals)
        assert months == [(2024, 2), (2024, 3), (2024, 4)]
        policy = trend_run.director.demand_policy
        run_start = datetime(2024, 2, 1, tzinfo=UTC)

        expected_total: dict[tuple[int, int], float] = {}
        for month in months:
            weighted = 0.0
            for day, stamps in hours_by_day.items():
                if (day.year, day.month) != month:
                    continue
                factor = long_term_factor(policy, _at(day), run_start, resource_type="sqs")
                weighted += factor * len(stamps)
            expected_total[month] = weighted

        # Retail rises through spring and the 5% trend compounds on top of it.
        assert totals[months[0]] < totals[months[1]] < totals[months[2]]
        base = months[0]
        for month in months[1:]:
            assert totals[month] / totals[base] == pytest.approx(
                expected_total[month] / expected_total[base], rel=1e-4
            )

    def test_storage_attributes_ignore_seasonality_and_trend(self, trend_run: _Run) -> None:
        by_day: dict[date, set[float]] = defaultdict(set)
        for row in trend_run.cur_rows:
            if row["line_item_usage_type"] == "TimedStorage-ByteHrs":
                by_day[row["line_item_usage_start_date"].date()].add(
                    round(float(row["line_item_usage_amount"]), 9)
                )
        assert len(by_day) == RUN_DAYS
        daily = storage_daily_growth(DemandPolicy(storage_growth_pct_per_month=3.0))
        days = sorted(by_day)
        for previous, current in zip(days, days[1:], strict=False):
            assert len(by_day[current]) == 1, f"{current}: storage changed within the day"
            ratio = max(by_day[current]) / max(by_day[previous])
            assert ratio == pytest.approx(daily, abs=1e-6)

    def test_ground_truth_reconciles(self, trend_run: _Run) -> None:
        errors = _reconciliation_errors(trend_run.ground_truth)
        assert errors == [], "\n".join(errors[:10])

    def test_ground_truth_and_cur_agree_in_total(self, trend_run: _Run) -> None:
        cur_total = sum(float(row["line_item_unblended_cost"] or 0.0) for row in trend_run.cur_rows)
        checkpoint_total = sum(
            float(record["total_expected_cost"])
            for record in trend_run.ground_truth
            if record.get("event_type") == "hourly_checkpoint"
        )
        assert checkpoint_total == pytest.approx(cur_total, abs=1e-6)

    def test_checkpoints_reconcile_with_a_disabled_run(
        self, trend_run: _Run, tmp_path: Path
    ) -> None:
        flat_yaml = _SCENARIO_YAML.replace("demand:\n", "demand:\n  enabled: false\n", 1)
        flat = _run_scenario(tmp_path / "flat", flat_yaml)
        enabled_cp = {
            record["hour"]: record
            for record in trend_run.ground_truth
            if record.get("event_type") == "hourly_checkpoint"
        }
        flat_cp = {
            record["hour"]: record
            for record in flat.ground_truth
            if record.get("event_type") == "hourly_checkpoint"
        }
        assert len(enabled_cp) == len(flat_cp) == RUN_HOURS
        assert any(record["demand_variation_cost"] != 0.0 for record in enabled_cp.values())
        for hour, on in enabled_cp.items():
            off = flat_cp[hour]
            assert off["demand_variation_cost"] == 0.0
            assert math.isclose(
                on["demand_variation_cost"],
                on["total_expected_cost"] - off["total_expected_cost"],
                rel_tol=1e-6,
                abs_tol=1e-9,
            )
            assert on["total_expected_cost"] - on["demand_variation_cost"] == pytest.approx(
                off["total_expected_cost"], rel=1e-6, abs=1e-9
            )

    def test_ground_truth_demand_records_carry_the_full_factor(self, trend_run: _Run) -> None:
        policy = trend_run.director.demand_policy
        run_start = datetime(2024, 2, 1, tzinfo=UTC)
        records = [
            record
            for record in trend_run.ground_truth
            if record.get("event_type") == "state_change"
            and record.get("cause") == "demand"
            and record.get("resource_type") == "sqs"
        ]
        assert len(records) >= RUN_DAYS
        for record in records:
            timestamp = datetime.fromisoformat(record["timestamp"])
            if timestamp.tzinfo is None:
                timestamp = timestamp.replace(tzinfo=UTC)
            expected = long_term_factor(policy, timestamp, run_start, resource_type="sqs")
            assert record["demand"]["factor"] == pytest.approx(expected, rel=1e-12)
            attributes = record["demand"]["attributes"]["monthly_requests"]
            assert attributes["value"] == pytest.approx(attributes["baseline"] * expected, abs=0.5)

    def test_manifest_carries_the_long_term_block(self, trend_run: _Run) -> None:
        manifest = json.loads((trend_run.output / "manifest.json").read_text(encoding="utf-8"))
        demand = manifest["demand"]
        assert demand["trend_pct_per_month"] == 5.0
        assert demand["month_end_factor"] == 1.0
        seasonality = demand["seasonality"]
        assert seasonality["profile"] == "retail"
        assert seasonality["amplitude"] == 1.0
        assert seasonality["monthly"] == pytest.approx(
            [0.85, 0.85, 0.95, 0.95, 1.0, 1.0, 1.05, 1.05, 1.0, 1.05, 1.3, 1.5]
        )

    def test_repeated_runs_are_byte_identical(self, trend_run: _Run, tmp_path: Path) -> None:
        second = _run_scenario(tmp_path / "second", _SCENARIO_YAML)
        assert _normalized_output_tree(trend_run.output) == _normalized_output_tree(second.output)
