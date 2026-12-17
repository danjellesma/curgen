"""Guards the demand process: the pure curve and the director-side application.

A static estate bills the same quantity every hour for everything but EC2, so this
suite exists to keep the new curve honest in both of its halves:

- :mod:`curgen.demand` is pure and must stay that way. The same arguments have to
  give the same multiplier (a hard-coded value catches a switch to ``hash()`` or a
  stateful generator), weekends must sit below weekdays, business hours above off
  hours, per-resource noise must stay inside its declared band and must not move
  resources or days in lockstep, and a disabled policy must be exactly flat.
- :mod:`curgen.director.demand` mutates real resources before an hour renders. The
  integration tests run a real ``FluxDirector`` for a week and check that the curve
  actually moves the bill: weekday spend beats weekend spend, business hours beat
  off hours, CUR 2.0, FOCUS and ground truth still reconcile to the cent, a
  disabled block restores one flat interval per resource, storage grows once a UTC
  day instead of following the working week, and two runs are byte-identical.

The week starts on a Monday (2024-01-01) so Saturday and Sunday are unambiguous, and
the last test pins the hand-maintained attribute table to the models it writes, since
:data:`curgen.director.demand.DEMAND_ATTRIBUTES` and
:data:`curgen.demand.DEMAND_VARIABLE_SERVICES` are kept in two places by hand.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path
from statistics import fmean
from typing import Any

import pytest
from pydantic import ValidationError

from curgen.cur2_files import read_cur2_table
from curgen.demand import (
    DEMAND_FIXED_SERVICES,
    DEMAND_VARIABLE_SERVICES,
    DemandOverride,
    DemandPolicy,
    damped,
    demand_block_start,
    demand_factor,
    storage_daily_growth,
)
from curgen.director import FluxDirector
from curgen.director.demand import DEMAND_ATTRIBUTES
from curgen.focus_files import read_focus_table
from curgen.models import (
    APIGatewayResource,
    BedrockResource,
    CloudFrontDistributionResource,
    CloudWatchLogsResource,
    DynamoDBResource,
    ECSServiceResource,
    EKSNodeGroupResource,
    ELBResource,
    KMSKeyResource,
    LambdaResource,
    NATGatewayResource,
    Resource,
    S3BucketResource,
    SecretsManagerResource,
    SNSTopicResource,
    SQSQueueResource,
)
from curgen.observers.cur2 import CUR2Observer
from curgen.observers.focus import FocusObserver
from curgen.observers.ground_truth import GroundTruthObserver
from curgen.scenario import DemandConfig, ScenarioConfig, load_scenario
from curgen.world import WorldState
from tests.test_ground_truth_reconciliation import _reconciliation_errors

#: A Wednesday and the Saturday of the same week, for weekday/weekend comparisons.
WEDNESDAY = date(2024, 1, 3)
SATURDAY = date(2024, 1, 6)

#: The demand block start used by most pure tests: inside the default (13, 23) window.
BUSINESS_BLOCK = datetime(2024, 1, 3, 13, 0, tzinfo=UTC)
#: An off-hours block start on the same day.
OFF_HOURS_BLOCK = datetime(2024, 1, 3, 0, 0, tzinfo=UTC)

#: The scenario seed the director runs use, and the one the hard-coded factor uses.
SEED = 42


# ---------------------------------------------------------------------------
# Pure curve
# ---------------------------------------------------------------------------


class TestWeekdayAndHoursShape:
    """The curve's two structural multipliers: day of week and time of day."""

    @pytest.mark.parametrize("hour", [4, 14])
    def test_weekend_is_lower_than_the_same_weekday_hour(self, hour: int) -> None:
        """Saturday's factor is Friday's weekday factor times ``weekend_factor``."""
        policy = DemandPolicy(noise=0.0)  # isolate the structural multipliers
        weekday_block = datetime(WEDNESDAY.year, WEDNESDAY.month, WEDNESDAY.day, hour, tzinfo=UTC)
        weekend_block = datetime(SATURDAY.year, SATURDAY.month, SATURDAY.day, hour, tzinfo=UTC)

        weekday = demand_factor(
            policy, SEED, "arn:aws:lambda:us-east-1:1:function:a", weekday_block
        )
        weekend = demand_factor(
            policy, SEED, "arn:aws:lambda:us-east-1:1:function:a", weekend_block
        )

        expected_weekday_hours = 1.0 if 13 <= hour < 23 else policy.off_hours_factor
        assert weekday == pytest.approx(expected_weekday_hours)
        assert weekend == pytest.approx(expected_weekday_hours * policy.weekend_factor)
        assert weekend < weekday

    @pytest.mark.parametrize("day", [WEDNESDAY, SATURDAY])
    def test_business_hours_beat_off_hours(self, day: date) -> None:
        """14:00 UTC draws a higher multiplier than 04:00 UTC on the same day."""
        policy = DemandPolicy()
        business = demand_factor(
            policy, SEED, "queue-1", datetime(day.year, day.month, day.day, 14, tzinfo=UTC)
        )
        off_hours = demand_factor(
            policy, SEED, "queue-1", datetime(day.year, day.month, day.day, 4, tzinfo=UTC)
        )
        # Noise is per resource and per day, so it is the same draw in both blocks
        # and cannot invert the comparison.
        assert business > off_hours
        assert business / off_hours == pytest.approx(1.0 / policy.off_hours_factor)


class TestDeterminism:
    """Same inputs, same float -- in this process or any other."""

    def test_repeated_calls_agree(self) -> None:
        policy = DemandPolicy()
        resource_id = "arn:aws:lambda:us-east-1:123456789012:function:orders"
        block = datetime(2024, 1, 3, 13, 0, tzinfo=UTC)
        first = demand_factor(policy, SEED, resource_id, block, resource_type="lambda")
        for _ in range(5):
            assert demand_factor(policy, SEED, resource_id, block, resource_type="lambda") == first

    @pytest.mark.parametrize(
        ("block", "expected"),
        [
            (datetime(2024, 1, 3, 13, 0), 0.9422901345144006),
            (datetime(2024, 1, 3, 23, 0), 0.5653740807086404),
            (datetime(2024, 1, 6, 13, 0), 0.597032787165668),
        ],
    )
    def test_known_values(self, block: datetime, expected: float) -> None:
        """Pin blake2b draws so a switch to ``hash()`` or ``random`` fails loudly.

        ``hash()`` is salted per process -- exactly the class of bug
        ``tests/test_hash_seed_independence.py`` guards for the rest of the run --
        and a stateful generator would not be reproducible across processes.
        """
        resource_id = "arn:aws:lambda:us-east-1:123456789012:function:orders"
        assert demand_factor(
            DemandPolicy(), SEED, resource_id, block, resource_type="lambda"
        ) == pytest.approx(expected, abs=1e-15)


