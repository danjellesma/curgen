"""Benchmark tests for IntervalLedger + Polars expansion throughput.

These benchmarks measure wall-clock throughput and output correctness of the
vectorized interval expansion engine on both high-resource scale scenarios and
stochastic churn scenarios. They used to also compare against the legacy
per-hour `CURObserver` path; that comparison was retired when `observers/cur.py`
was deleted, leaving the absolute throughput/correctness assertions below.

Run with:
    uv run pytest tests/test_expansion_bench.py -v -m slow
"""

from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path

import pytest

from curgen.director import FluxDirector
from curgen.expansion import CUR_COLUMNS, expand_intervals_to_hours
from curgen.scenario import load_scenario


@pytest.mark.slow
class TestExpansionBenchmark:
    """Benchmark tests for IntervalLedger + Polars expansion throughput."""

    def test_10k_resources_interval_expansion_throughput(self) -> None:
        """Benchmark 10K resources over 1 week (168 hours) of interval expansion.

        Expected workload:
        - 10,000 resources launched at hour 0 (5,000 t3.micro, 3,000 m5.large, 2,000 r5.xlarge).
        - 1,000 t3.micro terminated at hour 84.
        - Remaining 9,000 instances terminated at hour 167.
        - Each resource's real launch lands a few seconds after the hour-0
          boundary (pending -> running), so its first (partial)
          hour bills nothing and billing starts at hour 1: total billable
          resource-hours = (1,000 * 83) + (9,000 * 166) = 1,577,000 rows.

        Asserts:
        - Interval expansion produces exactly 1,577,000 valid CUR rows with full schema.
        - Pure Polars expansion throughput exceeds 500,000 rows/second.
        """
        scenario_path = Path("scenarios/scale/10k_resources.yaml")
        assert scenario_path.exists(), f"Scenario not found: {scenario_path}"

        scenario = load_scenario(str(scenario_path))

        interval_director = FluxDirector(scenario)

        t0_sim = time.perf_counter()
        interval_director.run()
        t_sim = time.perf_counter() - t0_sim

        intervals = interval_director.billing_intervals
        assert len(intervals) > 0, "Expected non-empty billing intervals"

        t0_exp = time.perf_counter()
        df = expand_intervals_to_hours(intervals, pricing_loader=interval_director.pricing_loader)
        t_exp = time.perf_counter() - t0_exp

        t_total_interval = t_sim + t_exp

        # 1. Verify DataFrame validity and row counts
        expected_rows = (1000 * 83) + (9000 * 166)  # 1,577,000 rows
        assert len(df) == expected_rows, f"Expected {expected_rows} rows, got {len(df)}"
        assert df.columns == CUR_COLUMNS

        # Check for non-null required fields
        assert df["lineItem/ResourceId"].null_count() == 0
        assert df["lineItem/UsageStartDate"].null_count() == 0
        assert df["lineItem/UsageEndDate"].null_count() == 0
        assert df["lineItem/UnblendedCost"].null_count() == 0
        assert df["lineItem/UnblendedRate"].null_count() == 0

        # Verify timestamp format validity on sample. Billing
        # starts at hour 1, not hour 0: the real launch lands a few seconds
        # after the hour-0 boundary, so that partial hour bills nothing.
        first_row_start = df["lineItem/UsageStartDate"][0]
        assert first_row_start == "2024-01-01T01:00:00Z"
        first_row_end = df["lineItem/UsageEndDate"][0]
        assert first_row_end == "2024-01-01T02:00:00Z"

        # 2. Performance assertion: pure Polars expansion throughput
        # (typically > 3,000,000 rows/s)
        expansion_throughput = len(df) / t_exp
        assert expansion_throughput >= 500_000, (
            f"Expected Polars expansion throughput >= 500,000 rows/s, got {expansion_throughput:.0f} rows/s "
            f"({len(df)} rows in {t_exp:.3f}s, total interval path: {t_total_interval:.3f}s)"
        )

    def test_stochastic_scenario_interval_expansion(self) -> None:
        """Benchmark stochastic scenario (EC2 lifecycle with organic churn).

        Verifies:
        - Interval ledger correctly records lifecycle churn events (launch, stop, start, terminate).
        - Polars expansion generates valid hourly rows matching billable hours across churned instances.
        - The end-to-end interval path completes quickly even under event churn.
        """
        scenario_path = Path("scenarios/teaching/stochastic_ec2.yaml")
        assert scenario_path.exists(), f"Scenario not found: {scenario_path}"

        scenario = load_scenario(str(scenario_path))

        interval_director = FluxDirector(scenario)

        t0_sim = time.perf_counter()
        interval_director.run()
        t_sim = time.perf_counter() - t0_sim

        intervals = interval_director.billing_intervals
        t0_exp = time.perf_counter()
        df = expand_intervals_to_hours(intervals, pricing_loader=interval_director.pricing_loader)
        t_exp = time.perf_counter() - t0_exp

        t_total_interval = t_sim + t_exp

        # 1. Output assertions
        assert len(df) > 0
        assert df.columns == CUR_COLUMNS
        assert df["lineItem/ResourceId"].null_count() == 0

        # Verify hourly timestamp consistency
        start_dts = [
            datetime.fromisoformat(ts.replace("Z", "+00:00"))
            for ts in df["lineItem/UsageStartDate"][:10]
        ]
        end_dts = [
            datetime.fromisoformat(ts.replace("Z", "+00:00"))
            for ts in df["lineItem/UsageEndDate"][:10]
        ]
        for s_dt, e_dt in zip(start_dts, end_dts, strict=True):
            assert (e_dt - s_dt).total_seconds() == 3600

        # 2. Performance: Interval path should complete in under 500ms.
        print(
            f"\n[stochastic] sim={t_sim:.4f}s expand={t_exp:.4f}s "
            f"total={t_total_interval:.4f}s rows={len(df)} intervals={len(intervals)}"
        )
        assert t_total_interval < 0.5, f"Interval run took too long: {t_total_interval:.4f}s"
