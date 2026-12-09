"""Tests for Polars vectorized expansion of billing intervals into hourly CUR rows.

Verifies:
1. (Retired) A legacy-CURObserver parity check used to live here; it was retired
   when `observers/cur.py` was deleted. `CUR2Observer` (schema-conformance
   tests in `tests/test_cur2_observer.py`) and the DuckDB reconciliation harness
   (`tests/test_duckdb_reconciliation.py`) are the current oracles for
   `expand_intervals_to_hours()`'s correctness.
2. Determinism check: two runs of expansion at the same seed produce identical
   Polars DataFrames, invariant to input interval ordering.
3. Varying usage curves with generator specs (linear storage growth, seasonal, seeded random).
4. Non-billable intervals (STOPPED, TERMINATED) produce zero rows.
5. Sub-hour and multi-hour intervals expand to the correct number of hourly records.
6. Explicit sort order guarantees stability across runs.
7. Hoisted timestamp formatting produces valid ISO-8601 hourly boundaries.
"""

from __future__ import annotations

import random
from datetime import datetime, timedelta

import polars as pl
import pytest

from curgen.billing_interval import BillingInterval, extract_billing_key
from curgen.expansion import (
    CUR_COLUMNS,
    GeneratorSpec,
    UsageGeneratorSpec,
    expand_intervals_to_hours,
    get_interval_cur_metadata,
)
from curgen.models import (
    EBSResource,
    EBSState,
    RDSResource,
    RDSState,
    ResourceState,
)
from curgen.pricing import PricingLoader

# The legacy-CURObserver parity check that used to live here (TestExpansionParityWithLegacyCURObserver)
# was retired when `observers/cur.py` was deleted; `CUR2Observer` (schema-conformance
# tests in `tests/test_cur2_observer.py`) and the DuckDB reconciliation harness (
# `tests/test_duckdb_reconciliation.py`) are the current oracles for
# `expand_intervals_to_hours()`'s correctness.


class TestExpansionDeterminism:
    """Test deterministic expansion guarantees."""

    def test_repeated_runs_produce_identical_dataframes(self) -> None:
        """Two runs of expansion at the same input produce identical Polars DataFrames."""
        t0 = datetime(2026, 1, 1, 0, 0, 0)
        t_end = t0 + timedelta(hours=10)

        intervals = [
            BillingInterval(
                resource_id=f"i-vm-{i}",
                resource_type="ec2",
                account_id="111122223333",
                region="us-east-1",
                start_time=t0,
                end_time=t_end,
                key=(ResourceState.RUNNING, "111122223333", "us-east-1", "c5.xlarge"),
                is_billable=True,
            )
            for i in range(10)
        ]

        # Attach seeded random generator spec to one resource
        generator_specs = {
            "i-vm-0": UsageGeneratorSpec(
                pattern="seeded_random",
                base_value=10.0,
                growth_rate=0.5,
                noise_scale=2.0,
                seed=999,
                target_attribute="multiplier",
            )
        }

        df1 = expand_intervals_to_hours(intervals, generator_specs=generator_specs)
        df2 = expand_intervals_to_hours(intervals, generator_specs=generator_specs)

        assert df1.equals(df2)
        assert df1.shape == (100, len(CUR_COLUMNS))

    def test_input_shuffling_preserves_deterministic_output(self) -> None:
        """Shuffling the input list of intervals yields the exact same sorted DataFrame."""
        t0 = datetime(2026, 1, 1, 0, 0, 0)
        t_end = t0 + timedelta(hours=5)

        intervals = [
            BillingInterval(
                resource_id=f"i-res-{i:03d}",
                resource_type="ec2",
                account_id="111122223333",
                region="us-east-1",
                start_time=t0,
                end_time=t_end,
                key=(ResourceState.RUNNING, "111122223333", "us-east-1", "t3.nano"),
                is_billable=True,
            )
            for i in range(25)
        ]

        df_original = expand_intervals_to_hours(intervals)

        # Shuffle intervals with fixed seed
        shuffled = list(intervals)
        random.Random(42).shuffle(shuffled)
        df_shuffled = expand_intervals_to_hours(shuffled)

        assert df_shuffled.equals(df_original)