class TestNoise:
    """Per-resource, per-day jitter: bounded, and not in lockstep."""

    def test_noise_stays_inside_its_declared_band(self) -> None:
        noisy = DemandPolicy(noise=0.12)
        clean = DemandPolicy(noise=0.0)
        for index in range(40):
            resource_id = f"resource-{index:03d}"
            with_noise = demand_factor(noisy, SEED, resource_id, BUSINESS_BLOCK)
            without = demand_factor(clean, SEED, resource_id, BUSINESS_BLOCK)
            assert without * (1.0 - 0.12) <= with_noise <= without * (1.0 + 0.12)

    def test_noise_differs_between_resources_on_one_day(self) -> None:
        policy = DemandPolicy(noise=0.12)
        clean = DemandPolicy(noise=0.0)
        ratios = {
            demand_factor(policy, SEED, f"resource-{index}", BUSINESS_BLOCK)
            / demand_factor(clean, SEED, f"resource-{index}", BUSINESS_BLOCK)
            for index in range(40)
        }
        # 40 draws from a uniform band that are all identical would mean the draw
        # is not keyed by resource id.
        assert len(ratios) > 30

    def test_noise_differs_between_days_for_one_resource(self) -> None:
        policy = DemandPolicy(noise=0.12)
        clean = DemandPolicy(noise=0.0)
        ratios = set()
        for day in range(3, 10):
            block = datetime(2024, 1, day, 13, 0, tzinfo=UTC)
            ratios.add(
                demand_factor(policy, SEED, "queue-1", block)
                / demand_factor(clean, SEED, "queue-1", block)
            )
        assert len(ratios) == 7


class TestDisabledPolicy:
    """``enabled: false`` must be exactly 1.0, not merely close to it."""

    @pytest.mark.parametrize("noise", [0.0, 0.12, 1.0])
    @pytest.mark.parametrize(
        "block",
        [
            datetime(2024, 1, 3, 0, 0, tzinfo=UTC),
            datetime(2024, 1, 3, 13, 0, tzinfo=UTC),
            datetime(2024, 1, 3, 23, 0, tzinfo=UTC),
            datetime(2024, 1, 6, 13, 0, tzinfo=UTC),
        ],
    )
    def test_disabled_returns_exactly_one(self, noise: float, block: datetime) -> None:
        policy = DemandPolicy(enabled=False, noise=noise)
        assert demand_factor(policy, SEED, "queue-1", block) == 1.0
        assert demand_factor(policy, SEED, "queue-1", block, resource_type="sqs") == 1.0


class TestDamped:
    """Autoscaled capacity follows the shape of load without its full swing."""

    def test_halves_the_swing(self) -> None:
        assert damped(0.5) == pytest.approx(0.75)

    def test_unchanged_at_one(self) -> None:
        assert damped(1.0) == pytest.approx(1.0)


class TestStorageGrowth:
    """Storage compounds once a day, and a 30-day month is exactly the monthly rate."""

    def test_thirty_days_compound_to_the_monthly_percentage(self) -> None:
        for percent in (1.0, 3.0, 25.0):
            daily = storage_daily_growth(DemandPolicy(storage_growth_pct_per_month=percent))
            assert daily**30 == pytest.approx(1.0 + percent / 100.0)

    def test_zero_percent_is_flat(self) -> None:
        assert storage_daily_growth(DemandPolicy(storage_growth_pct_per_month=0.0)) == 1.0


class TestBlockStart:
    """Which demand block a timestamp falls in: midnight, business start or end."""

    @pytest.mark.parametrize(
        ("timestamp", "expected_hour"),
        [
            (datetime(2024, 1, 3, 3, 30), 0),
            (datetime(2024, 1, 3, 12, 59), 0),
            (datetime(2024, 1, 3, 13, 0), 13),
            (datetime(2024, 1, 3, 22, 59), 13),
            (datetime(2024, 1, 3, 23, 0), 23),
            (datetime(2024, 1, 3, 23, 59), 23),
        ],
    )
    def test_blocks_cut_at_the_window_boundaries(
        self, timestamp: datetime, expected_hour: int
    ) -> None:
        start = demand_block_start(timestamp, DemandPolicy())
        assert start == datetime(2024, 1, 3, expected_hour, 0, tzinfo=UTC)

    def test_naive_and_aware_timestamps_agree(self) -> None:
        policy = DemandPolicy()
        naive = datetime(2024, 1, 3, 14, 30)
        assert demand_block_start(naive, policy) == demand_block_start(
            naive.replace(tzinfo=UTC), policy
        )

    def test_aware_timestamp_in_another_zone_lands_in_the_utc_block(self) -> None:
        # 15:30+02:00 is 13:30 UTC, the first half-hour of the business block.
        in_berlin = datetime(2024, 1, 3, 15, 30, tzinfo=timezone(timedelta(hours=2)))
        assert demand_block_start(in_berlin, DemandPolicy()) == datetime(
            2024, 1, 3, 13, 0, tzinfo=UTC
        )


class TestForResourceType:
    """Overrides merge field by field, and only where the override is set."""

    def test_override_merges_set_fields_and_keeps_the_rest(self) -> None:
        base = DemandPolicy(
            weekend_factor=0.5,
            business_hours_utc=(9, 17),
            off_hours_factor=0.4,
            noise=0.2,
            storage_growth_pct_per_month=4.0,
            overrides={"sqs": DemandOverride(weekend_factor=0.9, noise=0.05)},
        )
        merged = base.for_resource_type("sqs")
        assert merged.weekend_factor == 0.9
        assert merged.noise == 0.05
        assert merged.business_hours_utc == (9, 17)
        assert merged.off_hours_factor == 0.4
        assert merged.storage_growth_pct_per_month == 4.0
        assert merged.enabled is base.enabled
        # The merge has already happened; leaving the map would re-apply it.
        assert merged.overrides == {}

    def test_unknown_type_returns_the_base_policy_unchanged(self) -> None:
        base = DemandPolicy(overrides={"sqs": DemandOverride(noise=0.05)})
        assert base.for_resource_type("ec2") is base


# ---------------------------------------------------------------------------
# Scenario validation
# ---------------------------------------------------------------------------

