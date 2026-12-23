"""Polars expansion of billing intervals into hourly rows, and usage generator curves.

The renderers' own expansion is in ``curgen.hourly`` (``tests/test_hourly.py``).
This module covers ``expand_intervals_to_hours``, the generator specs it
evaluates, and the metadata lookup every renderer prices intervals through.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import polars as pl
import pytest

from curgen.billing_interval import BillingInterval
from curgen.expansion import (
    CUR_COLUMNS,
    UsageGeneratorSpec,
    expand_intervals_to_hours,
    get_interval_cur_metadata,
)
from curgen.models import RDSState, ResourceState
from curgen.pricing import PricingLoader

T0 = datetime(2026, 1, 1)
ACCOUNT_ID = "111122223333"
REGION = "us-east-1"


def _interval(
    start: datetime,
    end: datetime,
    *,
    resource_id: str = "i-1",
    resource_type: str = "ec2",
    key: tuple[Any, ...] = (ResourceState.RUNNING, ACCOUNT_ID, REGION, "m5.large"),
    is_billable: bool = True,
) -> BillingInterval:
    return BillingInterval(
        resource_id=resource_id,
        resource_type=resource_type,
        account_id=ACCOUNT_ID,
        region=REGION,
        start_time=start,
        end_time=end,
        key=key,
        is_billable=is_billable,
    )


@pytest.mark.parametrize(
    ("start", "end", "billed_hours"),
    [
        pytest.param(T0, T0, [], id="zero-length"),
        pytest.param(T0, T0 + timedelta(minutes=30), [0], id="partial-end-bills-the-hour"),
        pytest.param(T0, T0 + timedelta(hours=3), [0, 1, 2], id="whole-hours"),
        pytest.param(
            T0 + timedelta(seconds=43), T0 + timedelta(hours=3), [1, 2], id="mid-hour-start"
        ),
        pytest.param(
            T0 + timedelta(seconds=43), T0 + timedelta(seconds=50), [], id="inside-one-hour"
        ),
    ],
)
def test_an_interval_bills_the_hours_it_is_running_at_the_tick(
    start: datetime, end: datetime, billed_hours: list[int]
) -> None:
    df = expand_intervals_to_hours([_interval(start, end)])
    assert df.columns == CUR_COLUMNS
    assert df["lineItem/UsageStartDate"].to_list() == [
        f"2026-01-01T{hour:02d}:00:00Z" for hour in billed_hours
    ]
    assert df["lineItem/UsageEndDate"].to_list() == [
        f"2026-01-01T{hour + 1:02d}:00:00Z" for hour in billed_hours
    ]


def test_non_billable_and_empty_input_keep_the_schema() -> None:
    stopped = _interval(T0, T0 + timedelta(hours=10), is_billable=False)
    for intervals in ([], [stopped]):
        df = expand_intervals_to_hours(intervals)
        assert df.height == 0
        assert df.schema == dict.fromkeys(CUR_COLUMNS, pl.String)


def test_output_does_not_depend_on_input_order() -> None:
    intervals = [_interval(T0, T0 + timedelta(hours=5), resource_id=f"i-{n:02d}") for n in range(8)]
    forward = expand_intervals_to_hours(intervals)
    assert forward.height == 40
    assert expand_intervals_to_hours(intervals[::-1]).equals(forward)


class TestUsageGenerators:
    """Usage curves evaluated as vectorized Polars expressions."""

    @pytest.mark.parametrize(
        ("offset", "rows"),
        [(timedelta(0), 3), (timedelta(seconds=43), 2)],
        ids=["tick", "mid-hour"],
    )
    def test_linear_s3_growth_starts_at_the_first_billed_hour(
        self, offset: timedelta, rows: int
    ) -> None:
        """A dropped partial hour must not shift the growth curve by one step."""
        gib = 1024**3
        interval = _interval(
            T0 + offset,
            T0 + timedelta(hours=3),
            resource_id="arn:aws:s3:::growing",
            resource_type="s3",
            key=(ResourceState.ACTIVE, ACCOUNT_ID, REGION, "STANDARD", 100 * gib),
        )
        spec = UsageGeneratorSpec(
            pattern="linear_growth",
            base_value=100.0 * gib,
            growth_rate=10.0 * gib,
            target_attribute="storage_bytes",
        )
        loader = PricingLoader()
        df = expand_intervals_to_hours(
            [interval], pricing_loader=loader, generator_specs={interval.resource_id: spec}
        )
        per_gb = loader.get_s3_hourly_price("STANDARD", 1.0, REGION)
        assert [float(cost) for cost in df["lineItem/UnblendedCost"]] == pytest.approx(
            [(100 + 10 * step) * per_gb for step in range(rows)], rel=1e-6
        )

    @pytest.mark.parametrize(
        ("fields", "expected"),
        [
            pytest.param(
                {"pattern": "seasonal", "base_value": 100, "amplitude": 20, "period_hours": 24},
                {0: 100, 6: 120, 12: 100, 18: 80, 24: 100},
                id="seasonal",
            ),
            pytest.param(
                {"pattern": "step", "base_value": 10, "growth_rate": 50, "step_hour": 3},
                {0: 10, 2: 10, 3: 60, 5: 60},
                id="step",
            ),
            pytest.param(
                {
                    "pattern": "linear",
                    "base_value": 0,
                    "growth_rate": 50,
                    "min_value": 20,
                    "max_value": 80,
                },
                {0: 20, 1: 50, 2: 80},
                id="clamped",
            ),
        ],
    )
    def test_pattern_values(self, fields: dict[str, Any], expected: dict[int, float]) -> None:
        spec = UsageGeneratorSpec(**fields)
        assert {hour: spec.evaluate(hour) for hour in expected} == pytest.approx(expected)

    def test_seeded_noise_depends_only_on_the_seed(self) -> None:
        def values(seed: int) -> Any:
            return UsageGeneratorSpec(
                pattern="seeded_random",
                base_value=50.0,
                growth_rate=1.0,
                noise_scale=10.0,
                seed=seed,
            ).evaluate(list(range(10)))

        first = values(12345)
        assert first == values(12345)
        assert first != values(54321)
        assert all(abs(value - (50 + hour)) <= 10 for hour, value in enumerate(first))


@pytest.mark.parametrize(
    ("resource_type", "key", "none_slots", "product_code"),
    [
        (
            "ebs",
            (ResourceState.RUNNING, ACCOUNT_ID, REGION, "gp2", 50, None, None),
            (5, 6),
            "AmazonEC2",
        ),
        (
            "rds",
            (
                ResourceState.ACTIVE,
                RDSState.AVAILABLE,
                ACCOUNT_ID,
                REGION,
                "mysql",
                "db.r5.large",
                100,
                "gp2",
                None,
                False,
                "8.0",
                False,
                "yr1_yr2",
            ),
            (8,),
            "AmazonRDS",
        ),
    ],
    ids=["ebs-gp2", "rds-gp2"],
)
def test_missing_provisioned_iops_prices_like_zero(
    resource_type: str, key: tuple[Any, ...], none_slots: tuple[int, ...], product_code: str
) -> None:
    """Volume types without provisioned IOPS carry ``None`` in the key, and must still price."""
    loader = PricingLoader()

    def metadata(key: tuple[Any, ...]) -> Any:
        interval = _interval(T0, T0 + timedelta(hours=1), resource_type=resource_type, key=key)
        return get_interval_cur_metadata(interval, loader)

    zeroed = tuple(0 if slot in none_slots else value for slot, value in enumerate(key))
    meta = metadata(key)
    assert meta == metadata(zeroed)
    assert meta.product_code == product_code
    assert meta.base_rate > 0


@pytest.mark.parametrize(
    ("base_state", "rds_state", "expected_usage_types"),
    [
        (
            ResourceState.ACTIVE,
            RDSState.AVAILABLE,
            {
                "InstanceUsage:db.m5.large",
                "RDS:PIOPS-Storage",
                "RDS:PIOPS",
            },
        ),
        (
            ResourceState.STOPPED,
            RDSState.STOPPED,
            {"RDS:PIOPS-Storage", "RDS:PIOPS"},
        ),
    ],
    ids=["available", "stopped"],
)
def test_legacy_rds_expansion_emits_one_row_per_line_item(
    base_state: ResourceState,
    rds_state: RDSState,
    expected_usage_types: set[str],
) -> None:
    """Legacy expansion agrees with modern renderers on zeroed/continued RDS components."""
    loader = PricingLoader()
    key = (
        base_state,
        rds_state,
        ACCOUNT_ID,
        REGION,
        "postgres",
        "db.m5.large",
        100,
        "io1",
        2000,
        False,
        "8.0",
        False,
        "yr1_yr2",
    )
    interval = _interval(
        T0,
        T0 + timedelta(hours=1),
        resource_id="arn:aws:rds:us-east-1:111122223333:db:d",
        resource_type="rds",
        key=key,
    )
    df = expand_intervals_to_hours([interval], pricing_loader=loader)
    rows = {row["lineItem/UsageType"]: row for row in df.to_dicts()}
    assert set(rows) == expected_usage_types

    region = loader.pricing_data["services"]["rds"][REGION]
    expected_costs = {
        "InstanceUsage:db.m5.large": float(region["postgres"]["db.m5.large"]["hourly_price"]),
        "RDS:PIOPS-Storage": 100 * float(region["storage"]["io1_per_gb_month"]) / 730,
        "RDS:PIOPS": 2000 * float(region["storage"]["io1_per_iops_month"]) / 730,
    }
    for usage_type, row in rows.items():
        assert row["lineItem/ProductCode"] == "AmazonRDS"
        assert row["product/instanceType"] == "db.m5.large"
        assert float(row["lineItem/UnblendedCost"]) == pytest.approx(expected_costs[usage_type])