class TestVaryingUsageGeneratorSpecs:
    """Test varying usage curves evaluated as vectorized Polars expressions."""

    def test_generator_spec_alias(self) -> None:
        """Verify GeneratorSpec is an alias for UsageGeneratorSpec."""
        assert GeneratorSpec is UsageGeneratorSpec

    def test_linear_s3_storage_growth(self) -> None:
        """S3 bucket storage growing linearly increases UnblendedCost each hour."""
        t0 = datetime(2026, 1, 1, 0, 0, 0)
        t_end = t0 + timedelta(hours=5)

        # 100 GB initial, growing 10 GB per hour
        base_gb = 100.0
        growth_gb = 10.0
        base_bytes = base_gb * (1024**3)
        growth_bytes = growth_gb * (1024**3)

        interval = BillingInterval(
            resource_id="arn:aws:s3:::growing-bucket",
            resource_type="s3",
            account_id="111122223333",
            region="us-east-1",
            start_time=t0,
            end_time=t_end,
            key=(ResourceState.ACTIVE, "111122223333", "us-east-1", "STANDARD", int(base_bytes)),
            is_billable=True,
        )

        spec = UsageGeneratorSpec(
            pattern="linear_growth",
            base_value=base_bytes,
            growth_rate=growth_bytes,
            target_attribute="storage_bytes",
        )

        loader = PricingLoader()
        df = expand_intervals_to_hours(
            [interval], pricing_loader=loader, generator_specs={"arn:aws:s3:::growing-bucket": spec}
        )

        assert len(df) == 5
        costs = [float(c) for c in df["lineItem/UnblendedCost"].to_list()]

        # Verify hourly rate is strictly increasing and matches pricing
        rate_per_gb_hour = loader.get_s3_hourly_price("STANDARD", 1.0, "us-east-1")
        for h, cost in enumerate(costs):
            expected_gb = base_gb + growth_gb * h
            expected_cost = expected_gb * rate_per_gb_hour
            assert pytest.approx(cost, rel=1e-6) == expected_cost

    def test_varying_cost_mid_hour_start_offsets_from_first_billed_hour(self) -> None:
        """hour_offset for a generator-spec interval starts at 0 on the first
        *billed* hour (the boundary after a mid-hour start), not the dropped
        partial hour, so growth curves aren't shifted by the fix.
        """
        t0 = datetime(2026, 1, 1, 0, 0, 43)
        t_end = datetime(2026, 1, 1, 3, 0, 0)
        base_gb = 100.0
        growth_gb = 10.0
        base_bytes = base_gb * (1024**3)
        growth_bytes = growth_gb * (1024**3)

        interval = BillingInterval(
            resource_id="arn:aws:s3:::midhour-bucket",
            resource_type="s3",
            account_id="111122223333",
            region="us-east-1",
            start_time=t0,
            end_time=t_end,
            key=(ResourceState.ACTIVE, "111122223333", "us-east-1", "STANDARD", int(base_bytes)),
            is_billable=True,
        )
        spec = UsageGeneratorSpec(
            pattern="linear_growth",
            base_value=base_bytes,
            growth_rate=growth_bytes,
            target_attribute="storage_bytes",
        )

        loader = PricingLoader()
        df = expand_intervals_to_hours(
            [interval], pricing_loader=loader, generator_specs={"arn:aws:s3:::midhour-bucket": spec}
        )

        # [00:00:43, 03:00:00) anchors at 01:00, 02:00 -> 2 rows, hour_offset 0, 1.
        assert len(df) == 2
        assert df["lineItem/UsageStartDate"].to_list() == [
            "2026-01-01T01:00:00Z",
            "2026-01-01T02:00:00Z",
        ]
        rate_per_gb_hour = loader.get_s3_hourly_price("STANDARD", 1.0, "us-east-1")
        costs = [float(c) for c in df["lineItem/UnblendedCost"].to_list()]
        for offset, cost in enumerate(costs):
            expected_gb = base_gb + growth_gb * offset
            assert pytest.approx(cost, rel=1e-6) == expected_gb * rate_per_gb_hour

    def test_seasonal_pattern_expression(self) -> None:
        """Seasonal sinusoidal pattern produces periodic usage fluctuations."""
        spec = UsageGeneratorSpec(
            pattern="seasonal",
            base_value=100.0,
            amplitude=20.0,
            period_hours=24.0,
        )

        # At h=0: 100.0; at h=6: 120.0; at h=12: 100.0; at h=18: 80.0; at h=24: 100.0
        val_0 = spec.evaluate(0)
        val_6 = spec.evaluate(6)
        val_12 = spec.evaluate(12)
        val_18 = spec.evaluate(18)
        val_24 = spec.evaluate(24)

        assert pytest.approx(val_0, abs=1e-4) == 100.0
        assert pytest.approx(val_6, abs=1e-4) == 120.0
        assert pytest.approx(val_12, abs=1e-4) == 100.0
        assert pytest.approx(val_18, abs=1e-4) == 80.0
        assert pytest.approx(val_24, abs=1e-4) == 100.0

    def test_seeded_random_pattern_reproducibility(self) -> None:
        """Seeded random generates reproducible noise with matching seeds and different with different seeds."""
        spec1 = UsageGeneratorSpec(
            pattern="seeded_random",
            base_value=50.0,
            growth_rate=1.0,
            noise_scale=10.0,
            seed=12345,
        )
        spec2 = UsageGeneratorSpec(
            pattern="seeded_random",
            base_value=50.0,
            growth_rate=1.0,
            noise_scale=10.0,
            seed=12345,
        )
        spec3 = UsageGeneratorSpec(
            pattern="seeded_random",
            base_value=50.0,
            growth_rate=1.0,
            noise_scale=10.0,
            seed=54321,
        )

        hours = list(range(10))
        vals1 = spec1.evaluate(hours)
        vals2 = spec2.evaluate(hours)
        vals3 = spec3.evaluate(hours)

        assert vals1 == vals2
        assert vals1 != vals3

    def test_min_max_clamping(self) -> None:
        """Generator spec enforces min_value and max_value bounds."""
        spec = UsageGeneratorSpec(
            pattern="linear",
            base_value=0.0,
            growth_rate=50.0,
            min_value=20.0,
            max_value=80.0,
        )
        # Without bounds: 0, 50, 100
        # With bounds: 20, 50, 80
        assert spec.evaluate(0) == 20.0
        assert spec.evaluate(1) == 50.0
        assert spec.evaluate(2) == 80.0

    def test_step_pattern(self) -> None:
        """Generator spec step pattern transitions at step_hour."""
        spec = UsageGeneratorSpec(
            pattern="step",
            base_value=10.0,
            growth_rate=50.0,
            step_hour=3.0,
        )
        assert spec.evaluate(0) == 10.0
        assert spec.evaluate(2) == 10.0
        assert spec.evaluate(3) == 60.0
        assert spec.evaluate(5) == 60.0