_MINIMAL_SCENARIO: dict[str, Any] = {
    "seed": 42,
    "company": "test-company",
    "simulation": {
        "start_date": "2024-01-01T00:00:00Z",
        "duration_hours": 24,
        "accounts": [{"id": "123456789012", "name": "test-account", "regions": ["us-east-1"]}],
    },
    "scripted_events": [],
}


def _scenario_with_demand(demand: dict[str, Any]) -> ScenarioConfig:
    return ScenarioConfig.model_validate({**_MINIMAL_SCENARIO, "demand": demand})


class TestDemandConfigValidation:
    """Reject configuration that would make the curve nonsensical."""

    @pytest.mark.parametrize("window", [(23, 13), (13, 13), (13, 25), (-1, 5)])
    def test_business_hours_must_be_a_non_empty_in_range_window(
        self, window: tuple[int, int]
    ) -> None:
        with pytest.raises(ValidationError):
            DemandConfig(business_hours_utc=window)

    @pytest.mark.parametrize("field", ["noise", "weekend_factor", "off_hours_factor"])
    def test_factors_above_one_are_rejected(self, field: str) -> None:
        with pytest.raises(ValidationError):
            DemandConfig(**{field: 1.5})

    def test_override_key_must_be_a_resource_type_the_process_varies(self) -> None:
        with pytest.raises(ValidationError, match="not a resource type"):
            _scenario_with_demand({"overrides": {"ec2": {"noise": 0.1}}})

    def test_a_varied_resource_type_is_accepted_as_an_override_key(self) -> None:
        scenario = _scenario_with_demand({"overrides": {"sqs": {"noise": 0.1}}})
        assert scenario.demand.overrides["sqs"].noise == 0.1

    def test_demand_is_on_by_default(self) -> None:
        assert DemandConfig().enabled is True
        assert ScenarioConfig.model_validate(_MINIMAL_SCENARIO).demand.enabled is True


# ---------------------------------------------------------------------------
# Integration: a real week of billing
# ---------------------------------------------------------------------------

WEEK_START = "2024-01-01T00:00:00"
WEEK_HOURS = 168

#: 100 GiB of stored logs, the declared storage level the storage test follows.
STORED_BYTES = 100 * 1024**3

_HEADER = f"""\
scenario_name: demand-curve-week
company: Test Corp
seed: {SEED}
simulation:
  start_date: "{WEEK_START}"
  duration_hours: {WEEK_HOURS}
  accounts:
    - id: "123456789012"
      name: Production
      regions: [us-east-1]
"""

_WEEK_SCENARIO_YAML = (
    _HEADER
    + """\
scripted_events:
  - hour: 0
    action: create_functions
    count: 1
    runtime: python3.12
    memory_mb: 256
    timeout_seconds: 30
    avg_duration_ms: 100
    invocations_per_hour: 2000
  - hour: 0
    action: create_nat_gateways
    count: 1
  # The gateway is created with no processed data; this event declares the
  # flat level the disabled-demand test then has to see every billed hour.
  - hour: 1
    action: update_nat_gateways
    count: 1
    selector: resource_type=natgateway
    data_transfer_gb: 100.0
"""
)

_FLAT_SCENARIO_YAML = (
    _WEEK_SCENARIO_YAML
    + """\
demand:
  enabled: false
"""
)

_STORAGE_SCENARIO_YAML = (
    _HEADER
    + f"""\
demand:
  overrides:
    # Isolate the daily storage trend from the per-day storage jitter, so the
    # day-over-day change is the growth curve alone (and so positive).
    cloudwatchlogs:
      noise: 0
scripted_events:
  - hour: 0
    action: create_log_groups
    count: 1
    retention_days: 30
    stored_bytes: {STORED_BYTES}
    ingested_bytes_per_month: 0
"""
)


@dataclass(frozen=True)
class _Run:
    """One completed director run with each observer's output loaded."""

    output: Path
    director: FluxDirector
    cur_rows: list[dict[str, Any]]
    focus_rows: list[dict[str, Any]]
    ground_truth: list[dict[str, Any]]


def _scenario_yaml(base: Path, yaml_text: str) -> Path:
    path = base / "scenario.yaml"
    path.write_text(yaml_text, encoding="utf-8")
    return path


def _run_scenario(base: Path, yaml_text: str) -> _Run:
    """Run one scenario with all three observers and load their output."""
    base.mkdir(parents=True, exist_ok=True)
    scenario_path = _scenario_yaml(base, yaml_text)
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
        FocusObserver(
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
        focus_rows=read_focus_table(output).to_pylist(),
        ground_truth=records,
    )


@pytest.fixture(scope="module")
def week_run(tmp_path_factory: pytest.TempPathFactory) -> _Run:
    """One week with the demand curve on, shared by the assertions about it."""
    return _run_scenario(tmp_path_factory.mktemp("week"), _WEEK_SCENARIO_YAML)


@pytest.fixture(scope="module")
def flat_run(tmp_path_factory: pytest.TempPathFactory) -> _Run:
    """The same week with ``demand: {enabled: false}``."""
    return _run_scenario(tmp_path_factory.mktemp("flat"), _FLAT_SCENARIO_YAML)


def _daily_costs(
    rows: list[dict[str, Any]], predicate: Callable[[dict[str, Any]], bool]
) -> dict[date, float]:
    """Sum a subset of CUR rows' unblended cost by UTC day."""
    totals: dict[date, float] = defaultdict(float)
    for row in rows:
        if predicate(row):
            totals[row["line_item_usage_start_date"].date()] += float(
                row["line_item_unblended_cost"] or 0.0
            )
    return dict(totals)


def _resource_id(world: WorldState, resource_type: str) -> str:
    return next(
        resource.id
        for resource in world.resources.values()
        if resource.resource_type == resource_type
    )


def _billable_interval_counts(director: FluxDirector) -> dict[str, int]:
    counts: dict[str, int] = defaultdict(int)
    for interval in director.interval_ledger.closed_intervals:
        if interval.is_billable:
            counts[interval.resource_id] += 1
    return dict(counts)


