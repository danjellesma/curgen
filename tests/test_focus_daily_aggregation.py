"""``output.focus_granularity: daily`` / ``--focus-granularity daily``.

Every FOCUS row whose hourly counterpart is a one-hour charge period is rolled
up to its UTC day: usage, covered and unused commitment, hourly recurring fees
and hourly Marketplace subscriptions. Rows that are already one-off or longer
than an hour pass through unchanged. Daily totals must equal the hourly run's
totals exactly, per billing period and per resource, and the choice is
independent of CUR's own ``--fidelity``.
"""

from __future__ import annotations

import hashlib
from collections import Counter, defaultdict
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from curgen.director import FluxDirector
from curgen.focus_files import focus_parquet_files, focus_versions_present, read_focus_table
from curgen.observers.focus import FocusObserver
from curgen.scenario import ScenarioConfig, load_scenario
from curgen.schemas import focus_schema

SCENARIOS = Path(__file__).parent.parent / "scenarios"
ONE_DAY = timedelta(days=1)
ONE_HOUR = timedelta(hours=1)

#: FOCUS cost and quantity columns a daily row sums from its hours.
ADDITIVE_COLUMNS = (
    "BilledCost",
    "CommitmentDiscountQuantity",
    "ConsumedQuantity",
    "ContractedCost",
    "EffectiveCost",
    "ListCost",
    "PricingCurrencyEffectiveCost",
    "PricingQuantity",
)

_DEFAULT_GRANULARITY = "hourly"


def _scenario(relpath: str) -> ScenarioConfig:
    return load_scenario(str(SCENARIOS / relpath))


def _run(
    output: Path,
    scenario: ScenarioConfig | str,
    *,
    granularity: str | None = _DEFAULT_GRANULARITY,
    versions: tuple[str, ...] = ("1.5",),
    scenario_path: str | None = None,
) -> Path:
    """Run one scenario with only a FOCUS observer attached and return its directory."""
    resolved = _scenario(scenario) if isinstance(scenario, str) else scenario
    resolved.output.focus_versions = list(versions)
    if granularity is not None:
        resolved.output.focus_granularity = granularity  # type: ignore[assignment]
    output.mkdir(parents=True, exist_ok=True)
    director = FluxDirector(
        scenario=resolved,
        output_dir=output,
        scenario_path=scenario_path or f"<{resolved.scenario_name}>",
    )
    director.add_observer(
        FocusObserver(
            output,
            director.world,
            director.pricing_loader,
            director.interval_ledger,
            resolved,
            commitment_ledger=director.commitment_ledger,
        )
    )
    director.run()
    return output


def _rows(run_dir: Path, version: str = "1.5") -> list[dict[str, Any]]:
    return read_focus_table(run_dir, version=version).to_pylist()


def _span(row: dict[str, Any]) -> timedelta:
    return row["ChargePeriodEnd"] - row["ChargePeriodStart"]


def _is_pass_through(row: dict[str, Any]) -> bool:
    """Rows the daily rollup must leave alone: one-off or longer than an hour."""
    return row["ChargeFrequency"] == "One-Time" or _span(row) > ONE_HOUR


def _row_identity(row: dict[str, Any]) -> tuple[tuple[str, str], ...]:
    """A row's content, minus the detail ID the daily run renumbers."""
    return tuple(
        sorted((name, str(value)) for name, value in row.items() if name != "InvoiceDetailId")
    )


def _totals_by_period_and_resource(
    rows: list[dict[str, Any]],
) -> dict[tuple[str, str], dict[str, Decimal]]:
    totals: dict[tuple[str, str], dict[str, Decimal]] = defaultdict(
        lambda: dict.fromkeys(ADDITIVE_COLUMNS, Decimal(0))
    )
    for row in rows:
        key = (str(row["BillingPeriodStart"]), str(row["ResourceId"]))
        for column in ADDITIVE_COLUMNS:
            value = row[column]
            if value is not None:
                totals[key][column] += value
    return dict(totals)


def _grand_totals(rows: list[dict[str, Any]]) -> dict[str, Decimal]:
    totals = dict.fromkeys(ADDITIVE_COLUMNS, Decimal(0))
    for row in rows:
        for column in ADDITIVE_COLUMNS:
            value = row[column]
            if value is not None:
                totals[column] += value
    return totals


class TestDailyTotalsMatchHourly:
    @pytest.mark.parametrize(
        "relpath",
        [
            "teaching/cost_change_detection.yaml",
            "teaching/reserved_instances.yaml",
            "teaching/marketplace.yaml",
            "teaching/spot_instances.yaml",
        ],
    )
    def test_totals_equal_hourly_per_period_and_resource(
        self, relpath: str, tmp_path: Path
    ) -> None:
        hourly = _run(tmp_path / "hourly", relpath, granularity="hourly")
        daily = _run(tmp_path / "daily", relpath, granularity="daily")

        hourly_rows, daily_rows = _rows(hourly), _rows(daily)
        assert len(daily_rows) < len(hourly_rows)
        assert _grand_totals(daily_rows) == _grand_totals(hourly_rows)
        assert _totals_by_period_and_resource(daily_rows) == _totals_by_period_and_resource(
            hourly_rows
        )

    @pytest.mark.parametrize(
        "relpath",
        [
            "teaching/cost_change_detection.yaml",
            "teaching/reserved_instances.yaml",
            "teaching/marketplace.yaml",
            "teaching/spot_instances.yaml",
        ],
    )
    def test_rolled_rows_cover_one_utc_day_and_pass_through_is_unchanged(
        self, relpath: str, tmp_path: Path
    ) -> None:
        hourly = _run(tmp_path / "hourly", relpath, granularity="hourly")
        daily = _run(tmp_path / "daily", relpath, granularity="daily")

        hourly_rows, daily_rows = _rows(hourly), _rows(daily)

        expected_pass_through = Counter(
            _row_identity(row) for row in hourly_rows if _is_pass_through(row)
        )
        daily_identities = Counter(_row_identity(row) for row in daily_rows)
        for identity, count in expected_pass_through.items():
            assert daily_identities[identity] == count, "a pass-through row changed or went missing"

        rolled = [row for row in daily_rows if _row_identity(row) not in expected_pass_through]
        assert rolled, "expected rolled rows"
        for row in rolled:
            assert _span(row) <= ONE_DAY, row["InvoiceDetailId"]
            last_instant = row["ChargePeriodEnd"] - timedelta(microseconds=1)
            assert row["ChargePeriodStart"].date() == last_instant.date(), row["InvoiceDetailId"]


