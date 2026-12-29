"""``--fidelity aggregated``: daily rows before the last ``hourly_window_days`` days.

Usage that starts before ``midnight(sim_end) - hourly_window_days`` is rolled
up to one row per day for each distinct combination of resource, usage type,
operation, rate, pricing unit, descriptive attributes and tag set. A daily
row's start and end are clamped to the hours actually billed. Everything
from the cutoff on stays hourly.
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import polars as pl
import pytest

from curgen.billing_interval import BillingInterval, IntervalLedger
from curgen.cli import run_simulation
from curgen.commitments.models import (
    CommitmentLedger,
    SavingsPlanCommitment,
    SavingsPlanOfferingType,
)
from curgen.cur2_files import cur2_parquet_files, read_cur2_table
from curgen.director import FluxDirector
from curgen.models import EC2Resource, ResourceState
from curgen.observers.cur2 import (
    _DAILY_COMMITMENT_SUMMED_COLUMNS,
    CUR2Observer,
    _anchored_intervals,
    _daily_rows,
    _IntervalUsage,
    hourly_cutoff,
)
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
REGION = "us-east-1"
T0 = datetime(2024, 1, 1)

#: Line-item types the aggregated commitment path rolls up to one row per day
#: (see ``curgen.observers.cur2._DAILY_COMMITMENT_ROLLUP_TYPES``).
_ROLLUP_TYPES = frozenset(
    {
        "Usage",
        "DiscountedUsage",
        "SavingsPlanCoveredUsage",
        "SavingsPlanNegation",
        "SavingsPlanRecurringFee",
    }
)

#: One-off purchase rows must never be merged into a day: they are point events.
_ONE_TIME_FEE_TYPES = frozenset({"Fee", "SavingsPlanUpfrontFee"})

#: Every CUR 2.0 column the daily commitment rollup sums, in output names.
_SUMMED_OUTPUT_COLUMNS = tuple(
    {
        "quantity": "line_item_usage_amount",
        "hourly_cost": "line_item_unblended_cost",
        "public_on_demand_cost": "pricing_public_on_demand_cost",
    }.get(name, name)
    for name in _DAILY_COMMITMENT_SUMMED_COLUMNS
)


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


def _irregular_interval_frame(hours: int = 24 * 10, resources: int = 6) -> pl.DataFrame:
    """An interval frame whose per-hour quantities all differ.

    Deliberately irregular: every group's addends differ in value *and* in
    count (intervals span 1-24 hours), because that is what makes an f64 group
    sum depend on Polars' reduction order -- equal addends sum to the same
    float in any order, so a uniform frame would not exercise the bug.

    Args:
        hours: Timeline length to spread the intervals over.
        resources: Number of distinct resources (and so groups) to build.

    Returns:
        Anchored intervals, with a constant ``tag_set`` like the observer's own
        frame (``_daily_rows`` needs it in the group key).
    """
    start = T0.replace(tzinfo=UTC)
    records = []
    for resource in range(resources):
        hour = (resource * 5) % 12
        while hour < hours:
            length = 1 + (resource + hour) % 24
            quantity = 1.0 + (resource * 37 + hour) % 97 / 8.0 + hour * 0.0137
            records.append(
                _IntervalUsage(
                    resource_id=f"i-{resource}",
                    account_id=ACCOUNT_ID,
                    region=REGION,
                    start_time=start + timedelta(hours=hour),
                    end_time=start + timedelta(hours=hour + length),
                    product_code="AmazonEC2",
                    usage_type="BoxUsage:t3.micro",
                    operation="RunInstances",
                    quantity=quantity,
                    rate=0.0042,
                    pricing_unit="Hrs",
                    hourly_cost=quantity * 0.0042,
                    instance_type="t3.micro",
                    volume_type="",
                    memory_size="",
                    billing_mode="",
                    lb_type="",
                    interval_idx=resource,
                    line_item_type="Usage",
                    pricing_term="OnDemand",
                    public_on_demand_cost=quantity * 0.0042,
                    public_on_demand_rate=0.0042,
                )
            )
            hour += length + 1
    return _anchored_intervals(records).with_columns(tag_set=pl.lit(0, dtype=pl.Int64))


def _render(tmp_path: Path, scenario: ScenarioConfig, ledger: IntervalLedger) -> list[dict]:
    CUR2Observer(tmp_path, WorldState(seed=1), PricingLoader(), ledger, scenario).finalize()
    return read_cur2_table(tmp_path).to_pylist()


def _run_config(out: Path, scenario: ScenarioConfig, *, aggregated: bool, window_days: int) -> Path:
    """Run a programmatically built scenario with a CUR 2.0 observer attached.

    Applies the fidelity settings the caller asked for, then runs a real
    :class:`~curgen.director.FluxDirector` so the output is the one a CLI run
    would write (including commitment allocation, when the scenario has any).
    """
    scenario.output.cur.aggregation_enabled = aggregated
    scenario.output.cur.hourly_window_days = window_days
    director = FluxDirector(scenario=scenario, output_dir=out)
    director.add_observer(
        CUR2Observer(
            out,
            director.world,
            director.pricing_loader,
            director.interval_ledger,
            scenario,
            commitment_ledger=director.commitment_ledger,
        )
    )
    director.run()
    return out


def _run_scenario(relpath: str, out: Path, *, aggregated: bool, window_days: int) -> Path:
    return _run_config(
        out,
        load_scenario(str(SCENARIOS / relpath)),
        aggregated=aggregated,
        window_days=window_days,
    )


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
        ids = [r["identity_line_item_id"] for r in rows]
        assert len(rows) == 26
        assert all(re.fullmatch(r"[a-z2-7]{52}", line_id) for line_id in ids)
        assert len(set(ids)) == 1
        assert daily[0]["identity_line_item_id"] == hourly[0]["identity_line_item_id"]
        pairs = {(r["identity_line_item_id"], r["identity_time_interval"]) for r in rows}
        assert len(pairs) == len(rows)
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

    def test_same_frame_rolls_up_identically_every_time(self) -> None:
        """The rollup must not depend on the order Polars reduces a group in.

        f64 addition is not associative, so summing unequal hourly addends as
        floats varies in the last bit between runs. Rows are compared exactly so
        that such a difference cannot hide inside a tolerance.
        """
        frame = _irregular_interval_frame()
        end = T0.replace(tzinfo=UTC) + timedelta(days=11)

        results = [_daily_rows(frame, T0.replace(tzinfo=UTC), end) for _ in range(3)]

        assert results[0].height > 0
        for other in results[1:]:
            assert results[0].rows() == other.rows()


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


# ---------------------------------------------------------------------------
# Aggregated commitments: RI/SP rows roll up, fees pass through untouched
# ---------------------------------------------------------------------------

_SIM_START = datetime(2024, 1, 1, tzinfo=UTC)
_SIM_END = _SIM_START + timedelta(hours=72)
#: Midnight of the last simulated day: usage starting at or after it is hourly.
_CUTOFF = hourly_cutoff(_SIM_END, 1).replace(tzinfo=None)


def _aggregation_scenario() -> ScenarioConfig:
    """A 72-hour, one-account scenario exercising every commitment shape.

    Baseline: a regional Partial Upfront m5 RI (2 reservations), an EC2
    Instance m5 plan and a Compute plan. Mid-run: an All Upfront RI purchase
    (hour 24, expiring at hour 40) and a Partial Upfront Compute plan (hour 30).
    Together they produce ``DiscountedUsage``,
    ``SavingsPlanCoveredUsage``/``Negation``, ``SavingsPlanRecurringFee``,
    ``Fee``, ``SavingsPlanUpfrontFee`` and ``RIFee`` rows, with commitment
    changes that straddle days. (Every instance-hour is covered by the RI or one
    of the plans, so this mix has no plain ``Usage`` rows.)

    ``discount_rate`` is set on every commitment so the run never needs the
    published commitment pricing artifact.
    """
    return ScenarioConfig.model_validate(
        {
            "scenario_name": "aggregated-commitments",
            "company": "Test Corp",
            "seed": 42,
            "simulation": {
                "start_date": "2024-01-01T00:00:00",
                "duration_hours": 72,
                "accounts": [{"id": ACCOUNT_ID, "name": "Production", "regions": [REGION]}],
            },
            "commitments": [
                {
                    "type": "reserved_instance",
                    "name": "ri-baseline",
                    "region": REGION,
                    "instance_type": "m5.large",
                    "count": 2,
                    "payment_option": "Partial Upfront",
                    "term": "1yr",
                    "discount_rate": "0.40",
                },
                {
                    "type": "savings_plan",
                    "name": "isp-m5",
                    "offering_type": "EC2InstanceSavingsPlans",
                    "region": REGION,
                    "instance_type_family": "m5",
                    "hourly_commitment": "0.20",
                    "discount_rate": "0.38",
                },
                {
                    "type": "savings_plan",
                    "name": "csp",
                    "offering_type": "ComputeSavingsPlans",
                    "hourly_commitment": "1.00",
                    "discount_rate": "0.28",
                },
            ],
            "scripted_events": [
                {"hour": 0, "action": "launch_instances", "count": 3, "instance_type": "m5.large"},
                {"hour": 0, "action": "launch_instances", "count": 2, "instance_type": "t3.medium"},
                {
                    "hour": 24,
                    "action": "purchase_reserved_instance",
                    "instance_type": "m5.large",
                    "count": 1,
                    "payment_option": "All Upfront",
                    "term": "1yr",
                    "discount_rate": "0.42",
                    "name": "mid-run-ri",
                    "region": REGION,
                },
                {
                    "hour": 30,
                    "action": "purchase_savings_plan",
                    "hourly_commitment": "0.10",
                    "offering_type": "ComputeSavingsPlans",
                    "payment_option": "Partial Upfront",
                    "term": "1yr",
                    "discount_rate": "0.28",
                    "name": "mid-run-sp",
                },
                {"hour": 40, "action": "expire_commitment", "name": "mid-run-ri"},
            ],
        }
    )


def _rollup_key(row: dict[str, Any]) -> tuple[Any, ...]:
    """The per-day identity a rolled-up commitment row must be unique on."""
    return (
        row["line_item_line_item_type"],
        row["line_item_resource_id"],
        # A negation names no resource; its zone tells two apart.
        row["line_item_availability_zone"],
        row["line_item_usage_type"],
        row["line_item_usage_start_date"].date(),
        row["reservation_reservation_a_r_n"],
        row["savings_plan_savings_plan_a_r_n"],
    )


def _cash_cost(rows: list[dict[str, Any]]) -> float:
    return sum(row["line_item_unblended_cost"] for row in rows)


def _amortized_cost(rows: list[dict[str, Any]]) -> float:
    """Amortized spend: usage-effective cost plus unused commitment.

    This is the identity AWS itself publishes (the same one
    ``tests/test_commitments_cur2.py`` checks with DuckDB), evaluated in
    Python so it can be compared across fidelities.
    """
    total = 0.0
    for row in rows:
        line_item_type = row["line_item_line_item_type"]
        if line_item_type == "DiscountedUsage":
            total += row["reservation_effective_cost"] or 0.0
        elif line_item_type == "SavingsPlanCoveredUsage":
            total += row["savings_plan_savings_plan_effective_cost"] or 0.0
        elif line_item_type == "Usage":
            total += row["line_item_unblended_cost"] or 0.0
        elif line_item_type == "SavingsPlanRecurringFee":
            total += (row["savings_plan_total_commitment_to_date"] or 0.0) - (
                row["savings_plan_used_commitment"] or 0.0
            )
        elif line_item_type == "RIFee":
            total += (row["reservation_unused_recurring_fee"] or 0.0) + (
                row["reservation_unused_amortized_upfront_fee_for_billing_period"] or 0.0
            )
    return total


def _accrued_upfront(rows: list[dict[str, Any]]) -> float:
    """Upfront money accrued hour by hour during the run (not the one-off fees)."""
    return sum(
        (row["reservation_amortized_upfront_fee_for_billing_period"] or 0.0)
        for row in rows
        if row["line_item_line_item_type"] == "RIFee"
    ) + sum(
        (row["savings_plan_amortized_upfront_commitment_for_billing_period"] or 0.0)
        for row in rows
        if row["line_item_line_item_type"] == "SavingsPlanRecurringFee"
    )


def _public_on_demand_cost(rows: list[dict[str, Any]], *line_item_types: str) -> float:
    """Public on-demand cost, optionally restricted to some line-item types."""
    return sum(
        row["pricing_public_on_demand_cost"]
        for row in rows
        if not line_item_types or row["line_item_line_item_type"] in line_item_types
    )


def _total_quantity(rows: list[dict[str, Any]]) -> float:
    return sum(row["line_item_usage_amount"] for row in rows)


def _ri_coverage(rows: list[dict[str, Any]]) -> float:
    covered = _public_on_demand_cost(rows, "DiscountedUsage")
    base = _public_on_demand_cost(rows, "Usage") + covered
    return covered / base * 100


def _sp_coverage(rows: list[dict[str, Any]]) -> float:
    covered = _public_on_demand_cost(rows, "SavingsPlanCoveredUsage")
    base = _public_on_demand_cost(rows, "Usage", "DiscountedUsage") + covered
    return covered / base * 100


def _sp_utilization(rows: list[dict[str, Any]]) -> float:
    used = sum(
        (row["savings_plan_used_commitment"] or 0.0)
        for row in rows
        if row["line_item_line_item_type"] == "SavingsPlanRecurringFee"
    )
    committed = sum(
        (row["savings_plan_total_commitment_to_date"] or 0.0)
        for row in rows
        if row["line_item_line_item_type"] == "SavingsPlanRecurringFee"
    )
    return used / committed * 100


def _per_day_totals(
    rows: list[dict[str, Any]],
) -> dict[tuple[Any, ...], tuple[float, float, float]]:
    """Cash cost, public on-demand cost and quantity summed per day and group."""
    totals: dict[tuple[Any, ...], list[float]] = defaultdict(lambda: [0.0, 0.0, 0.0])
    for row in rows:
        key = (
            row["line_item_line_item_type"],
            row["line_item_resource_id"],
            row["reservation_reservation_a_r_n"],
            row["savings_plan_savings_plan_a_r_n"],
            row["line_item_usage_start_date"].date(),
        )
        totals[key][0] += row["line_item_unblended_cost"]
        totals[key][1] += row["pricing_public_on_demand_cost"]
        totals[key][2] += row["line_item_usage_amount"]
    return {key: (values[0], values[1], values[2]) for key, values in totals.items()}


@pytest.mark.slow
class TestAggregatedCommitments:
    """Commitment allocation is identical at both fidelities; only rendering differs."""

    @pytest.fixture(scope="class")
    @classmethod
    def runs(cls, tmp_path_factory: pytest.TempPathFactory) -> tuple[list[dict], list[dict]]:
        """Run the scenario once per fidelity, shared by every test in the class."""
        base = tmp_path_factory.mktemp("aggregated-commitments")
        full = _run_config(base / "full", _aggregation_scenario(), aggregated=False, window_days=1)
        aggregated = _run_config(
            base / "agg", _aggregation_scenario(), aggregated=True, window_days=1
        )
        return read_cur2_table(full).to_pylist(), read_cur2_table(aggregated).to_pylist()

    def test_rows_roll_up_per_day_and_fees_pass_through(
        self, runs: tuple[list[dict], list[dict]]
    ) -> None:
        full_rows, agg_rows = runs
        assert len(agg_rows) < len(full_rows)

        pre_cutoff = [
            row
            for row in agg_rows
            if row["line_item_line_item_type"] in _ROLLUP_TYPES
            and row["line_item_usage_start_date"] < _CUTOFF
        ]
        assert pre_cutoff, "expected committed usage before the hourly cutoff"
        counts = Counter(_rollup_key(row) for row in pre_cutoff)
        duplicates = {key: count for key, count in counts.items() if count != 1}
        assert not duplicates, f"a group key got more than one daily row: {duplicates}"

        # One-off and monthly fee rows pass through: same rows, same count.
        # Each RI contributes one RIFee; only the All Upfront mid-run purchase
        # contributes a Fee, and only the Partial Upfront plan an upfront SP fee.
        expected_fees = {"Fee": 1, "SavingsPlanUpfrontFee": 1, "RIFee": 2}
        for line_item_type, expected in expected_fees.items():
            full_count = sum(
                1 for row in full_rows if row["line_item_line_item_type"] == line_item_type
            )
            agg_count = sum(
                1 for row in agg_rows if row["line_item_line_item_type"] == line_item_type
            )
            assert agg_count == full_count == expected, line_item_type

        post_cutoff = [
            row
            for row in agg_rows
            if row["line_item_line_item_type"] in _ROLLUP_TYPES
            and row["line_item_usage_start_date"] >= _CUTOFF
        ]
        assert post_cutoff
        for row in post_cutoff:
            assert row["line_item_usage_end_date"] - row["line_item_usage_start_date"] == timedelta(
                hours=1
            ), row["identity_time_interval"]

        spans = [
            row["line_item_usage_end_date"] - row["line_item_usage_start_date"]
            for row in pre_cutoff
        ]
        assert any(span > timedelta(hours=1) for span in spans), "rollup did not happen"
        assert timedelta(days=1) in spans, "expected at least one whole-day row"

    def test_costs_quantities_and_utilization_match_full_fidelity(
        self, runs: tuple[list[dict], list[dict]]
    ) -> None:
        full_rows, agg_rows = runs

        assert _cash_cost(agg_rows) == pytest.approx(_cash_cost(full_rows), rel=1e-9, abs=1e-9)
        assert _amortized_cost(agg_rows) == pytest.approx(
            _amortized_cost(full_rows), rel=1e-9, abs=1e-9
        )
        assert _public_on_demand_cost(agg_rows) == pytest.approx(
            _public_on_demand_cost(full_rows), rel=1e-9, abs=1e-9
        )
        assert _public_on_demand_cost(full_rows) > 0
        assert _total_quantity(agg_rows) == pytest.approx(
            _total_quantity(full_rows), rel=1e-9, abs=1e-9
        )
        assert _ri_coverage(agg_rows) == pytest.approx(_ri_coverage(full_rows), rel=1e-9, abs=1e-9)
        assert _sp_coverage(agg_rows) == pytest.approx(_sp_coverage(full_rows), rel=1e-9, abs=1e-9)
        assert _sp_utilization(agg_rows) == pytest.approx(
            _sp_utilization(full_rows), rel=1e-9, abs=1e-9
        )
        # The parity above must not be vacuous: the run really does contain both
        # kinds of committed usage. (RI coverage reads 100% here because every
        # non-RI instance-hour is covered by one of the two Savings Plans, so
        # the RI-only denominator is itself fully covered.)
        assert 0.0 < _ri_coverage(full_rows) <= 100.0
        assert 0.0 < _sp_coverage(full_rows) <= 100.0
        assert any(row["line_item_line_item_type"] == "DiscountedUsage" for row in full_rows)
        assert any(
            row["line_item_line_item_type"] == "SavingsPlanCoveredUsage" for row in full_rows
        )

        # Cash and amortized are not equal for *this* mix: the mid-run All
        # Upfront RI and Partial Upfront plan put the whole term's upfront money
        # on one-off Fee rows, while the amortized definition accrues it hour by
        # hour over the simulated window. The bridge is exact, and it collapses
        # to amortized == cash when nothing was prepaid. Both sides move between
        # fidelities only through the rows the rollup touches, so asserting the
        # bridge at both fidelities is what proves the rollup preserved money.
        for rows in (full_rows, agg_rows):
            one_time_fees = sum(
                row["line_item_unblended_cost"]
                for row in rows
                if row["line_item_line_item_type"] in _ONE_TIME_FEE_TYPES
            )
            assert one_time_fees > 0
            assert _amortized_cost(rows) == pytest.approx(
                _cash_cost(rows) - one_time_fees + _accrued_upfront(rows),
                rel=1e-9,
                abs=1e-9,
            )

        expected = _per_day_totals(full_rows)
        actual = _per_day_totals(agg_rows)
        assert expected.keys() == actual.keys()
        for key, (cash, public_od, quantity) in expected.items():
            agg_cash, agg_public_od, agg_quantity = actual[key]
            assert agg_cash == pytest.approx(cash, rel=1e-9, abs=1e-9), key
            assert agg_public_od == pytest.approx(public_od, rel=1e-9, abs=1e-9), key
            assert agg_quantity == pytest.approx(quantity, rel=1e-9, abs=1e-9), key

    def test_daily_rows_preserve_hourly_nulls_and_totals(
        self, runs: tuple[list[dict], list[dict]]
    ) -> None:
        """A daily column is null exactly when its hourly group is all null."""
        full_rows, agg_rows = runs
        hourly_by_group: dict[tuple[Any, ...], list[dict[str, Any]]] = defaultdict(list)
        for row in full_rows:
            if row["line_item_line_item_type"] in _ROLLUP_TYPES:
                hourly_by_group[_rollup_key(row)].append(row)

        pre_cutoff = [
            row
            for row in agg_rows
            if row["line_item_line_item_type"] in _ROLLUP_TYPES
            and row["line_item_usage_start_date"] < _CUTOFF
        ]
        assert {
            "DiscountedUsage",
            "SavingsPlanCoveredUsage",
            "SavingsPlanNegation",
            "SavingsPlanRecurringFee",
        } <= {row["line_item_line_item_type"] for row in pre_cutoff}

        for daily in pre_cutoff:
            key = _rollup_key(daily)
            hourly = hourly_by_group[key]
            assert hourly, key
            for column in _SUMMED_OUTPUT_COLUMNS:
                values = [row[column] for row in hourly if row[column] is not None]
                if not values:
                    assert daily[column] is None, (key, column, daily[column])
                    continue
                total = sum(values)
                assert daily[column] == pytest.approx(total, rel=1e-9, abs=1e-9), (
                    key,
                    column,
                    daily[column],
                    total,
                )

    def test_savings_plan_and_ri_identities_hold_after_rollup(
        self, runs: tuple[list[dict], list[dict]]
    ) -> None:
        _, agg_rows = runs

        # Covered usage and its negation still cancel exactly after rolling up.
        assert (
            abs(
                sum(
                    row["line_item_unblended_cost"]
                    for row in agg_rows
                    if row["line_item_line_item_type"]
                    in ("SavingsPlanCoveredUsage", "SavingsPlanNegation")
                )
            )
            < 1e-9
        )

        # Every dollar the plans spent is exactly the effective cost of the
        # usage they covered. ``savings_plan_used_commitment`` lives on the
        # recurring-fee rows (it is null on covered rows), exactly as the AWS
        # identity and tests/test_commitments_cur2.py read it.
        covered = [
            row for row in agg_rows if row["line_item_line_item_type"] == "SavingsPlanCoveredUsage"
        ]
        recurring_fees = [
            row for row in agg_rows if row["line_item_line_item_type"] == "SavingsPlanRecurringFee"
        ]
        assert covered and recurring_fees
        assert (
            abs(
                sum(row["savings_plan_savings_plan_effective_cost"] for row in covered)
                - sum(row["savings_plan_used_commitment"] for row in recurring_fees)
            )
            < 1e-9
        )

        # ``tests/test_commitments_cur2.py::_RI_CONSERVATION``, in Python.
        ri_residual = abs(
            sum(
                row["reservation_effective_cost"]
                for row in agg_rows
                if row["line_item_line_item_type"] == "DiscountedUsage"
            )
            + sum(
                (row["reservation_unused_recurring_fee"] or 0.0)
                + (row["reservation_unused_amortized_upfront_fee_for_billing_period"] or 0.0)
                for row in agg_rows
                if row["line_item_line_item_type"] == "RIFee"
            )
            - sum(
                row["line_item_unblended_cost"]
                + (row["reservation_amortized_upfront_fee_for_billing_period"] or 0.0)
                for row in agg_rows
                if row["line_item_line_item_type"] == "RIFee"
            )
        )
        assert ri_residual < 1e-6


class TestSpotIneligibilityUnderRollup:
    """Spot rows stay ``Usage`` and roll up like any other day of usage."""

    def test_fargate_spot_is_never_covered_and_still_rolls_up(self, tmp_path: Path) -> None:
        scenario = ScenarioConfig.model_validate(
            {
                "scenario_name": "spot-rollup",
                "company": "Test Corp",
                "seed": 42,
                "simulation": {
                    "start_date": "2024-01-01T00:00:00",
                    "duration_hours": 48,
                    "accounts": [{"id": ACCOUNT_ID, "name": "Production", "regions": [REGION]}],
                },
            }
        )
        scenario.output.cur.aggregation_enabled = True
        scenario.output.cur.hourly_window_days = 1

        interval_ledger = IntervalLedger()
        interval_ledger._closed_intervals.append(  # noqa: SLF001 - inject a synthetic spot interval
            BillingInterval(
                resource_id="ecs-fargate-spot",
                resource_type="ecs_service",
                account_id=ACCOUNT_ID,
                region=REGION,
                start_time=T0.replace(tzinfo=UTC),
                end_time=T0.replace(tzinfo=UTC) + timedelta(hours=48),
                key=("running", "active", ACCOUNT_ID, REGION, "FARGATE_SPOT", 1, "256", "512"),
                is_billable=True,
            )
        )
        commitment_ledger = CommitmentLedger()
        commitment_ledger.add(
            SavingsPlanCommitment(
                commitment_id="sp-compute",
                arn="arn:aws:savingsplans::123456789012:savingsplan/compute",
                owner_account_id=ACCOUNT_ID,
                offering_type=SavingsPlanOfferingType.COMPUTE,
                hourly_commitment=Decimal("1"),
                discount_rate=Decimal("0.2"),
                start_time=T0.replace(tzinfo=UTC) - timedelta(days=30),
                end_time=T0.replace(tzinfo=UTC) + timedelta(days=300),
            )
        )
        CUR2Observer(
            tmp_path,
            WorldState(seed=1),
            PricingLoader(),
            interval_ledger,
            scenario,
            commitment_ledger=commitment_ledger,
        ).finalize()

        rows = read_cur2_table(tmp_path).to_pylist()
        ecs_rows = [row for row in rows if row["line_item_product_code"] == "AmazonECS"]
        assert ecs_rows
        # Fargate Spot bills the same usage type as on-demand Fargate; the spot
        # flag is the only discriminator, and it must survive the rollup.
        assert {row["line_item_line_item_type"] for row in ecs_rows} == {"Usage"}
        assert not any(row["line_item_line_item_type"] == "SavingsPlanCoveredUsage" for row in rows)

        # Day one (before the hourly cutoff) is one row per Fargate line item,
        # each spanning the whole day. Both Fargate components are priced per
        # hour (vCPU and GB), so the daily quantity is 24x the hourly one.
        day_one = [row for row in ecs_rows if row["line_item_usage_start_date"].date() == T0.date()]
        hourly = [
            row
            for row in ecs_rows
            if row["line_item_usage_start_date"].date() == (T0 + timedelta(days=1)).date()
        ]
        per_hour = {row["line_item_usage_type"]: row["line_item_usage_amount"] for row in hourly}
        usage_types = {row["line_item_usage_type"] for row in day_one}
        assert len(usage_types) == 2
        assert len(day_one) == len(usage_types)
        for row in day_one:
            assert row["line_item_usage_end_date"] - row["line_item_usage_start_date"] == timedelta(
                days=1
            )
            assert row["line_item_usage_amount"] == pytest.approx(
                24.0 * per_hour[row["line_item_usage_type"]]
            )

        used = sum(
            (row["savings_plan_used_commitment"] or 0.0)
            for row in rows
            if row["line_item_line_item_type"] == "SavingsPlanRecurringFee"
        )
        assert used == 0.0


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