class TestNonBillableIntervals:
    """Test non-billable intervals produce zero rows."""

    def test_stopped_and_terminated_intervals_produce_zero_rows(self) -> None:
        """Intervals with is_billable=False produce zero rows."""
        t0 = datetime(2026, 1, 1, 0, 0, 0)
        t_end = t0 + timedelta(hours=10)

        intervals = [
            BillingInterval(
                resource_id="i-stopped",
                resource_type="ec2",
                account_id="111122223333",
                region="us-east-1",
                start_time=t0,
                end_time=t_end,
                key=(ResourceState.STOPPED, "111122223333", "us-east-1", "m5.large"),
                is_billable=False,
            ),
            BillingInterval(
                resource_id="arn:aws:rds:us-east-1:111122223333:db:stopped-db",
                resource_type="rds",
                account_id="111122223333",
                region="us-east-1",
                start_time=t0,
                end_time=t_end,
                key=(
                    ResourceState.ACTIVE,
                    RDSState.STOPPED,
                    "111122223333",
                    "us-east-1",
                    "mysql",
                    "db.t3.medium",
                    20,
                    "gp2",
                    0,
                    False,
                ),
                is_billable=False,
            ),
        ]

        df = expand_intervals_to_hours(intervals)
        assert len(df) == 0
        assert df.columns == CUR_COLUMNS