class TestWeekShape:
    """The curve actually moves the bill, in the shape it promises."""

    def test_weekday_daily_spend_exceeds_weekend_spend(self, week_run: _Run) -> None:
        """Both a varied quantity (Lambda) and a data-processed charge (NAT) fall on weekends."""
        by_service = {
            "lambda": _daily_costs(
                week_run.cur_rows, lambda r: r["line_item_product_code"] == "AWSLambda"
            ),
            "natgateway": _daily_costs(
                week_run.cur_rows,
                lambda r: r["line_item_usage_type"] in {"NatGateway-Hours", "NatGateway-Bytes"},
            ),
        }
        for service, daily in by_service.items():
            assert len(daily) == 7, f"{service}: expected all seven days, got {sorted(daily)}"
            weekday = [cost for day, cost in daily.items() if day.weekday() < 5]
            weekend = [cost for day, cost in daily.items() if day.weekday() >= 5]
            assert fmean(weekday) > fmean(weekend), (
                f"{service}: weekday mean {fmean(weekday):.6f} is not above "
                f"weekend mean {fmean(weekend):.6f}"
            )

    def test_weekday_business_hours_exceed_off_hours(self, week_run: _Run) -> None:
        """Inside a weekday, hours 13-22 UTC cost more than the hours around them."""
        start_hour, end_hour = DemandPolicy().business_hours_utc
        business: list[float] = []
        off_hours: list[float] = []
        for row in week_run.cur_rows:
            started = row["line_item_usage_start_date"]
            # Monday is left out: the scenario declares the NAT gateway's data at
            # hour 1, which is inside an off-hours block, so that one hour bills
            # the declared level rather than a demand-scaled one.
            if (
                row["line_item_usage_type"] != "NatGateway-Bytes"
                or started.weekday() >= 5
                or started.weekday() == 0
            ):
                continue
            cost = float(row["line_item_unblended_cost"] or 0.0)
            if start_hour <= started.hour < end_hour:
                business.append(cost)
            else:
                off_hours.append(cost)

        assert business and off_hours
        assert fmean(business) > fmean(off_hours)
        # The factor ratio, not just the ordering: the business block carries no
        # off-hours multiplier, so the two means differ by 1 / off_hours_factor.
        assert fmean(business) / fmean(off_hours) == pytest.approx(
            1.0 / DemandPolicy().off_hours_factor, rel=1e-4
        )


class TestCrossObserverAgreement:
    """The curve is applied once, before rendering, so all three outputs agree."""

    def test_focus_and_cur_totals_match(self, week_run: _Run) -> None:
        """FOCUS's net totals equal CUR 2.0's cash and net-cash totals."""
        cur_gross = sum(float(row["line_item_unblended_cost"] or 0.0) for row in week_run.cur_rows)
        cur_net = sum(
            float(row["line_item_net_unblended_cost"] or 0.0) for row in week_run.cur_rows
        )
        focus_billed = sum(float(row["BilledCost"]) for row in week_run.focus_rows)
        focus_effective = sum(float(row["EffectiveCost"]) for row in week_run.focus_rows)

        assert focus_billed == pytest.approx(cur_gross, abs=1e-6)
        assert focus_effective == pytest.approx(cur_net, abs=1e-6)

    def test_ground_truth_deltas_integrate_to_the_checkpoints(self, week_run: _Run) -> None:
        """Per-event ``cost_delta`` records sum to every hourly checkpoint.

        This is ``tests/test_ground_truth_reconciliation.py``'s invariant. Demand
        mutates a metered attribute, so a curve that changed cost without going
        through ``_record_billing_change`` would surface here first.
        """
        errors = _reconciliation_errors(week_run.ground_truth)
        assert errors == [], "\n".join(errors[:10])

    def test_ground_truth_and_cur_agree_in_total(self, week_run: _Run) -> None:
        """The checkpoint rate for hour H is what CUR bills for [H, H+1)."""
        cur_total = sum(float(row["line_item_unblended_cost"] or 0.0) for row in week_run.cur_rows)
        checkpoint_total = sum(
            float(record["total_expected_cost"])
            for record in week_run.ground_truth
            if record.get("event_type") == "hourly_checkpoint"
        )
        assert checkpoint_total == pytest.approx(cur_total, abs=1e-6)


class TestDisabledDemandIsFlat:
    """``demand: {enabled: false}`` restores the scenario's declared quantities."""

    def test_every_billed_hour_carries_the_declared_quantity(self, flat_run: _Run) -> None:
        request = [
            float(row["line_item_usage_amount"])
            for row in flat_run.cur_rows
            if row["line_item_usage_type"] == "Request"
        ]
        nat_bytes = [
            float(row["line_item_usage_amount"])
            for row in flat_run.cur_rows
            if row["line_item_usage_type"] == "NatGateway-Bytes"
        ]
        billed_hours = {row["line_item_usage_start_date"] for row in flat_run.cur_rows}
        assert len(billed_hours) == WEEK_HOURS - 1  # hour 0 launches, bills from hour 1
        assert len(request) == WEEK_HOURS - 1
        assert set(request) == {2000.0}
        assert len(nat_bytes) == WEEK_HOURS - 1
        assert set(nat_bytes) == {100.0}

    def test_demand_adds_no_interval_splits(self, flat_run: _Run) -> None:
        """Each resource bills in the intervals its scripted events created."""
        counts = _billable_interval_counts(flat_run.director)
        lambda_id = _resource_id(flat_run.director.world, "lambda")
        nat_id = _resource_id(flat_run.director.world, "natgateway")
        # Lambda never moves: exactly one interval. The NAT gateway has two
        # because the scenario itself updates its processed data at hour 1 (it
        # is created with none); the demand process adds no split to either.
        assert counts[lambda_id] == 1
        assert counts[nat_id] == 2


class TestRunDeterminism:
    """Two runs of the same scenario are byte-identical."""

    def test_repeated_runs_are_byte_identical(self, tmp_path: Path) -> None:
        first = _run_scenario(tmp_path / "first", _WEEK_SCENARIO_YAML)
        second = _run_scenario(tmp_path / "second", _WEEK_SCENARIO_YAML)

        first_files = {
            path.relative_to(first.output / "ground_truth"): path.read_bytes()
            for path in sorted((first.output / "ground_truth").glob("*.jsonl"))
        }
        second_files = {
            path.relative_to(second.output / "ground_truth"): path.read_bytes()
            for path in sorted((second.output / "ground_truth").glob("*.jsonl"))
        }
        assert first_files.keys() == second_files.keys()
        assert first_files == second_files


@pytest.fixture(scope="module")
def storage_run(tmp_path_factory: pytest.TempPathFactory) -> _Run:
    """One week of a log group whose stored bytes the demand process grows."""
    return _run_scenario(tmp_path_factory.mktemp("storage"), _STORAGE_SCENARIO_YAML)