class TestNullsSurviveRollup:
    @pytest.mark.parametrize(
        "relpath",
        ["teaching/savings_plans.yaml", "teaching/reserved_instances.yaml"],
    )
    def test_a_column_null_every_hour_stays_null_for_the_day(
        self, relpath: str, tmp_path: Path
    ) -> None:
        hourly = _rows(_run(tmp_path / "hourly", relpath, granularity="hourly"))
        daily = _rows(_run(tmp_path / "daily", relpath, granularity="daily"))

        for column in ADDITIVE_COLUMNS:
            expected = {
                (row["ResourceId"], row["ChargeCategory"], row["CommitmentDiscountStatus"])
                for row in hourly
                if row[column] is None
            }
            actual = {
                (row["ResourceId"], row["ChargeCategory"], row["CommitmentDiscountStatus"])
                for row in daily
                if row[column] is None
            }
            assert actual == expected, column


class TestMonthCrossing:
    def test_daily_rows_never_cross_a_month(self, tmp_path: Path) -> None:
        daily = _run(
            tmp_path / "daily",
            "teaching/marketplace.yaml",
            granularity="daily",
        )
        partitions = sorted({path.parent.name for path in focus_parquet_files(daily)})
        assert partitions == [
            "BILLING_PERIOD=2024-01",
            "BILLING_PERIOD=2024-02",
        ]

        for row in _rows(daily):
            if _is_pass_through(row):
                continue
            last_instant = row["ChargePeriodEnd"] - timedelta(microseconds=1)
            assert row["ChargePeriodStart"].month == last_instant.month, row["InvoiceDetailId"]


class TestFocusVersions:
    def test_both_versions_are_written_with_the_same_daily_rows(self, tmp_path: Path) -> None:
        daily = _run(
            tmp_path / "daily",
            "teaching/reserved_instances.yaml",
            granularity="daily",
            versions=("1.4", "1.5"),
        )
        assert focus_versions_present(daily) == ["1.4", "1.5"]

        rows_14 = _rows(daily, "1.4")
        rows_15 = _rows(daily, "1.5")
        assert len(rows_14) == len(rows_15)
        assert _grand_totals(rows_14) == _grand_totals(rows_15)
        shared = [name for name in rows_14[0] if name in rows_15[0]]
        assert [tuple(sorted((name, str(row[name])) for name in shared)) for row in rows_14] == [
            tuple(sorted((name, str(row[name])) for name in shared)) for row in rows_15
        ]
        assert read_focus_table(daily, version="1.4").schema.equals(focus_schema("1.4"))


class TestDeterminism:
    def test_two_daily_runs_are_byte_identical(self, tmp_path: Path) -> None:
        def digest(run: Path) -> list[str]:
            return [
                hashlib.sha256(path.read_bytes()).hexdigest() for path in focus_parquet_files(run)
            ]

        first = _run(
            tmp_path / "first",
            "teaching/reserved_instances.yaml",
            granularity="daily",
            versions=("1.4", "1.5"),
        )
        second = _run(
            tmp_path / "second",
            "teaching/reserved_instances.yaml",
            granularity="daily",
            versions=("1.4", "1.5"),
        )
        assert digest(first) == digest(second)

    def test_default_granularity_is_byte_identical_to_explicit_hourly(self, tmp_path: Path) -> None:
        def digest(run: Path) -> list[str]:
            return [
                hashlib.sha256(path.read_bytes()).hexdigest() for path in focus_parquet_files(run)
            ]

        default = _run(
            tmp_path / "default", "teaching/cost_change_detection.yaml", granularity=None
        )
        hourly = _run(
            tmp_path / "hourly", "teaching/cost_change_detection.yaml", granularity="hourly"
        )
        assert digest(default) == digest(hourly)


class TestGranularityIsIndependentOfCurFidelity:
    def test_focus_daily_with_cur_aggregated_matches_focus_daily_alone(
        self, tmp_path: Path
    ) -> None:
        scenario = _scenario("teaching/cost_change_detection.yaml")
        scenario.output.cur.aggregation_enabled = True
        scenario.output.cur.hourly_window_days = 1

        aggregated = _run(tmp_path / "aggregated", scenario, granularity="daily")
        plain = _run(
            tmp_path / "plain",
            "teaching/cost_change_detection.yaml",
            granularity="daily",
        )
        assert _rows(aggregated) == _rows(plain)