class TestIntervalDurationBoundaries:
    """Test sub-hour, multi-hour, and edge-case interval durations."""

    def test_zero_duration_interval_produces_zero_rows(self) -> None:
        """An interval with start_time == end_time produces zero rows."""
        t0 = datetime(2026, 1, 1, 0, 0, 0)
        interval = BillingInterval(
            resource_id="i-instant",
            resource_type="ec2",
            account_id="111122223333",
            region="us-east-1",
            start_time=t0,
            end_time=t0,
            key=(ResourceState.RUNNING, "111122223333", "us-east-1", "m5.large"),
            is_billable=True,
        )
        df = expand_intervals_to_hours([interval])
        assert len(df) == 0

    def test_sub_hour_interval_expands_to_single_hour(self) -> None:
        """A sub-hour interval (e.g. 30 minutes) produces exactly 1 hourly record for that hour."""
        t0 = datetime(2026, 1, 1, 10, 0, 0)
        t_sub = t0 + timedelta(minutes=30)

        interval = BillingInterval(
            resource_id="i-subhour",
            resource_type="ec2",
            account_id="111122223333",
            region="us-east-1",
            start_time=t0,
            end_time=t_sub,
            key=(ResourceState.RUNNING, "111122223333", "us-east-1", "m5.large"),
            is_billable=True,
        )
        df = expand_intervals_to_hours([interval])
        assert len(df) == 1
        assert df["lineItem/UsageStartDate"][0] == "2026-01-01T10:00:00Z"
        assert df["lineItem/UsageEndDate"][0] == "2026-01-01T11:00:00Z"

    def test_multi_hour_interval_expands_to_exact_hourly_count(self) -> None:
        """A multi-hour interval of 24h produces exactly 24 hourly records."""
        t0 = datetime(2026, 1, 1, 0, 0, 0)
        t_24 = t0 + timedelta(hours=24)

        interval = BillingInterval(
            resource_id="i-daylong",
            resource_type="ec2",
            account_id="111122223333",
            region="us-east-1",
            start_time=t0,
            end_time=t_24,
            key=(ResourceState.RUNNING, "111122223333", "us-east-1", "m5.large"),
            is_billable=True,
        )
        df = expand_intervals_to_hours([interval])
        assert len(df) == 24
        assert df["lineItem/UsageStartDate"][0] == "2026-01-01T00:00:00Z"
        assert df["lineItem/UsageStartDate"][23] == "2026-01-01T23:00:00Z"
        assert df["lineItem/UsageEndDate"][23] == "2026-01-02T00:00:00Z"

    def test_mid_hour_start_drops_the_boundary_hour(self) -> None:
        """A mid-hour start (e.g. pending -> running seconds after the tick)
        never bills the hour it lands in; billing starts at the next boundary.
        """
        t0 = datetime(2026, 1, 1, 0, 0, 43)
        t_end = datetime(2026, 1, 1, 3, 0, 0)

        interval = BillingInterval(
            resource_id="i-midhour",
            resource_type="ec2",
            account_id="111122223333",
            region="us-east-1",
            start_time=t0,
            end_time=t_end,
            key=(ResourceState.RUNNING, "111122223333", "us-east-1", "m5.large"),
            is_billable=True,
        )
        df = expand_intervals_to_hours([interval])
        # [00:00:43, 03:00:00) anchors at 01:00, 02:00 -> 2 rows, not 3.
        assert len(df) == 2
        assert df["lineItem/UsageStartDate"][0] == "2026-01-01T01:00:00Z"
        assert df["lineItem/UsageStartDate"][1] == "2026-01-01T02:00:00Z"

    def test_boundary_exact_start_bills_its_own_hour(self) -> None:
        """An interval starting exactly on an hour boundary is unaffected by the mid-hour fix."""
        t0 = datetime(2026, 1, 1, 10, 0, 0)
        t_end = t0 + timedelta(hours=2)

        interval = BillingInterval(
            resource_id="i-onboundary",
            resource_type="ec2",
            account_id="111122223333",
            region="us-east-1",
            start_time=t0,
            end_time=t_end,
            key=(ResourceState.RUNNING, "111122223333", "us-east-1", "m5.large"),
            is_billable=True,
        )
        df = expand_intervals_to_hours([interval])
        assert len(df) == 2
        assert df["lineItem/UsageStartDate"][0] == "2026-01-01T10:00:00Z"
        assert df["lineItem/UsageStartDate"][1] == "2026-01-01T11:00:00Z"

    def test_sub_hour_interval_entirely_within_partial_hour_bills_nothing(self) -> None:
        """An interval starting and ending within the same partial hour yields zero rows."""
        t0 = datetime(2026, 1, 1, 0, 0, 43)
        t_end = datetime(2026, 1, 1, 0, 0, 50)

        interval = BillingInterval(
            resource_id="i-subhour-partial",
            resource_type="ec2",
            account_id="111122223333",
            region="us-east-1",
            start_time=t0,
            end_time=t_end,
            key=(ResourceState.RUNNING, "111122223333", "us-east-1", "m5.large"),
            is_billable=True,
        )
        df = expand_intervals_to_hours([interval])
        assert len(df) == 0