class TestStorageAccumulates:
    """Bytes grow once a UTC day, on their own trend, not on the working week."""

    @staticmethod
    def _storage_by_day(rows: list[dict[str, Any]]) -> dict[date, set[float]]:
        by_day: dict[date, set[float]] = defaultdict(set)
        for row in rows:
            if row["line_item_usage_type"] == "TimedStorage-ByteHrs":
                by_day[row["line_item_usage_start_date"].date()].add(
                    round(float(row["line_item_usage_amount"]), 9)
                )
        return dict(by_day)

    def test_storage_moves_at_most_once_per_utc_day(self, storage_run: _Run) -> None:
        by_day = self._storage_by_day(storage_run.cur_rows)
        assert len(by_day) == 7
        for day, quantities in by_day.items():
            assert len(quantities) == 1, f"{day}: storage changed inside the day: {quantities}"

    def test_growth_is_positive_small_and_not_the_weekend_factor(self, storage_run: _Run) -> None:
        by_day = self._storage_by_day(storage_run.cur_rows)
        days = sorted(by_day)
        daily = storage_daily_growth(DemandPolicy())
        for previous, current in zip(days, days[1:], strict=False):
            ratio = max(by_day[current]) / max(by_day[previous])
            assert ratio > 1.0, f"{previous} -> {current}: storage shrank"
            assert ratio == pytest.approx(daily, abs=1e-6)
            assert ratio < 1.01
            # A weekend day that followed the working-week cycle would be at
            # the weekend factor (~0.55), not the storage trend.
            assert ratio != pytest.approx(DemandPolicy().weekend_factor, abs=1e-3)


# ---------------------------------------------------------------------------
# Scripted writes re-base demand even when they equal the last demand value
# ---------------------------------------------------------------------------


class TestScriptedRebaseCoincidesWithDemand:
    """A scripted update writing exactly the current demand value still re-bases."""

    def test_scripted_write_equal_to_demanded_value_rebases(self, tmp_path: Path) -> None:
        """Issue #71: writing the value demand just wrote is a new baseline, not a no-op."""
        policy = DemandPolicy(overrides={"sqs": DemandOverride(noise=0)})
        block = demand_block_start(
            datetime(2024, 1, 1, 1, 0, tzinfo=UTC), policy, resource_type="sqs"
        )
        factor = demand_factor(policy, SEED, "queue", block, resource_type="sqs")
        written = int(round(1_000_000 * factor))
        assert factor == pytest.approx(DemandPolicy().off_hours_factor)

        yaml_text = (
            _HEADER.replace(f"duration_hours: {WEEK_HOURS}", "duration_hours: 24")
            + f"""\
demand:
  overrides:
    sqs:
      noise: 0
scripted_events:
  - hour: 0
    action: create_sqs_queues
    count: 1
  # Hour 1 already carries the off-hours factor, so demand has just written
  # `written`; the scripted update repeats that exact value as the new baseline.
  - hour: 1
    action: update_sqs_queues
    count: 1
    selector: resource_type=sqs
    monthly_requests: {written}
"""
        )
        run = _run_scenario(tmp_path, yaml_text)
        queue_id = _resource_id(run.director.world, "sqs")

        state = run.director._demand_state[queue_id]["monthly_requests"]
        assert state.baseline == written
        assert state.origin == written
        # The final hour (23:00) is another off-hours block, so the last value is scaled from
        # the new baseline rather than being the baseline itself.
        assert state.last_set == round(written * factor)
        assert state.rebase is False

        # SQS renders monthly requests as an hourly average (requests / 730 hours).
        rows = {
            row["line_item_usage_start_date"].hour: row
            for row in run.cur_rows
            if row["line_item_resource_id"] == queue_id
            and row["line_item_usage_type"] == "Requests-RBP"
            and row["line_item_usage_start_date"].date() == date(2024, 1, 1)
        }
        assert float(rows[2]["line_item_usage_amount"]) == pytest.approx(
            round(written * factor) / 730, abs=1e-6
        )
        assert float(rows[13]["line_item_usage_amount"]) == pytest.approx(written / 730, abs=1e-6)

        demand_records = [
            record
            for record in run.ground_truth
            if record.get("event_type") == "state_change"
            and record.get("cause") == "demand"
            and record.get("resource_id") == queue_id
        ]
        by_hour = {
            datetime.fromisoformat(record["timestamp"]).hour: record
            for record in demand_records
            if datetime.fromisoformat(record["timestamp"]).date() == date(2024, 1, 1)
        }
        hour_2 = by_hour[2]["demand"]
        assert hour_2["attributes"]["monthly_requests"]["baseline"] == written
        assert hour_2["attributes"]["monthly_requests"]["value"] == pytest.approx(
            round(written * factor), abs=1e-6
        )
        hour_13 = by_hour[13]["demand"]
        assert hour_13["attributes"]["monthly_requests"]["baseline"] == written
        assert hour_13["attributes"]["monthly_requests"]["value"] == pytest.approx(
            written, abs=1e-6
        )

        checkpoints = {
            record["hour"]: record
            for record in run.ground_truth
            if record.get("event_type") == "hourly_checkpoint"
        }
        for hour in (2, 13):
            expected_variation = (
                by_hour[hour]["demand"]["hourly_cost"]
                - by_hour[hour]["demand"]["baseline_hourly_cost"]
            )
            assert checkpoints[hour]["demand_variation_cost"] == pytest.approx(
                expected_variation, abs=1e-9
            )

    def test_partial_dynamodb_update_leaves_the_other_attribute_baseline(
        self, tmp_path: Path
    ) -> None:
        """Updating only RCU must not re-base WCU at its currently demand-scaled value."""
        policy = DemandPolicy(overrides={"dynamodb": DemandOverride(noise=0)})
        block = demand_block_start(
            datetime(2024, 1, 1, 1, 0, tzinfo=UTC), policy, resource_type="dynamodb"
        )
        factor = damped(demand_factor(policy, SEED, "table", block, resource_type="dynamodb"))
        written_rcu = int(round(10 * factor))
        assert factor == pytest.approx(0.8)
        assert written_rcu == 8

        yaml_text = (
            _HEADER.replace(f"duration_hours: {WEEK_HOURS}", "duration_hours: 4")
            + f"""\
demand:
  overrides:
    dynamodb:
      noise: 0
scripted_events:
  - hour: 0
    action: create_tables
    count: 1
    billing_mode: PROVISIONED
    rcu: 10
    wcu: 10
    storage_gb: 5.0
  # Hour 2 demand has already scaled both capacities to 8; this repeats the
  # demanded RCU exactly while leaving WCU alone.
  - hour: 2
    action: update_table_capacity
    count: 1
    selector: resource_type=dynamodb
    rcu: {written_rcu}
"""
        )
        run = _run_scenario(tmp_path, yaml_text)
        table_id = _resource_id(run.director.world, "dynamodb")
        states = run.director._demand_state[table_id]

        scaled = round(written_rcu * factor)
        assert states["read_capacity_units"].baseline == written_rcu
        assert states["read_capacity_units"].origin == written_rcu
        assert states["read_capacity_units"].last_set == scaled
        assert states["write_capacity_units"].baseline == 10
        assert states["write_capacity_units"].origin == 10
        assert states["write_capacity_units"].last_set == written_rcu

        hour_3 = next(
            record
            for record in run.ground_truth
            if record.get("event_type") == "state_change"
            and record.get("cause") == "demand"
            and record.get("resource_id") == table_id
            and datetime.fromisoformat(record["timestamp"]).hour == 3
        )["demand"]
        assert hour_3["attributes"]["read_capacity_units"] == {
            "baseline": written_rcu,
            "value": scaled,
        }
        assert hour_3["attributes"]["write_capacity_units"] == {
            "baseline": 10,
            "value": written_rcu,
        }


