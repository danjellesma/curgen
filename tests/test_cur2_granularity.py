"""``--cur-granularity daily`` / ``output.cur.granularity: daily``: one CUR 2.0 granularity.

A daily run rolls every hourly row up to its UTC day in every billing period --
resource usage, commitment-covered usage, unused commitment, hourly recurring fees
and split cost allocation rows -- so the file never mixes hourly and daily rows.
Rows that are not hourly (one-off fees, monthly ``RIFee``, credits, refunds, tax,
support and monthly Marketplace fees) pass through. Daily totals and column
nullness match the hourly run, and the default hourly output is unchanged.

The scenario below combines EC2 with a Reserved Instance and a Savings Plan, EKS
and ECS split cost allocation hosts, demand variation (unequal hourly quantities),
mid-day tag changes, credits, a refund, tax and an EDP discount, and it crosses a
calendar month boundary.
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from curgen.cur2_files import cur2_parquet_files, read_cur2_table
from tests.cli_helpers import read_manifest, simulate, write_scenario

ACCOUNT_ID = "111122223333"
CLUSTER = "kelp-ecs"

#: Line-item types a daily rollup must merge to one group per UTC day.
ROLLUP_TYPES = frozenset(
    {
        "Usage",
        "DiscountedUsage",
        "SavingsPlanCoveredUsage",
        "SavingsPlanNegation",
        "SavingsPlanRecurringFee",
    }
)

#: The effective (amortized) cost column each line item type draws, falling back
#: to ``line_item_unblended_cost`` for everything else (see the output spec).
EFFECTIVE_COLUMNS = {
    "DiscountedUsage": "reservation_effective_cost",
    "SavingsPlanCoveredUsage": "savings_plan_savings_plan_effective_cost",
    "SavingsPlanNegation": "savings_plan_savings_plan_effective_cost",
}
NET_COLUMNS = {
    "DiscountedUsage": "reservation_net_effective_cost",
    "SavingsPlanCoveredUsage": "savings_plan_net_savings_plan_effective_cost",
    "SavingsPlanNegation": "savings_plan_net_savings_plan_effective_cost",
}

#: Additive columns the daily rollup sums and whose nullness must match hourly.
NULLABLE_SUMMED_COLUMNS = (
    "line_item_unblended_cost",
    "line_item_net_unblended_cost",
    "pricing_public_on_demand_cost",
    "line_item_usage_amount",
    "reservation_effective_cost",
    "reservation_net_effective_cost",
    "reservation_amortized_upfront_cost_for_usage",
    "reservation_net_amortized_upfront_cost_for_usage",
    "reservation_recurring_fee_for_usage",
    "reservation_net_recurring_fee_for_usage",
    "savings_plan_savings_plan_effective_cost",
    "savings_plan_net_savings_plan_effective_cost",
    "savings_plan_total_commitment_to_date",
    "savings_plan_used_commitment",
    "savings_plan_amortized_upfront_commitment_for_billing_period",
    "savings_plan_net_amortized_upfront_commitment_for_billing_period",
    "savings_plan_recurring_commitment_for_billing_period",
    "savings_plan_net_recurring_commitment_for_billing_period",
    "split_line_item_reserved_usage",
    "split_line_item_actual_usage",
    "split_line_item_split_usage",
    "split_line_item_split_usage_ratio",
    "split_line_item_split_cost",
    "split_line_item_unused_cost",
    "split_line_item_net_split_cost",
    "split_line_item_net_unused_cost",
    "split_line_item_public_on_demand_split_cost",
    "split_line_item_public_on_demand_unused_cost",
)

SCENARIO: dict[str, Any] = {
    "scenario_name": "CUR granularity",
    "version": "1.0",
    "company": "Test Corp",
    "seed": 7,
    "simulation": {
        "start_date": "2026-01-30T00:00:00",
        "duration_hours": 54,
        "accounts": [{"id": ACCOUNT_ID, "name": "prod", "regions": ["us-east-1"]}],
    },
    "output": {"split_cost_allocation": True},
    "baseline": {
        "resources": [
            {
                "service": "ec2",
                "account_id": ACCOUNT_ID,
                "count": 2,
                "instance_type": "m5.large",
                "age_days": 30,
                "tags": {"team": "platform", "env": "prod"},
            }
        ]
    },
    "discount": {"type": "edp", "percent": 10, "services": {"ec2": 12}},
    "commitments": [
        {
            "type": "reserved_instance",
            "name": "ri-m5-large",
            "region": "us-east-1",
            "instance_type": "m5.large",
            "count": 2,
            "scope": "Region",
            "payment_option": "Partial Upfront",
            "term": "1yr",
            "owner_account_id": ACCOUNT_ID,
            "sharing_enabled": True,
            "discount_rate": "0.40",
        },
        {
            "type": "savings_plan",
            "name": "sp-compute",
            "offering_type": "ComputeSavingsPlans",
            "hourly_commitment": "0.05",
            "term": "1yr",
            "payment_option": "No Upfront",
            "owner_account_id": ACCOUNT_ID,
            "sharing_enabled": True,
            "discount_rate": "0.28",
        },
    ],
    "credits": [
        {
            "name": "support-credit",
            "amount": "4.00",
            "start": "2026-01-30",
            "expires": "2026-02-03",
            "account_ids": [ACCOUNT_ID],
        }
    ],
    "refunds": [
        {
            "name": "goodwill",
            "amount": "0.40",
            "date": "2026-01-31",
            "account_id": ACCOUNT_ID,
            "product_code": "AmazonEC2",
        }
    ],
    "tax": [{"tax_type": "USSalesTax", "rate": "0.08"}],
    "demand": {
        "enabled": True,
        "trend_pct_per_month": 5,
        "noise": 0.15,
        "seasonality": {"profile": "b2b"},
    },
    "scripted_events": [
        {
            "hour": 0,
            "action": "launch_instances",
            "account_id": ACCOUNT_ID,
            "count": 2,
            "instance_type": "m5.xlarge",
            "tags": {"team": "platform", "ecs-cluster": CLUSTER, "env": "prod"},
        },
        {
            "hour": 0,
            "action": "create_eks_clusters",
            "account_id": ACCOUNT_ID,
            "count": 1,
            "cluster_name": "kelp",
            "kubernetes_version": "1.31",
            "tags": {"team": "platform"},
        },
        {
            "hour": 0,
            "action": "create_eks_nodegroups",
            "account_id": ACCOUNT_ID,
            "count": 1,
            "cluster_name": "kelp",
            "nodegroup_name": "general",
            "instance_types": ["m5.large"],
            "desired_size": 2,
            "min_size": 1,
            "max_size": 4,
            "disk_size": 20,
            "tags": {"team": "platform", "service": "nodes-general"},
        },
        {
            "hour": 0,
            "action": "create_ecs_clusters",
            "account_id": ACCOUNT_ID,
            "count": 1,
            "cluster_name": CLUSTER,
            "tags": {"team": "platform"},
        },
        {
            "hour": 0,
            "action": "create_ecs_services",
            "account_id": ACCOUNT_ID,
            "count": 1,
            "cluster_name": CLUSTER,
            "service_name": "web",
            "launch_type": "EC2",
            "desired_size": 4,
            "cpu": "512",
            "memory": "1024",
            "tags": {"team": "platform"},
        },
        {
            "hour": 10,
            "action": "modify_tags",
            "selector": "resource_type=ec2,tag:team=platform",
            "tags": {"team": "platform", "env": "prod", "cost-center": "42"},
        },
        {
            "hour": 12,
            "action": "purchase_reserved_instance",
            "instance_type": "m5.large",
            "count": 1,
            "payment_option": "All Upfront",
            "term": "1yr",
            "discount_rate": "0.42",
            "name": "ri-upfront-mid",
            "region": "us-east-1",
        },
        {
            "hour": 12,
            "action": "purchase_savings_plan",
            "hourly_commitment": "0.05",
            "offering_type": "ComputeSavingsPlans",
            "payment_option": "Partial Upfront",
            "term": "1yr",
            "discount_rate": "0.28",
            "name": "sp-upfront-mid",
        },
        {
            "hour": 34,
            "action": "modify_tags",
            "selector": "resource_type=ec2,tag:team=platform",
            "tags": {"team": "platform", "env": "prod", "cost-center": "43"},
        },
    ],
}


@pytest.fixture(scope="module")
def runs(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    """Hourly, daily, repeated daily and ``--fidelity aggregated --cur-granularity daily``."""
    root = tmp_path_factory.mktemp("granularity")
    scenario = write_scenario(root / "scenario.yaml", SCENARIO)
    return {
        "scenario": scenario,
        "hourly": simulate(scenario, root / "hourly"),
        "daily": simulate(scenario, root / "daily", "--cur-granularity", "daily"),
        "daily_again": simulate(scenario, root / "daily_again", "--cur-granularity", "daily"),
        "aggregated_daily": simulate(
            scenario,
            root / "aggregated_daily",
            "--fidelity",
            "aggregated",
            "--cur-granularity",
            "daily",
        ),
    }


def _rows(run: Path) -> list[dict[str, Any]]:
    return read_cur2_table(run).to_pylist()


def _effective(row: dict[str, Any]) -> float:
    column = EFFECTIVE_COLUMNS.get(row["line_item_line_item_type"], "line_item_unblended_cost")
    value = row[column]
    if value is None and column != "line_item_unblended_cost":
        value = row["line_item_unblended_cost"]
    return float(value or 0.0)


def _net(row: dict[str, Any]) -> float:
    column = NET_COLUMNS.get(row["line_item_line_item_type"], "line_item_net_unblended_cost")
    value = row[column]
    return float(value) if value is not None else _effective(row)


def _day_key(row: dict[str, Any]) -> tuple[Any, ...]:
    return (
        row["line_item_line_item_type"],
        row["line_item_usage_account_id"],
        row["line_item_product_code"],
        row["line_item_usage_type"],
        row["line_item_resource_id"],
        row["line_item_usage_start_date"].date(),
    )


#: Columns that are not part of a daily row's identity: they are summed,
#: derived from summed values, or identify the row/time itself.
_IDENTITY_EXCLUDED = frozenset(
    {
        "identity_line_item_id",
        "identity_time_interval",
        "line_item_usage_start_date",
        "line_item_usage_end_date",
        "line_item_unblended_cost",
        "line_item_net_unblended_cost",
        "line_item_blended_cost",
        "pricing_public_on_demand_cost",
        "line_item_usage_amount",
        "line_item_normalized_usage_amount",
        "reservation_effective_cost",
        "reservation_net_effective_cost",
        "reservation_amortized_upfront_cost_for_usage",
        "reservation_net_amortized_upfront_cost_for_usage",
        "reservation_recurring_fee_for_usage",
        "reservation_net_recurring_fee_for_usage",
        "savings_plan_savings_plan_effective_cost",
        "savings_plan_net_savings_plan_effective_cost",
        "savings_plan_total_commitment_to_date",
        "savings_plan_used_commitment",
        "savings_plan_amortized_upfront_commitment_for_billing_period",
        "savings_plan_net_amortized_upfront_commitment_for_billing_period",
        "savings_plan_recurring_commitment_for_billing_period",
        "savings_plan_net_recurring_commitment_for_billing_period",
        "split_line_item_reserved_usage",
        "split_line_item_actual_usage",
        "split_line_item_split_usage",
        "split_line_item_split_usage_ratio",
        "split_line_item_split_cost",
        "split_line_item_unused_cost",
        "split_line_item_net_split_cost",
        "split_line_item_net_unused_cost",
        "split_line_item_public_on_demand_split_cost",
        "split_line_item_public_on_demand_unused_cost",
        "discount",
        "discount_total_discount",
    }
)


def _identity(row: dict[str, Any]) -> tuple[Any, ...]:
    """Every non-additive column that makes two rolled-up rows distinct."""

    def hashable(value: Any) -> Any:
        if isinstance(value, dict):
            return tuple(sorted(value.items()))
        if isinstance(value, list):
            return tuple(hashable(item) for item in value)
        return value

    return tuple(
        (name, hashable(row[name])) for name in sorted(row) if name not in _IDENTITY_EXCLUDED
    )


def _is_rolled_usage(row: dict[str, Any]) -> bool:
    """Whether the row is an hourly usage-like row the daily rollup must collapse."""
    if row["line_item_product_code"].startswith("AWSSupport"):
        return False
    return (
        row["line_item_line_item_type"] in ROLLUP_TYPES
        or row["split_line_item_parent_resource_id"] is not None
    )


class TestUniformGranularity:
    def test_daily_rows_never_cross_a_utc_day(self, runs: dict[str, Path]) -> None:
        rows = _rows(runs["daily"])
        assert rows
        checked = 0
        for row in rows:
            if not _is_rolled_usage(row):
                continue
            checked += 1
            start = row["line_item_usage_start_date"]
            end = row["line_item_usage_end_date"]
            assert start < end
            assert start.date() == (end - timedelta(microseconds=1)).date(), row[
                "identity_time_interval"
            ]
        assert checked
        assert any(row["split_line_item_parent_resource_id"] for row in rows)

    def test_no_duplicate_rolled_group_survives_unmerged(self, runs: dict[str, Path]) -> None:
        """Every rollable group has one row per day, not a leftover hour beside it."""
        seen: set[tuple[Any, ...]] = set()
        duplicates = []
        for row in _rows(runs["daily"]):
            if not _is_rolled_usage(row):
                continue
            key = (_identity(row), row["line_item_usage_start_date"].date())
            if key in seen:
                duplicates.append(key)
            seen.add(key)
        assert not duplicates, duplicates[:3]

    def test_daily_has_fewer_rows_than_hourly(self, runs: dict[str, Path]) -> None:
        hourly = _rows(runs["hourly"])
        daily = _rows(runs["daily"])
        assert len(daily) < len(hourly)

    def test_fidelity_aggregated_does_not_break_daily_granularity(
        self, runs: dict[str, Path]
    ) -> None:
        daily = [path.read_bytes() for path in cur2_parquet_files(runs["daily"])]
        aggregated = [path.read_bytes() for path in cur2_parquet_files(runs["aggregated_daily"])]
        assert daily == aggregated

    def test_hourly_is_still_hourly(self, runs: dict[str, Path]) -> None:
        rows = _rows(runs["hourly"])
        assert any(
            row["line_item_usage_end_date"] - row["line_item_usage_start_date"]
            == timedelta(hours=1)
            for row in rows
            if row["line_item_line_item_type"] in ROLLUP_TYPES
        )
        assert any(
            row["line_item_usage_end_date"] - row["line_item_usage_start_date"] > timedelta(hours=1)
            for row in rows
        ), "the delivery/refund or RIFee rows should still span longer periods"


class TestReconciliation:
    def test_manifest_records_daily_granularity(self, runs: dict[str, Path]) -> None:
        assert read_manifest(runs["daily"])["output"]["cur"]["granularity"] == "daily"
        assert "granularity" not in read_manifest(runs["hourly"])["output"]["cur"]

    def test_totals_and_nullness_match_hourly(self, runs: dict[str, Path]) -> None:
        hourly = _rows(runs["hourly"])
        daily = _rows(runs["daily"])
        hourly_totals: dict[tuple[Any, ...], list[float]] = defaultdict(lambda: [0.0] * 5)
        daily_totals: dict[tuple[Any, ...], list[float]] = defaultdict(lambda: [0.0] * 5)
        hourly_present: dict[tuple[Any, ...], set[str]] = defaultdict(set)
        daily_present: dict[tuple[Any, ...], set[str]] = defaultdict(set)

        def collect(
            rows: list[dict[str, Any]],
            totals: dict[tuple[Any, ...], list[float]],
            present: dict[tuple[Any, ...], set[str]],
        ) -> None:
            for row in rows:
                key = _day_key(row)
                values = totals[key]
                values[0] += row["line_item_unblended_cost"] or 0.0
                values[1] += row["line_item_net_unblended_cost"] or 0.0
                values[2] += _effective(row)
                values[3] += row["pricing_public_on_demand_cost"] or 0.0
                values[4] += row["line_item_usage_amount"] or 0.0
                for name in NULLABLE_SUMMED_COLUMNS:
                    if row[name] is not None:
                        present[key].add(name)

        collect(hourly, hourly_totals, hourly_present)
        collect(daily, daily_totals, daily_present)
        assert hourly_totals.keys() == daily_totals.keys()
        for key, expected in hourly_totals.items():
            actual = daily_totals[key]
            for index in range(5):
                assert actual[index] == pytest.approx(expected[index], rel=1e-9, abs=1e-9), (
                    key,
                    index,
                    actual[index],
                    expected[index],
                )
            assert daily_present[key] == hourly_present[key], key

    def test_split_rows_carry_daily_totals_and_a_consistent_ratio(
        self, runs: dict[str, Path]
    ) -> None:
        hourly = [
            row
            for row in _rows(runs["hourly"])
            if row["split_line_item_parent_resource_id"] is not None
        ]
        daily = [
            row
            for row in _rows(runs["daily"])
            if row["split_line_item_parent_resource_id"] is not None
        ]
        assert hourly and daily

        def split_totals(rows: list[dict[str, Any]]) -> dict[tuple[Any, ...], float]:
            totals: dict[tuple[Any, ...], float] = defaultdict(float)
            for row in rows:
                key = _day_key(row)
                totals[key] += (row["split_line_item_split_cost"] or 0.0) + (
                    row["split_line_item_unused_cost"] or 0.0
                )
            return totals

        assert split_totals(daily).keys() == split_totals(hourly).keys()
        for key, expected in split_totals(hourly).items():
            assert split_totals(daily)[key] == pytest.approx(expected, rel=1e-9, abs=1e-9)

        # Recover each host hour's capacity denominator from the hourly rows
        # (usage / ratio, the max(capacity, total_split) the allocator used) and
        # check each daily row's ratio equals its day usage over the summed day
        # capacity.
        per_hour: dict[tuple[str, str, date, Any], list[float]] = defaultdict(lambda: [0.0, 0.0])
        for row in hourly:
            key = (
                row["split_line_item_parent_resource_id"],
                row["line_item_usage_type"],
                row["line_item_usage_start_date"].date(),
                row["line_item_usage_start_date"],
            )
            per_hour[key][0] += row["split_line_item_split_usage"] or 0.0
            per_hour[key][1] += row["split_line_item_split_usage_ratio"] or 0.0
        day_denominator: dict[tuple[str, str, date], float] = defaultdict(float)
        for (parent, usage_type, day, _hour), (usage, ratio) in per_hour.items():
            assert ratio > 0
            day_denominator[(parent, usage_type, day)] += usage / ratio

        ratios_by_host_day: dict[tuple[str, str, date], float] = defaultdict(float)
        for row in daily:
            key = (
                row["split_line_item_parent_resource_id"],
                row["line_item_usage_type"],
                row["line_item_usage_start_date"].date(),
            )
            denominator = day_denominator[key]
            assert denominator > 0
            expected_ratio = row["split_line_item_split_usage"] / denominator
            assert row["split_line_item_split_usage_ratio"] == pytest.approx(
                expected_ratio, rel=1e-9, abs=1e-12
            )
            assert row["line_item_usage_amount"] == pytest.approx(
                row["split_line_item_split_usage"], rel=1e-12, abs=1e-12
            )
            assert 0.0 < row["split_line_item_split_usage_ratio"] <= 1.0
            ratios_by_host_day[key] += row["split_line_item_split_usage_ratio"]
        for ratio_sum in ratios_by_host_day.values():
            assert ratio_sum <= 1.0 + 1e-9

    def test_daily_split_rows_reconcile_with_daily_host_rows(self, runs: dict[str, Path]) -> None:
        rows = _rows(runs["daily"])
        split: dict[tuple[str, date], float] = defaultdict(float)
        host: dict[tuple[str, date], float] = defaultdict(float)
        for row in rows:
            day = row["line_item_usage_start_date"].date()
            if row["split_line_item_parent_resource_id"] is not None:
                split[(row["split_line_item_parent_resource_id"], day)] += (
                    row["split_line_item_split_cost"] or 0.0
                ) + (row["split_line_item_unused_cost"] or 0.0)
            elif row["line_item_line_item_type"] in (
                "Usage",
                "DiscountedUsage",
                "SavingsPlanCoveredUsage",
                "SavingsPlanNegation",
            ):
                host[(row["line_item_resource_id"], day)] += _effective(row)
        assert split
        for key, total in split.items():
            assert key in host, f"split rows for {key} have no host row"
            assert total == pytest.approx(host[key], rel=1e-9, abs=1e-6), key


class TestDeterminismAndDefault:
    def test_two_daily_runs_are_byte_identical(self, runs: dict[str, Path]) -> None:
        def digests(run: Path) -> dict[str, str]:
            return {
                path.relative_to(run).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in [*cur2_parquet_files(run), run / "manifest.json"]
            }

        assert digests(runs["daily"]) == digests(runs["daily_again"])

    def test_hourly_flag_matches_default_output(self, tmp_path: Path) -> None:
        scenario = write_scenario(tmp_path / "scenario.yaml", SCENARIO)
        default = simulate(scenario, tmp_path / "default")
        explicit = simulate(scenario, tmp_path / "explicit", "--cur-granularity", "hourly")
        assert [path.read_bytes() for path in cur2_parquet_files(default)] == [
            path.read_bytes() for path in cur2_parquet_files(explicit)
        ]
        assert "granularity" not in read_manifest(explicit)["output"]["cur"]

    def test_default_manifest_is_unchanged(self, tmp_path: Path) -> None:
        scenario = write_scenario(tmp_path / "scenario.yaml", SCENARIO)
        default = simulate(scenario, tmp_path / "default")
        output = read_manifest(default)["output"]["cur"]
        assert "granularity" not in output
        assert output["aggregation_enabled"] is False


def test_exact_sum_can_preserve_an_all_null_group() -> None:
    """The daily commitment rollup needs an all-null column to stay null."""
    import polars as pl

    from curgen.exact_sum import exact_sum

    frame = pl.DataFrame(
        {"group": [1, 1, 2, 2], "value": [None, None, 1.5, None]},
        schema={"group": pl.Int64, "value": pl.Float64},
    )
    rolled = frame.group_by("group").agg(
        nullable=exact_sum(pl.col("value"), preserve_nulls=True),
        historical=exact_sum(pl.col("value")),
    )
    rows = {row["group"]: row for row in rolled.to_dicts()}
    assert rows[1]["nullable"] is None
    assert rows[1]["historical"] == 0.0
    assert rows[2]["nullable"] == 1.5
    assert rows[2]["historical"] == 1.5