class TestHoistedTimestampFormatting:
    """Test hoisted ISO-8601 timestamp precomputation."""

    def test_hoisted_timestamp_format(self) -> None:
        """Verify that timestamps strictly adhere to '%Y-%m-%dT%H:%M:%SZ' format."""
        t0 = datetime(2026, 6, 15, 12, 0, 0)
        t_end = t0 + timedelta(hours=3)

        interval = BillingInterval(
            resource_id="i-test-ts",
            resource_type="ec2",
            account_id="111122223333",
            region="us-east-1",
            start_time=t0,
            end_time=t_end,
            key=(ResourceState.RUNNING, "111122223333", "us-east-1", "t3.nano"),
            is_billable=True,
        )
        df = expand_intervals_to_hours([interval])

        expected_starts = [
            "2026-06-15T12:00:00Z",
            "2026-06-15T13:00:00Z",
            "2026-06-15T14:00:00Z",
        ]
        expected_ends = [
            "2026-06-15T13:00:00Z",
            "2026-06-15T14:00:00Z",
            "2026-06-15T15:00:00Z",
        ]

        assert df["lineItem/UsageStartDate"].to_list() == expected_starts
        assert df["lineItem/UsageEndDate"].to_list() == expected_ends


class TestIntervalCURMetadataNoneKeySlots:
    """Regression tests: None-valued key slots must not crash
    get_interval_cur_metadata (models allow iops/throughput to be None for
    volume/storage types without provisioned IOPS, e.g. gp2)."""

    def test_ebs_gp2_with_none_iops_and_throughput_resolves_with_defaults(self) -> None:
        t0 = datetime(2026, 6, 15, 12, 0, 0)
        ebs = EBSResource(
            id="vol-gp2none",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.RUNNING,
            ebs_state=EBSState.IN_USE,
            created_at=t0,
            volume_type="gp2",
            size_gb=50,
            iops=None,
            throughput=None,
        )
        key = extract_billing_key(ebs)
        assert key[5] is None
        assert key[6] is None

        interval = BillingInterval(
            resource_id="vol-gp2none",
            resource_type="ebs",
            account_id="123456789012",
            region="us-east-1",
            start_time=t0,
            end_time=t0 + timedelta(hours=1),
            key=key,
            is_billable=True,
        )
        loader = PricingLoader()

        meta = get_interval_cur_metadata(interval, loader)

        assert meta.product_code == "AmazonEC2"
        assert meta.volume_type == "gp2"
        assert meta.base_rate > 0

    def test_rds_with_none_iops_resolves_with_default(self) -> None:
        t0 = datetime(2026, 6, 15, 12, 0, 0)
        rds = RDSResource(
            id="arn:aws:rds:us-east-1:123456789012:db:test-db-none-iops",
            account_id="123456789012",
            region="us-east-1",
            state=ResourceState.ACTIVE,
            rds_state=RDSState.AVAILABLE,
            created_at=t0,
            engine="mysql",
            db_instance_class="db.r5.large",
            allocated_storage=100,
            storage_type="gp2",
            iops=None,
            multi_az=False,
            db_instance_arn="arn:aws:rds:us-east-1:123456789012:db:test-db-none-iops",
            db_instance_identifier="test-db-none-iops",
        )
        key = extract_billing_key(rds)
        assert key[8] is None

        interval = BillingInterval(
            resource_id="test-db-none-iops",
            resource_type="rds",
            account_id="123456789012",
            region="us-east-1",
            start_time=t0,
            end_time=t0 + timedelta(hours=1),
            key=key,
            is_billable=True,
        )
        loader = PricingLoader()

        meta = get_interval_cur_metadata(interval, loader)

        assert meta.product_code == "AmazonRDS"
        assert meta.base_rate > 0


class TestEmptyIntervals:
    """Test expansion behavior on empty input."""

    def test_empty_list_returns_schema_conformant_dataframe(self) -> None:
        """expand_intervals_to_hours([]) returns empty DataFrame with CUR_COLUMNS."""
        df = expand_intervals_to_hours([])
        assert len(df) == 0
        assert df.columns == CUR_COLUMNS
        for col in CUR_COLUMNS:
            assert df.schema[col] == pl.String