class TestStorageScriptedRebase:
    """A same-day scripted write keeps its value and is adopted the next UTC day."""

    @staticmethod
    def _yaml(duration_hours: int) -> str:
        return (
            _HEADER.replace(f"duration_hours: {WEEK_HOURS}", f"duration_hours: {duration_hours}")
            + """\
demand:
  overrides:
    s3:
      noise: 0
scripted_events:
  - hour: 0
    action: create_s3_buckets
    count: 1
  - hour: 1
    action: update_s3_bucket_storage
    count: 1
    selector: resource_type=s3
    storage_gb: 100
  # Day 1 demand has just written 100 GiB again; repeat that exact value inside
  # the same UTC day so the flag has to survive the same-day early return.
  - hour: 25
    action: update_s3_bucket_storage
    count: 1
    selector: resource_type=s3
    storage_gb: 100
"""
        )

    def test_flag_survives_the_same_day_early_return(self, tmp_path: Path) -> None:
        run = _run_scenario(tmp_path, self._yaml(27))
        bucket_id = _resource_id(run.director.world, "s3")
        bucket = run.director.world.get_resource(bucket_id)
        state = run.director._demand_state[bucket_id]["storage_bytes"]
        assert bucket is not None
        assert bucket.storage_bytes == 100 * 1024**3
        # Hour 26 ran after the hour-25 write and returned early, leaving the flag set.
        assert state.rebase is True
        assert state.baseline == 100 * 1024**3
        assert state.last_block is not None
        assert state.last_block.date() == date(2024, 1, 2)

    def test_flag_is_consumed_on_the_next_utc_day(self, tmp_path: Path) -> None:
        run = _run_scenario(tmp_path, self._yaml(49))
        bucket_id = _resource_id(run.director.world, "s3")
        bucket = run.director.world.get_resource(bucket_id)
        state = run.director._demand_state[bucket_id]["storage_bytes"]
        written = 100 * 1024**3
        assert bucket is not None
        assert bucket.storage_bytes == written
        assert state.rebase is False
        assert state.baseline == written
        assert state.origin == written
        assert state.last_set == written

        day_2 = [
            float(row["line_item_usage_amount"])
            for row in run.cur_rows
            if row["line_item_resource_id"] == bucket_id
            and row["line_item_usage_start_date"].date() == date(2024, 1, 3)
            and row["line_item_usage_type"] == "TimedStorage-ByteHrs"
        ]
        assert day_2
        # S3 bills GiB-months prorated to the hour, so 100 GiB is 100 / 730 per hour.
        assert all(value == pytest.approx(100 / 730, abs=1e-9) for value in day_2)


# ---------------------------------------------------------------------------
# Update handlers signal demand explicitly for the attributes they supply
# ---------------------------------------------------------------------------

_ACCOUNT = "123456789012"
_REGION = "us-east-1"


def _create_rebase_resource(director: FluxDirector, kind: str) -> str:
    """Create one ACTIVE/AVAILABLE resource for an update-handler rebase test."""
    if kind == "bedrock":
        resource_id = director.create_bedrock_endpoint(
            endpoint_name="endpoint", account_id=_ACCOUNT, region=_REGION
        )
    elif kind == "apigateway":
        resource_id = director.create_api_gateway(
            api_type="REST", account_id=_ACCOUNT, region=_REGION
        )
    elif kind == "elb":
        resource_id = director.create_load_balancer(
            lb_type="application", scheme="internet-facing", account_id=_ACCOUNT, region=_REGION
        )
    elif kind == "eks_nodegroup":
        resource_id = director.create_eks_nodegroup(
            cluster_name="cluster",
            nodegroup_name="nodegroup",
            instance_types=["t3.medium"],
            desired_size=2,
            min_size=1,
            max_size=5,
            disk_size=20,
            account_id=_ACCOUNT,
            region=_REGION,
        )
    elif kind == "s3":
        resource_id = director.create_s3_bucket(
            bucket_name="bucket", account_id=_ACCOUNT, region=_REGION
        )
    elif kind == "dynamodb":
        resource_id = director.create_table(
            table_name="table",
            billing_mode="PROVISIONED",
            account_id=_ACCOUNT,
            region=_REGION,
            rcu=10,
            wcu=10,
        )
    elif kind == "sqs":
        resource_id = director.create_sqs_queue(
            queue_name="queue", account_id=_ACCOUNT, region=_REGION
        )
    elif kind == "lambda":
        resource_id = director.create_function(
            function_name="function",
            runtime="python3.12",
            memory_mb=128,
            timeout_seconds=3,
            account_id=_ACCOUNT,
            region=_REGION,
        )
    elif kind == "sns":
        resource_id = director.create_sns_topic(
            topic_name="topic", account_id=_ACCOUNT, region=_REGION
        )
    elif kind == "ecs_service":
        resource_id = director.create_ecs_service(
            cluster_name="cluster",
            service_name="service",
            task_definition="task:1",
            desired_count=1,
            launch_type="FARGATE",
            cpu="256",
            memory="512",
            account_id=_ACCOUNT,
            region=_REGION,
        )
    elif kind == "natgateway":
        resource_id = director.create_nat_gateway(account_id=_ACCOUNT, region=_REGION)
    elif kind == "secretsmanager":
        resource_id = director.create_secret(
            secret_name="secret", account_id=_ACCOUNT, region=_REGION
        )
    else:  # pragma: no cover - guarded by the parametrised table below
        raise AssertionError(f"unknown resource kind {kind!r}")
    director.env.run(until=director.env.now + 1000)
    return resource_id


@pytest.mark.parametrize(
    ("kind", "update", "expected"),
    [
        pytest.param(
            "bedrock",
            lambda d, rid: d.update_bedrock_endpoint(
                rid,
                hourly_input_tokens=11,
                hourly_output_tokens=22,
                hourly_cache_read_tokens=33,
                hourly_cache_write_tokens=44,
            ),
            (
                "hourly_input_tokens",
                "hourly_output_tokens",
                "hourly_cache_read_tokens",
                "hourly_cache_write_tokens",
            ),
            id="bedrock-all-tokens",
        ),
        pytest.param(
            "bedrock",
            lambda d, rid: d.update_bedrock_endpoint(rid, hourly_output_tokens=22),
            ("hourly_output_tokens",),
            id="bedrock-only-supplied-token",
        ),
        pytest.param(
            "bedrock",
            lambda d, rid: d.update_bedrock_endpoint(rid, model_id="other-model"),
            None,
            id="bedrock-model-only",
        ),
        pytest.param(
            "apigateway",
            lambda d, rid: d.update_api_gateway(rid, monthly_requests=250),
            ("monthly_requests",),
            id="api-gateway",
        ),
        pytest.param(
            "apigateway",
            lambda d, rid: d.update_api_gateway(rid),
            None,
            id="api-gateway-no-requests",
        ),
        pytest.param(
            "elb",
            lambda d, rid: d.update_load_balancer(rid, lcu_hours=1.5),
            ("lcu_hours",),
            id="elb",
        ),
        pytest.param(
            "elb",
            lambda d, rid: d.update_load_balancer(rid),
            None,
            id="elb-no-lcu",
        ),
        pytest.param(
            "eks_nodegroup",
            lambda d, rid: d.scale_eks_nodegroup(rid, desired_size=3, min_size=2, max_size=6),
            ("desired_size",),
            id="eks-desired-size-only",
        ),
        pytest.param(
            "eks_nodegroup",
            lambda d, rid: d.scale_eks_nodegroup(rid, min_size=2, max_size=6),
            None,
            id="eks-bounds-only",
        ),
        pytest.param(
            "s3",
            lambda d, rid: d.update_s3_bucket_storage(rid, storage_bytes=123456, object_count=7),
            ("storage_bytes",),
            id="s3-storage",
        ),
        pytest.param(
            "s3",
            lambda d, rid: d.update_s3_bucket_storage(rid, object_count=7),
            None,
            id="s3-object-count-only",
        ),
        pytest.param(
            "dynamodb",
            lambda d, rid: d.update_table_capacity(rid, rcu=20, wcu=30),
            ("read_capacity_units", "write_capacity_units"),
            id="dynamodb-both",
        ),
        pytest.param(
            "dynamodb",
            lambda d, rid: d.update_table_capacity(rid, rcu=20),
            ("read_capacity_units",),
            id="dynamodb-rcu-only",
        ),
        pytest.param(
            "dynamodb",
            lambda d, rid: d.update_table_capacity(rid, wcu=30),
            ("write_capacity_units",),
            id="dynamodb-wcu-only",
        ),
        pytest.param(
            "sqs",
            lambda d, rid: d.update_sqs_queue(rid, monthly_requests=500),
            ("monthly_requests",),
            id="sqs",
        ),
        pytest.param(
            "sqs",
            lambda d, rid: d.update_sqs_queue(rid),
            None,
            id="sqs-no-requests",
        ),
        pytest.param(
            "lambda",
            lambda d, rid: d.invoke_function(rid, count=5000),
            ("invocations_per_hour",),
            id="lambda-count",
        ),
        pytest.param(
            "lambda",
            lambda d, rid: d.invoke_function(rid, count=None, avg_duration_ms=250),
            None,
            id="lambda-duration-only",
        ),
        pytest.param(
            "sns",
            lambda d, rid: d.update_sns_topic(rid, monthly_notifications=500),
            ("monthly_notifications",),
            id="sns",
        ),
        pytest.param(
            "sns",
            lambda d, rid: d.update_sns_topic(rid),
            None,
            id="sns-no-notifications",
        ),
        pytest.param(
            "ecs_service",
            lambda d, rid: d.update_ecs_service(rid, desired_count=2),
            ("desired_count",),
            id="ecs-scale-up",
        ),
        pytest.param(
            "ecs_service",
            lambda d, rid: d.update_ecs_service(rid, desired_count=1),
            ("desired_count", "running_count"),
            id="ecs-running-matches-desired",
        ),
        pytest.param(
            "ecs_service",
            lambda d, rid: d.update_ecs_service(rid),
            None,
            id="ecs-no-desired-count",
        ),
        pytest.param(
            "natgateway",
            lambda d, rid: d.update_nat_gateway(rid, data_processed_gb=50.5),
            ("data_processed_gb",),
            id="nat-gateway",
        ),
        pytest.param(
            "natgateway",
            lambda d, rid: d.update_nat_gateway(rid),
            None,
            id="nat-gateway-no-data",
        ),
        pytest.param(
            "secretsmanager",
            lambda d, rid: d.update_secret(rid, monthly_api_calls=900),
            ("monthly_api_calls",),
            id="secrets-manager",
        ),
        pytest.param(
            "secretsmanager",
            lambda d, rid: d.update_secret(rid),
            None,
            id="secrets-manager-no-calls",
        ),
    ],
)
def test_update_handlers_rebase_only_supplied_demand_attributes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    update: Callable[[FluxDirector, str], bool],
    expected: tuple[str, ...] | None,
) -> None:
    """Every update handler calls ``_demand_rebase`` with only the supplied attributes."""
    director = FluxDirector(
        scenario=ScenarioConfig.model_validate(_MINIMAL_SCENARIO), output_dir=tmp_path
    )
    resource_id = _create_rebase_resource(director, kind)
    calls: list[tuple[str, tuple[str, ...]]] = []
    original = director._demand_rebase

    def spy(resource: Resource, *names: str) -> None:
        calls.append((resource.id, names))
        original(resource, *names)

    monkeypatch.setattr(director, "_demand_rebase", spy)

    assert update(director, resource_id) is True
    if expected is None:
        assert calls == []
    else:
        assert calls == [(resource_id, expected)]


def test_service_lifecycle_writes_do_not_call_demand_rebase(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ECS creation/task-start/termination lifecycle writes leave demand baselines alone."""
    director = FluxDirector(
        scenario=ScenarioConfig.model_validate(_MINIMAL_SCENARIO), output_dir=tmp_path
    )
    calls: list[tuple[str, tuple[str, ...]]] = []
    original = director._demand_rebase

    def spy(resource: Resource, *names: str) -> None:
        calls.append((resource.id, names))
        original(resource, *names)

    monkeypatch.setattr(director, "_demand_rebase", spy)
    resource_id = director.create_ecs_service(
        cluster_name="cluster",
        service_name="service",
        task_definition="task:1",
        desired_count=1,
        launch_type="FARGATE",
        cpu="256",
        memory="512",
        account_id=_ACCOUNT,
        region=_REGION,
    )
    director.env.run(until=director.env.now + 1000)
    service = director.world.get_resource(resource_id)
    assert service is not None
    assert service.running_count == 1
    assert calls == []

    assert director.delete_ecs_service(resource_id) is True
    director.env.run(until=director.env.now + 1000)
    assert calls == []


def test_demand_rebase_marks_existing_state_and_notifies_observers(tmp_path: Path) -> None:
    """The hook flags only existing state, guards empty names and tolerates bare observers."""
    from curgen.director.demand import DemandState

    director = FluxDirector(
        scenario=ScenarioConfig.model_validate(_MINIMAL_SCENARIO), output_dir=tmp_path
    )
    resource_id = director.create_sqs_queue(queue_name="queue", account_id=_ACCOUNT, region=_REGION)
    resource = director.world.get_resource(resource_id)
    assert resource is not None
    state = DemandState(
        baseline=100.0,
        origin=100.0,
        last_set=60.0,
        last_block=datetime(2024, 1, 1, tzinfo=UTC),
    )
    director._demand_state[resource_id] = {"monthly_requests": state}

    class BareObserver:
        pass

    class RecordingObserver:
        def __init__(self) -> None:
            self.calls: list[tuple[str, tuple[str, ...]]] = []

        def on_demand_rebase(self, resource: Resource, names: tuple[str, ...]) -> None:
            self.calls.append((resource.id, names))

    bare = BareObserver()
    recording = RecordingObserver()
    director.add_observer(bare)  # type: ignore[arg-type]
    director.add_observer(recording)  # type: ignore[arg-type]

    director._demand_rebase(resource)
    assert recording.calls == []
    assert state.rebase is False

    director._demand_rebase(resource, "monthly_requests", "not_tracked")
    assert state.rebase is True
    assert "not_tracked" not in director._demand_state[resource_id]
    assert recording.calls == [(resource_id, ("monthly_requests", "not_tracked"))]

    recording.calls.clear()
    state.rebase = False
    director._suppress_notifications = True
    director._demand_rebase(resource, "monthly_requests")
    assert state.rebase is True
    assert recording.calls == []


# ---------------------------------------------------------------------------
# The hand-maintained attribute table
# ---------------------------------------------------------------------------

#: The model each ``Resource.resource_type`` the demand process varies is stored in.
_MODELS: dict[str, type[Resource]] = {
    "apigateway": APIGatewayResource,
    "bedrock": BedrockResource,
    "cloudfront": CloudFrontDistributionResource,
    "cloudwatchlogs": CloudWatchLogsResource,
    "dynamodb": DynamoDBResource,
    "ecs_service": ECSServiceResource,
    "eks_nodegroup": EKSNodeGroupResource,
    "elb": ELBResource,
    "kms": KMSKeyResource,
    "lambda": LambdaResource,
    "natgateway": NATGatewayResource,
    "s3": S3BucketResource,
    "secretsmanager": SecretsManagerResource,
    "sns": SNSTopicResource,
    "sqs": SQSQueueResource,
}


def _modelled_resource_types() -> set[str]:
    """Every ``Resource.resource_type`` CURGen models, read from the resource classes."""
    import curgen.models as models

    return {
        cls.model_fields["resource_type"].default
        for name, cls in vars(models).items()
        if isinstance(cls, type)
        and issubclass(cls, Resource)
        and cls is not Resource
        and "resource_type" in cls.model_fields
    }


class TestDemandAttributeTable:
    """The table and the service set are maintained by hand; they must not drift."""

    def test_keys_match_the_variable_services(self) -> None:
        assert set(DEMAND_ATTRIBUTES) == DEMAND_VARIABLE_SERVICES
        assert set(_MODELS) == DEMAND_VARIABLE_SERVICES

    def test_every_modelled_resource_type_is_classified_exactly_once(self) -> None:
        """Every modelled resource type is either varied or flat, never both and never neither."""
        variable = set(DEMAND_VARIABLE_SERVICES)
        fixed = set(DEMAND_FIXED_SERVICES)
        assert set(DEMAND_ATTRIBUTES) == variable
        assert not (variable & fixed), (
            f"resource types both variable and fixed: {sorted(variable & fixed)}"
        )
        modelled = _modelled_resource_types()
        assert variable | fixed == modelled, (
            "the demand inventory does not match the modelled resource types: "
            f"missing {sorted(modelled - (variable | fixed))}, "
            f"unmodelled {sorted((variable | fixed) - modelled)}"
        )
        for resource_type, reason in DEMAND_FIXED_SERVICES.items():
            assert reason.strip(), f"{resource_type} has no reason for staying flat"

    def test_every_attribute_is_a_real_bounded_model_field(self) -> None:
        for resource_type, rows in DEMAND_ATTRIBUTES.items():
            model = _MODELS[resource_type]
            for row in rows:
                field = model.model_fields.get(row.name)
                assert field is not None, (
                    f"{resource_type}.{row.name} is in the demand table but not on {model.__name__}"
                )
                bounds = [meta for meta in field.metadata if getattr(meta, "ge", None) is not None]
                assert bounds, (
                    f"{model.__name__}.{row.name} has no ge= bound for the table to respect"
                )
                assert row.minimum >= float(bounds[0].ge), (
                    f"{resource_type}.{row.name}: table floor {row.minimum} is below the "
                    f"model's ge={bounds[0].ge}"
                )
                assert row.is_int == (field.annotation is int), (
                    f"{resource_type}.{row.name}: is_int={row.is_int} but the field is "
                    f"{field.annotation}"
                )
