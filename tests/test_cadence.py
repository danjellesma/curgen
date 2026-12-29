"""Guards the business-hours cadence: pure shape, configuration, CLI and a real week.

``profile: business`` is the default cadence: the business-hours step becomes a smooth,
hourly, time-zone-aware curve, the weekend and noise are keyed by the local date, and ramps
ease on both sides of the working day. ``profile: none`` keeps the old three-block UTC curve
and reproduces pre-change output byte for byte. The director still records a billing change
only when a resource's metered value actually moves, so the plateau and night hours add no
interval splits.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from statistics import fmean
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from curgen.cli import main
from curgen.demand import (
    CadencePolicy,
    DemandOverride,
    DemandPolicy,
    demand_block_start,
    demand_factor,
    demand_noise_draw,
    long_term_factor,
)
from curgen.director import FluxDirector
from curgen.scenario import DemandConfig, ScenarioConfig
from tests.test_demand import (
    SEED,
    _billable_interval_counts,
    _daily_costs,
    _reconciliation_errors,
    _resource_id,
    _run_scenario,
    _scenario_with_demand,
)

# ---------------------------------------------------------------------------
# Pure shape
# ---------------------------------------------------------------------------


def _factor(
    policy: DemandPolicy,
    block: datetime,
    *,
    resource_id: str = "queue-1",
) -> float:
    """Evaluate one resource's multiplier for a UTC block start."""
    return demand_factor(policy, SEED, resource_id, block)


class TestBusinessShape:
    """The smooth business curve: plateau, ramps, step and local-time behavior."""

    def test_plateau_is_one_and_off_hours_is_the_off_factor(self) -> None:
        policy = DemandPolicy(
            cadence=CadencePolicy(
                profile="business", timezone="UTC", hours="09:00-18:00", ramp_hours=2.0
            ),
            noise=0.0,
        )
        wednesday = datetime(2024, 1, 3, tzinfo=UTC)
        for hour in range(9, 18):
            block = wednesday.replace(hour=hour)
            assert _factor(policy, block) == pytest.approx(1.0), hour
        for hour in (*range(0, 6), *range(21, 24)):
            block = wednesday.replace(hour=hour)
            assert _factor(policy, block) == pytest.approx(policy.off_hours_factor), hour

    def test_ramps_are_monotone_and_continuous_with_the_plateau(self) -> None:
        # Half-hour bounds place each block's midpoint on a ramp edge or the plateau.
        policy = DemandPolicy(
            cadence=CadencePolicy(
                profile="business", timezone="UTC", hours="09:30-18:30", ramp_hours=2.0
            ),
            noise=0.0,
        )
        wednesday = datetime(2024, 1, 3, tzinfo=UTC)
        off = policy.off_hours_factor
        mid = off + (1.0 - off) * 0.5

        ramp_up = [_factor(policy, wednesday.replace(hour=h)) for h in (7, 8, 9)]
        assert ramp_up == pytest.approx([off, mid, 1.0])
        assert ramp_up[0] < ramp_up[1] < ramp_up[2]

        ramp_down = [_factor(policy, wednesday.replace(hour=h)) for h in (18, 19, 20)]
        assert ramp_down == pytest.approx([1.0, mid, off])
        assert ramp_down[0] > ramp_down[1] > ramp_down[2]

    def test_zero_ramp_hours_is_a_step(self) -> None:
        policy = DemandPolicy(
            cadence=CadencePolicy(
                profile="business", timezone="UTC", hours="09:00-18:00", ramp_hours=0.0
            ),
            noise=0.0,
        )
        wednesday = datetime(2024, 1, 3, tzinfo=UTC)
        assert _factor(policy, wednesday.replace(hour=8)) == pytest.approx(policy.off_hours_factor)
        assert _factor(policy, wednesday.replace(hour=9)) == pytest.approx(1.0)
        assert _factor(policy, wednesday.replace(hour=17)) == pytest.approx(1.0)
        assert _factor(policy, wednesday.replace(hour=18)) == pytest.approx(policy.off_hours_factor)

    def test_business_hours_utc_is_ignored_under_the_business_profile(self) -> None:
        cadence = CadencePolicy(
            profile="business", timezone="UTC", hours="09:00-18:00", ramp_hours=0.0
        )
        first = DemandPolicy(cadence=cadence, business_hours_utc=(0, 1), noise=0.0)
        second = DemandPolicy(cadence=cadence, business_hours_utc=(13, 23), noise=0.0)
        block = datetime(2024, 1, 3, 10, tzinfo=UTC)
        assert _factor(first, block) == _factor(second, block)

    def test_dst_zone_follows_local_wall_clock(self) -> None:
        """America/New_York's March spring-forward changes which UTC hour is 10:30 local."""
        policy = DemandPolicy(
            cadence=CadencePolicy(
                profile="business",
                timezone="America/New_York",
                hours="10:00-17:00",
                ramp_hours=0.0,
            ),
            noise=0.0,
        )
        # Friday is EST (-5): 14:30 UTC is 09:30 local (off), 15:30 UTC is 10:30 (open).
        friday_early = datetime(2024, 3, 8, 14, tzinfo=UTC)
        friday_open = datetime(2024, 3, 8, 15, tzinfo=UTC)
        # Monday is EDT (-4): 14:30 UTC is 10:30 local (open).
        monday_early = datetime(2024, 3, 11, 14, tzinfo=UTC)
        assert _factor(policy, friday_early) == pytest.approx(policy.off_hours_factor)
        assert _factor(policy, friday_open) == pytest.approx(1.0)
        assert _factor(policy, monday_early) == pytest.approx(1.0)
        assert _factor(policy, friday_open) == _factor(policy, monday_early)

    def test_weekend_is_decided_by_the_local_date(self) -> None:
        policy = DemandPolicy(
            cadence=CadencePolicy(
                profile="business",
                timezone="America/Los_Angeles",
                hours="00:00-24:00",
                ramp_hours=0.0,
            ),
            weekend_factor=0.5,
            off_hours_factor=1.0,
            noise=0.0,
        )
        # 07:30 UTC Saturday is 23:30 Friday local, so it is a weekday.
        local_friday = datetime(2024, 1, 6, 7, tzinfo=UTC)
        # 16:30 UTC Saturday is 08:30 Saturday local.
        local_saturday = datetime(2024, 1, 6, 16, tzinfo=UTC)
        assert _factor(policy, local_friday) == pytest.approx(1.0)
        assert _factor(policy, local_saturday) == pytest.approx(0.5)

    def test_noise_is_keyed_by_the_local_date(self) -> None:
        policy = DemandPolicy(
            cadence=CadencePolicy(
                profile="business",
                timezone="Pacific/Auckland",
                hours="00:00-24:00",
                ramp_hours=0.0,
            ),
            weekend_factor=1.0,
            off_hours_factor=1.0,
            noise=0.12,
        )
        # Two hours on the same local day share one noise draw despite different UTC times.
        same_day_early = datetime(2024, 1, 3, 8, tzinfo=UTC)  # 21:30 local Jan 3
        same_day_late = datetime(2024, 1, 3, 10, tzinfo=UTC)  # 23:30 local Jan 3
        next_local_day = datetime(2024, 1, 3, 11, tzinfo=UTC)  # 00:30 local Jan 4
        assert _factor(policy, same_day_early) == _factor(policy, same_day_late)
        assert _factor(policy, same_day_early) != _factor(policy, next_local_day)
        for block in (same_day_early, next_local_day):
            assert 1.0 - policy.noise <= _factor(policy, block) <= 1.0 + policy.noise

    def test_override_cadence_none_falls_back_to_the_three_block_curve(self) -> None:
        base = DemandPolicy(
            cadence=CadencePolicy(profile="business"),
            overrides={"sqs": DemandOverride(cadence="none")},
        )
        assert base.for_resource_type("sqs").cadence.profile == "none"
        assert base.for_resource_type("lambda").cadence.profile == "business"
        timestamp = datetime(2024, 1, 3, 14, 37)
        assert demand_block_start(timestamp, base, resource_type="sqs") == datetime(
            2024, 1, 3, 13, 0, tzinfo=UTC
        )
        assert demand_block_start(timestamp, base, resource_type="lambda") == datetime(
            2024, 1, 3, 14, 0, tzinfo=UTC
        )

    def test_override_cadence_business_opts_a_type_into_the_smooth_curve(self) -> None:
        base = DemandPolicy(
            cadence=CadencePolicy(profile="none"),
            overrides={"lambda": DemandOverride(cadence="business")},
        )
        assert base.for_resource_type("lambda").cadence.profile == "business"
        assert base.for_resource_type("sqs").cadence.profile == "none"


# ---------------------------------------------------------------------------
# Configuration validation
# ---------------------------------------------------------------------------


def _business_director(
    tmp_path: Path,
    *,
    start_date: str,
    duration_hours: int,
    timezone: str = "UTC",
    hours: str = "09:00-18:00",
    ramp_hours: float = 2.0,
    noise: float = 0.12,
    trend_pct_per_month: float = 0.0,
    overrides: dict[str, Any] | None = None,
) -> tuple[FluxDirector, ScenarioConfig]:
    """Build a director whose scenario runs the business cadence from ``start_date``."""
    demand: dict[str, Any] = {
        "cadence": {
            "profile": "business",
            "timezone": timezone,
            "hours": hours,
            "ramp_hours": ramp_hours,
        },
        "noise": noise,
    }
    if trend_pct_per_month:
        demand["trend_pct_per_month"] = trend_pct_per_month
    if overrides:
        demand["overrides"] = overrides
    scenario = ScenarioConfig.model_validate(
        {
            "seed": SEED,
            "company": "test-company",
            "simulation": {
                "start_date": start_date,
                "duration_hours": duration_hours,
                "accounts": [
                    {"id": "123456789012", "name": "test-account", "regions": ["us-east-1"]}
                ],
            },
            "scripted_events": [],
            "demand": demand,
        }
    )
    return FluxDirector(scenario=scenario, output_dir=tmp_path), scenario


class TestElasticFastPath:
    """The director's token fast path agrees with a public recompute every hour."""

    def test_fast_path_matches_public_demand_factor_across_dst_and_local_dates(
        self, tmp_path: Path
    ) -> None:
        """Every hour over several days matches a fresh ``demand_factor`` evaluation.

        The window starts on 2024-03-08 in ``America/New_York`` so it crosses a
        daylight-saving transition and several local-date changes; the trend and
        seasonality knobs also move the long-term part of the token.
        """
        start = datetime(2024, 3, 8, tzinfo=UTC)
        duration_hours = 120
        director, scenario = _business_director(
            tmp_path,
            start_date=start.isoformat(),
            duration_hours=duration_hours,
            timezone="America/New_York",
            hours="09:00-18:00",
            ramp_hours=2.0,
            noise=0.12,
            trend_pct_per_month=5.0,
        )
        resource_id = director.create_function(
            function_name="fn",
            runtime="python3.12",
            memory_mb=256,
            timeout_seconds=30,
            account_id="123456789012",
            region="us-east-1",
            invocations_per_hour=2000,
        )
        director.env.run(until=director.env.now + 1000)
        resource = director.world.get_resource(resource_id)
        assert resource is not None

        policy = scenario.demand.to_policy()
        run_start = start
        local_zone = ZoneInfo("America/New_York")
        seen_dates: set[date] = set()
        for hour in range(duration_hours):
            timestamp = start + timedelta(hours=hour)
            director._apply_demand(timestamp)
            block = demand_block_start(timestamp, policy, resource_type="lambda")
            factor = demand_factor(policy, SEED, resource_id, block, resource_type="lambda")
            long_term = long_term_factor(policy, block, run_start, resource_type="lambda")
            if long_term != 1.0:
                factor = max(policy.min_factor, factor * long_term)
            expected = max(1, round(2000 * factor))
            assert resource.invocations_per_hour == expected, timestamp
            local_midpoint = (block + timedelta(minutes=30)).astimezone(local_zone)
            seen_dates.add(local_midpoint.date())
        # The window really did cross multiple local dates and the DST change.
        assert len(seen_dates) >= 5

    def test_flat_plateau_hours_do_no_noise_draws(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Once a plateau hour is priced, the rest draw no elastic noise."""
        start = datetime(2024, 1, 3, tzinfo=UTC)  # a Wednesday
        director, _ = _business_director(
            tmp_path,
            start_date=start.isoformat(),
            duration_hours=24,
            timezone="UTC",
            hours="09:00-18:00",
            ramp_hours=2.0,
            noise=0.12,
        )
        resource_id = director.create_function(
            function_name="fn",
            runtime="python3.12",
            memory_mb=256,
            timeout_seconds=30,
            account_id="123456789012",
            region="us-east-1",
            invocations_per_hour=2000,
        )
        director.env.run(until=director.env.now + 1000)
        resource = director.world.get_resource(resource_id)
        assert resource is not None

        draws: list[tuple[str, date]] = []

        def counting_draw(seed: int, rid: str, noise_date: date) -> float:
            draws.append((rid, noise_date))
            return demand_noise_draw(seed, rid, noise_date)

        monkeypatch.setattr("curgen.director.demand.demand_noise_draw", counting_draw)

        plateau = [start + timedelta(hours=hour) for hour in range(9, 18)]
        director._apply_demand(plateau[0])
        assert len(draws) == 1
        price = resource.invocations_per_hour
        draws.clear()
        for timestamp in plateau[1:]:
            director._apply_demand(timestamp)
        assert draws == []
        assert resource.invocations_per_hour == price

    def test_eks_bounds_only_change_is_reclamped_the_next_hour(self, tmp_path: Path) -> None:
        """A scripted min/max change without desired_size is honoured at the next tick."""
        start = datetime(2024, 1, 3, tzinfo=UTC)
        director, _ = _business_director(
            tmp_path,
            start_date=start.isoformat(),
            duration_hours=24,
            timezone="UTC",
            hours="09:00-18:00",
            ramp_hours=2.0,
            noise=0.0,
        )
        resource_id = director.create_eks_nodegroup(
            cluster_name="cluster",
            nodegroup_name="nodegroup",
            instance_types=["t3.medium"],
            desired_size=10,
            min_size=1,
            max_size=20,
            disk_size=20,
            account_id="123456789012",
            region="us-east-1",
        )
        director.env.run(until=director.env.now + 1000)
        resource = director.world.get_resource(resource_id)
        assert resource is not None

        director._apply_demand(start + timedelta(hours=10))
        assert resource.desired_size == 10
        assert director.scale_eks_nodegroup(resource_id, min_size=15, max_size=20) is True
        assert resource.desired_size == 10
        director._apply_demand(start + timedelta(hours=11))
        assert resource.desired_size == 15

    def test_storage_change_on_a_flat_hour_reports_the_elastic_factor(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A log group's midnight byte growth is described with the traffic factor in force.

        UTC midnight is 01:00 in Berlin, a flat night hour, so the elastic attribute takes
        the fast path while the storage attribute grows.
        """
        start = datetime(2024, 1, 3, tzinfo=UTC)
        director, scenario = _business_director(
            tmp_path,
            start_date=start.isoformat(),
            duration_hours=48,
            timezone="Europe/Berlin",
        )
        resource_id = director.create_log_group(
            log_group_name="logs",
            retention_days=30,
            stored_bytes=100 * 1024**3,
            ingested_bytes_per_month=50 * 1024**3,
            account_id="123456789012",
            region="us-east-1",
        )
        director.env.run(until=director.env.now + 1000)
        factors: dict[datetime, float] = {}
        monkeypatch.setattr(
            director,
            "_notify_demand_change",
            lambda _resource, timestamp, detail: factors.update({timestamp: detail.factor}),
        )
        for hour in range(26):
            director._apply_demand(start + timedelta(hours=hour))

        midnight = start + timedelta(hours=24)
        assert start + timedelta(hours=25) not in factors  # still flat, nothing moved
        assert factors[midnight] == demand_factor(
            scenario.demand.to_policy(),
            SEED,
            resource_id,
            midnight,
            resource_type="cloudwatchlogs",
        )

    def test_scripted_change_on_a_flat_plateau_rebases_and_reprices(self, tmp_path: Path) -> None:
        """A scripted write on a plateau is not skipped as an already-priced hour."""
        start = datetime(2024, 1, 3, tzinfo=UTC)  # Wednesday
        director, scenario = _business_director(
            tmp_path,
            start_date=start.isoformat(),
            duration_hours=24,
            timezone="UTC",
            hours="09:00-18:00",
            ramp_hours=2.0,
            noise=0.12,
        )
        resource_id = director.create_function(
            function_name="fn",
            runtime="python3.12",
            memory_mb=256,
            timeout_seconds=30,
            account_id="123456789012",
            region="us-east-1",
            invocations_per_hour=2000,
        )
        director.env.run(until=director.env.now + 1000)
        resource = director.world.get_resource(resource_id)
        assert resource is not None

        first_hour = start + timedelta(hours=9)
        second_hour = start + timedelta(hours=10)
        director._apply_demand(first_hour)
        # Both hours are on the plateau: same shape, same local date, same token.
        assert director.invoke_function(resource_id, count=5000) is True
        assert resource.invocations_per_hour == 5000  # type: ignore[attr-defined]
        director._apply_demand(second_hour)

        factor = demand_factor(
            scenario.demand.to_policy(), SEED, resource_id, second_hour, resource_type="lambda"
        )
        assert factor != 1.0
        assert resource.invocations_per_hour == max(1, round(5000 * factor))  # type: ignore[attr-defined]

    def test_noise_cache_is_reused_across_ramps_and_resets_on_local_date(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """One noise draw per resource per local day, including across a DST change."""
        start = datetime(2024, 3, 9, tzinfo=UTC)  # the night before US spring-forward
        zone = ZoneInfo("America/New_York")
        duration_hours = 72
        director, _ = _business_director(
            tmp_path,
            start_date=start.isoformat(),
            duration_hours=duration_hours,
            timezone="America/New_York",
            hours="09:00-18:00",
            ramp_hours=2.0,
            noise=0.12,
        )
        resource_id = director.create_function(
            function_name="fn",
            runtime="python3.12",
            memory_mb=256,
            timeout_seconds=30,
            account_id="123456789012",
            region="us-east-1",
            invocations_per_hour=2000,
        )
        director.env.run(until=director.env.now + 1000)

        draws: list[tuple[str, date]] = []

        def counting_draw(seed: int, rid: str, noise_date: date) -> float:
            draws.append((rid, noise_date))
            return demand_noise_draw(seed, rid, noise_date)

        monkeypatch.setattr("curgen.director.demand.demand_noise_draw", counting_draw)
        for hour in range(duration_hours):
            director._apply_demand(start + timedelta(hours=hour))

        expected_dates = {
            (start + timedelta(hours=hour, minutes=30)).astimezone(zone).date()
            for hour in range(duration_hours)
        }
        drawn_dates = [noise_date for _, noise_date in draws]
        assert set(drawn_dates) == expected_dates
        assert len(drawn_dates) == len(set(drawn_dates))
        assert all(rid == resource_id for rid, _ in draws)

        date_changes = {
            hour % 24
            for hour in range(1, duration_hours)
            if (start + timedelta(hours=hour, minutes=30)).astimezone(zone).date()
            != (start + timedelta(hours=hour - 1, minutes=30)).astimezone(zone).date()
        }
        # Local midnight is 05:00 UTC before the change and 04:00 UTC after it.
        assert date_changes == {4, 5}

    def test_caches_drop_resources_that_left_the_world(self, tmp_path: Path) -> None:
        """The noise and state caches are bounded and pruned when resources disappear."""
        start = datetime(2024, 1, 3, tzinfo=UTC)
        director, _ = _business_director(
            tmp_path,
            start_date=start.isoformat(),
            duration_hours=24,
            timezone="UTC",
        )
        resource_id = director.create_function(
            function_name="fn",
            runtime="python3.12",
            memory_mb=256,
            timeout_seconds=30,
            account_id="123456789012",
            region="us-east-1",
            invocations_per_hour=2000,
        )
        director.env.run(until=director.env.now + 1000)
        director._apply_demand(start)

        cache = director._demand_noise_cache
        assert cache is not None
        assert resource_id in cache
        cache["ghost-resource"] = (date(2024, 1, 3), 0.5)
        director._demand_state["ghost-resource"] = {}
        director._demand_cache_limit = 1

        director._apply_demand(start)

        assert "ghost-resource" not in cache
        assert "ghost-resource" not in director._demand_state
        assert resource_id in cache
        assert len(cache) == 1

    def test_zero_task_ecs_service_gets_demand_after_scale_up(self, tmp_path: Path) -> None:
        """A service created at zero tasks is billable again once tasks are running."""
        start = datetime(2024, 1, 3, tzinfo=UTC)
        director, _ = _business_director(
            tmp_path,
            start_date=start.isoformat(),
            duration_hours=24,
            timezone="UTC",
            hours="09:00-18:00",
            ramp_hours=2.0,
            noise=0.12,
        )
        director.create_ecs_cluster(
            cluster_name="cluster", account_id="123456789012", region="us-east-1"
        )
        service_id = director.create_ecs_service(
            cluster_name="cluster",
            service_name="service",
            task_definition="task:1",
            desired_count=0,
            launch_type="FARGATE",
            cpu="256",
            memory="512",
            account_id="123456789012",
            region="us-east-1",
        )
        director.env.run(until=director.env.now + 100)
        service = director.world.get_resource(service_id)
        assert service is not None
        assert service.running_count == 0

        # The off-hours demand pass sees the zero-task service as non-billable.
        director._apply_demand(start + timedelta(hours=1))
        assert service.running_count == 0

        assert director.update_ecs_service(service_id, desired_count=10) is True
        director.env.run(until=director.env.now + 100)
        assert service.running_count == 10

        # It is billable now, so the next off-hours block must move its count.
        director._apply_demand(start + timedelta(hours=2))
        assert service.desired_count == service.running_count
        assert 1 <= service.running_count < 10

    def test_billability_cache_allowlist_is_state_only(self) -> None:
        """Types whose billability reads a plain attribute are never cached."""
        from curgen.director.demand import _STATE_BILLABLE_TYPES
        from curgen.models import (
            CloudFrontDistributionResource,
            DataTransferResource,
            ECSServiceResource,
            LambdaResource,
        )

        assert ECSServiceResource not in _STATE_BILLABLE_TYPES
        assert CloudFrontDistributionResource not in _STATE_BILLABLE_TYPES
        assert DataTransferResource not in _STATE_BILLABLE_TYPES
        assert LambdaResource in _STATE_BILLABLE_TYPES


class TestCadenceConfigValidation:
    """Reject a cadence that could not be evaluated or would cross local midnight."""

    def test_bad_timezone_is_rejected(self) -> None:
        with pytest.raises(ValidationError, match="IANA"):
            DemandConfig(cadence={"profile": "business", "timezone": "Mars/Phobos"})

    @pytest.mark.parametrize(
        "hours",
        ["18:00-09:00", "09:00-09:00", "9-5", "9:00-18:00", "09:60-18:00", "25:00-26:00"],
    )
    def test_malformed_or_reversed_hours_are_rejected(self, hours: str) -> None:
        with pytest.raises(ValidationError):
            DemandConfig(cadence={"hours": hours})

    @pytest.mark.parametrize(
        ("hours", "ramp_hours"),
        [("01:00-23:00", 2.0), ("09:00-23:00", 2.0), ("00:30-18:00", 1.0)],
    )
    def test_ramp_crossing_local_midnight_is_rejected(self, hours: str, ramp_hours: float) -> None:
        with pytest.raises(ValidationError, match="midnight"):
            DemandConfig(cadence={"hours": hours, "ramp_hours": ramp_hours})

    @pytest.mark.parametrize(("hours", "ramp_hours"), [("02:00-22:00", 2.0), ("09:00-18:00", 0)])
    def test_ramp_inside_the_local_day_is_accepted(self, hours: str, ramp_hours: float) -> None:
        config = DemandConfig(cadence={"hours": hours, "ramp_hours": ramp_hours})
        assert config.cadence.hours == hours
        assert config.cadence.ramp_hours == ramp_hours

    def test_business_cadence_with_demand_disabled_is_accepted_and_flat(self) -> None:
        for demand in (
            {"enabled": False, "cadence": {"profile": "business"}},
            {"enabled": False},
        ):
            scenario = _scenario_with_demand(demand)
            assert scenario.demand.enabled is False
            policy = scenario.demand.to_policy()
            assert policy.enabled is False
            block = datetime(2024, 1, 3, 15, tzinfo=UTC)
            assert demand_factor(policy, SEED, "queue-1", block) == 1.0

    def test_cadence_timezone_alone_keeps_the_business_defaults(self) -> None:
        config = DemandConfig(cadence={"timezone": "Europe/Berlin"})
        assert config.cadence.profile == "business"
        assert config.cadence.timezone == "Europe/Berlin"
        assert config.cadence.hours == "09:00-18:00"
        assert config.cadence.ramp_hours == 2.0

    def test_business_hours_utc_alone_keeps_the_business_defaults(self) -> None:
        scenario = _scenario_with_demand({"business_hours_utc": [9, 17]})
        assert scenario.demand.business_hours_utc == (9, 17)
        assert scenario.demand.cadence.profile == "business"
        assert scenario.demand.cadence.timezone == "America/New_York"
        assert scenario.demand.cadence.hours == "09:00-18:00"

    def test_profile_none_retains_explicit_timezone_and_hours(self) -> None:
        config = DemandConfig(
            cadence={
                "profile": "none",
                "timezone": "Europe/Berlin",
                "hours": "08:00-17:00",
            }
        )
        assert config.cadence.profile == "none"
        assert config.cadence.timezone == "Europe/Berlin"
        assert config.cadence.hours == "08:00-17:00"
        with pytest.raises(ValidationError, match="IANA"):
            DemandConfig(
                cadence={"profile": "none", "timezone": "Mars/Phobos"},
            )
        with pytest.raises(ValidationError):
            DemandConfig(cadence={"profile": "none", "hours": "18:00-09:00"})

    def test_override_cadence_accepts_none_and_business(self) -> None:
        config = DemandConfig(
            overrides={"sqs": {"cadence": "none"}, "lambda": {"cadence": "business"}}
        )
        assert config.overrides["sqs"].cadence == "none"
        assert config.overrides["lambda"].cadence == "business"
        with pytest.raises(ValidationError):
            DemandConfig(overrides={"sqs": {"cadence": "sometimes"}})

    def test_default_cadence_is_business_in_new_york(self) -> None:
        config = DemandConfig()
        assert config.cadence.profile == "business"
        assert config.cadence.timezone == "America/New_York"
        assert config.cadence.hours == "09:00-18:00"
        assert config.cadence.ramp_hours == 2.0


# ---------------------------------------------------------------------------
# Integration: a real week of billing
# ---------------------------------------------------------------------------

WEEK_START = "2024-01-01T00:00:00"
WEEK_HOURS = 168

_BASE_SCENARIO_YAML = f"""\
scenario_name: cadence-business-week
company: Test Corp
seed: {SEED}
simulation:
  start_date: "{WEEK_START}"
  duration_hours: {WEEK_HOURS}
  accounts:
    - id: "123456789012"
      name: Production
      regions: [us-east-1]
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
  - hour: 0
    action: create_kms_keys
    count: 1
"""

_BUSINESS_SCENARIO_YAML = (
    _BASE_SCENARIO_YAML
    + """\
demand:
  cadence:
    profile: business
    timezone: UTC
    hours: "09:00-18:00"
    ramp_hours: 2
"""
)

_EXPLICIT_NONE_SCENARIO_YAML = (
    _BASE_SCENARIO_YAML
    + """\
demand:
  cadence:
    profile: none
"""
)

_EXPLICIT_DEFAULT_SCENARIO_YAML = (
    _BASE_SCENARIO_YAML
    + """\
demand:
  enabled: true
"""
)

_CONSUMPTION_USAGE_TYPES = {"Request", "Lambda-GB-Second"}
_FIXED_USAGE_PREDICATES: dict[str, Callable[[dict[str, Any]], bool]] = {
    "NatGateway-Hours": lambda row: row["line_item_usage_type"] == "NatGateway-Hours",
    "KMS-Keys": lambda row: row["line_item_usage_type"].endswith("-KMS-Keys"),
}


def _is_consumption(row: dict[str, Any]) -> bool:
    usage_type = row["line_item_usage_type"]
    return usage_type in _CONSUMPTION_USAGE_TYPES or usage_type.endswith("-KMS-Requests")


@pytest.fixture(scope="module")
def business_run(tmp_path_factory: pytest.TempPathFactory) -> Any:
    """One week with the business cadence, shared by the assertions about it."""
    return _run_scenario(tmp_path_factory.mktemp("business"), _BUSINESS_SCENARIO_YAML)


@pytest.fixture(scope="module")
def omitted_run(tmp_path_factory: pytest.TempPathFactory) -> Any:
    """The same week with no ``demand`` block at all."""
    return _run_scenario(tmp_path_factory.mktemp("omitted"), _BASE_SCENARIO_YAML)


@pytest.fixture(scope="module")
def explicit_none_run(tmp_path_factory: pytest.TempPathFactory) -> Any:
    """The same week with ``demand.cadence.profile: none`` spelled out."""
    return _run_scenario(tmp_path_factory.mktemp("none"), _EXPLICIT_NONE_SCENARIO_YAML)


@pytest.fixture(scope="module")
def explicit_default_run(tmp_path_factory: pytest.TempPathFactory) -> Any:
    """The same week with ``demand: {enabled: true}`` spelling the defaults out."""
    return _run_scenario(
        tmp_path_factory.mktemp("explicit-default"), _EXPLICIT_DEFAULT_SCENARIO_YAML
    )


def _hourly_costs(
    rows: list[dict[str, Any]], predicate: Callable[[dict[str, Any]], bool]
) -> dict[datetime, float]:
    """Sum a subset of CUR rows' unblended cost by UTC hour."""
    totals: dict[datetime, float] = defaultdict(float)
    for row in rows:
        if predicate(row):
            totals[row["line_item_usage_start_date"]] += float(
                row["line_item_unblended_cost"] or 0.0
            )
    return dict(totals)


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


class TestBusinessWeek:
    """A week under the business cadence has the promised shape and reconciles."""

    def test_weekday_daytime_consumption_exceeds_night_and_weekend(self, business_run: Any) -> None:
        """Weekday 10:00-17:00 local costs clearly more than nights and weekends."""
        hourly = _hourly_costs(business_run.cur_rows, _is_consumption)
        daytime = [
            cost
            for started, cost in hourly.items()
            if started.weekday() < 5 and 10 <= started.hour < 17
        ]
        night = [
            cost
            for started, cost in hourly.items()
            if started.weekday() < 5 and (started.hour < 7 or started.hour >= 20)
        ]
        weekend = [cost for started, cost in hourly.items() if started.weekday() >= 5]

        assert daytime and night and weekend
        assert fmean(daytime) > 1.3 * fmean(night)
        assert fmean(daytime) > 2.0 * fmean(weekend)

    def test_fixed_fees_are_unchanged_by_the_cadence(
        self, business_run: Any, explicit_none_run: Any
    ) -> None:
        """Flat hourly and monthly fees stay identical to the three-block run."""
        for label, predicate in sorted(_FIXED_USAGE_PREDICATES.items()):
            business_daily = _daily_costs(business_run.cur_rows, predicate)
            none_daily = _daily_costs(explicit_none_run.cur_rows, predicate)
            assert business_daily, f"expected {label} rows in the run"
            assert business_daily.keys() == none_daily.keys()
            for day in business_daily:
                assert business_daily[day] == pytest.approx(none_daily[day], abs=1e-9)

    def test_focus_and_cur_totals_match(self, business_run: Any) -> None:
        """FOCUS's net totals equal CUR 2.0's cash and net-cash totals."""
        cur_gross = sum(
            float(row["line_item_unblended_cost"] or 0.0) for row in business_run.cur_rows
        )
        cur_net = sum(
            float(
                row["line_item_net_unblended_cost"]
                if row["line_item_net_unblended_cost"] is not None
                else row["line_item_unblended_cost"]
            )
            for row in business_run.cur_rows
        )
        focus_billed = sum(float(row["BilledCost"]) for row in business_run.focus_rows)
        focus_effective = sum(float(row["EffectiveCost"]) for row in business_run.focus_rows)

        assert focus_billed == pytest.approx(cur_gross, abs=1e-6)
        assert focus_effective == pytest.approx(cur_net, abs=1e-6)

    def test_ground_truth_deltas_integrate_to_the_checkpoints(self, business_run: Any) -> None:
        """Per-event ``cost_delta`` records sum to every hourly checkpoint."""
        errors = _reconciliation_errors(business_run.ground_truth)
        assert errors == [], "\n".join(errors[:10])

    def test_ground_truth_and_cur_agree_in_total(self, business_run: Any) -> None:
        """The checkpoint rate for hour H is what CUR bills for [H, H+1)."""
        cur_total = sum(
            float(row["line_item_unblended_cost"] or 0.0) for row in business_run.cur_rows
        )
        checkpoint_total = sum(
            float(record["total_expected_cost"])
            for record in business_run.ground_truth
            if record.get("event_type") == "hourly_checkpoint"
        )
        assert checkpoint_total == pytest.approx(cur_total, abs=1e-6)

    def test_manifest_expected_cost_changes_are_cadence_independent(
        self, business_run: Any, omitted_run: Any
    ) -> None:
        business_manifest = json.loads(
            (business_run.output / "manifest.json").read_text(encoding="utf-8")
        )
        omitted_manifest = json.loads(
            (omitted_run.output / "manifest.json").read_text(encoding="utf-8")
        )
        assert (
            business_manifest["expected_cost_changes"] == omitted_manifest["expected_cost_changes"]
        )
        assert business_manifest["demand"]["enabled"] is True
        assert business_manifest["demand"]["cadence"]["profile"] == "business"
        assert omitted_manifest["demand"] == {
            "enabled": True,
            "cadence": {
                "profile": "business",
                "timezone": "America/New_York",
                "hours": "09:00-18:00",
                "ramp_hours": 2.0,
            },
        }

    def test_omitted_demand_block_records_the_default_business_cadence(
        self, omitted_run: Any
    ) -> None:
        """A scenario with no ``demand`` block runs the new default business cadence."""
        manifest = json.loads((omitted_run.output / "manifest.json").read_text(encoding="utf-8"))
        assert manifest["demand"] == {
            "enabled": True,
            "cadence": {
                "profile": "business",
                "timezone": "America/New_York",
                "hours": "09:00-18:00",
                "ramp_hours": 2.0,
            },
        }

    def test_explicit_default_output_matches_omitting_the_block(
        self, explicit_default_run: Any, omitted_run: Any
    ) -> None:
        """Spelling out ``enabled: true`` is byte-identical to having no ``demand`` block."""
        assert _normalized_output_tree(explicit_default_run.output) == _normalized_output_tree(
            omitted_run.output
        )

    def test_explicit_none_differs_from_the_default_business_run(
        self, explicit_none_run: Any, omitted_run: Any
    ) -> None:
        """``profile: none`` no longer matches the default; it is the explicit old curve."""
        assert _normalized_output_tree(explicit_none_run.output) != _normalized_output_tree(
            omitted_run.output
        )

    def test_business_repeated_runs_are_byte_identical(
        self, business_run: Any, tmp_path: Path
    ) -> None:
        again = _run_scenario(tmp_path, _BUSINESS_SCENARIO_YAML)
        assert _normalized_output_tree(again.output) == _normalized_output_tree(business_run.output)


class TestPerTypeCadenceOverride:
    """An override can opt a service out of the business cadence."""

    def test_type_with_cadence_none_keeps_the_three_block_splits(self, tmp_path: Path) -> None:
        yaml_text = f"""\
scenario_name: cadence-override
company: Test Corp
seed: {SEED}
simulation:
  start_date: "2024-01-01T00:00:00"
  duration_hours: 48
  accounts:
    - id: "123456789012"
      name: Production
      regions: [us-east-1]
demand:
  cadence:
    profile: business
    timezone: UTC
    hours: "09:00-18:00"
    ramp_hours: 2
  overrides:
    kms:
      cadence: none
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
    action: create_kms_keys
    count: 1
    monthly_requests: 100000
"""
        run = _run_scenario(tmp_path, yaml_text)
        counts = _billable_interval_counts(run.director)
        lambda_id = _resource_id(run.director.world, "lambda")
        kms_id = _resource_id(run.director.world, "kms")
        # One interval before demand first applies, then three UTC blocks on each of two days.
        assert counts[kms_id] == 1 + 3 * 2
        assert counts[lambda_id] > counts[kms_id]


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _run_cli(scenario_path: Path, output_root: Path, *extra: str) -> Path:
    """Run the CLI and assert success, returning the single run directory."""
    arguments = ["--scenario", str(scenario_path), "--output", str(output_root), "--no-progress"]
    assert main(["run", *arguments, *extra]) == 0
    (run_dir,) = [path for path in output_root.iterdir() if path.is_dir()]
    return run_dir


def _manifest(run_dir: Path) -> dict[str, Any]:
    return json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))


class TestCadenceCLI:
    """``--cadence`` overrides the scenario, enables demand and is recorded."""

    def test_business_flag_sets_profile_and_enables_demand(self, tmp_path: Path) -> None:
        scenario = tmp_path / "disabled.yaml"
        scenario.write_text(
            f"""\
scenario_name: cadence-cli
company: Test Corp
seed: {SEED}
simulation:
  start_date: "2024-01-01T00:00:00"
  duration_hours: 24
  accounts:
    - id: "123456789012"
      name: Production
      regions: [us-east-1]
demand:
  enabled: false
scripted_events: []
""",
            encoding="utf-8",
        )
        run_dir = _run_cli(scenario, tmp_path / "out", "--cadence", "business")
        manifest = _manifest(run_dir)
        assert manifest["demand"] == {
            "enabled": True,
            "cadence": {
                "profile": "business",
                "timezone": "America/New_York",
                "hours": "09:00-18:00",
                "ramp_hours": 2.0,
            },
        }

    def test_none_flag_overrides_a_business_scenario(self, tmp_path: Path) -> None:
        scenario = tmp_path / "business.yaml"
        scenario.write_text(
            """\
scenario_name: cadence-cli-none
company: Test Corp
seed: 42
simulation:
  start_date: "2024-01-01T00:00:00"
  duration_hours: 24
  accounts:
    - id: "123456789012"
      name: Production
      regions: [us-east-1]
demand:
  cadence:
    profile: business
scripted_events: []
""",
            encoding="utf-8",
        )
        default_run = _run_cli(scenario, tmp_path / "default")
        assert _manifest(default_run)["demand"]["cadence"]["profile"] == "business"

        overridden = _run_cli(scenario, tmp_path / "overridden", "--cadence", "none")
        manifest = _manifest(overridden)
        assert manifest["demand"]["enabled"] is True
        assert manifest["demand"]["cadence"]["profile"] == "none"

    def test_expected_cost_changes_and_anomaly_metadata_ignore_cadence(
        self, tmp_path: Path
    ) -> None:
        scenario = tmp_path / "anomaly.yaml"
        scenario.write_text(
            f"""\
scenario_name: cadence-anomaly
company: Test Corp
seed: {SEED}
simulation:
  start_date: "2024-01-01T00:00:00"
  duration_hours: 24
  accounts:
    - id: "123456789012"
      name: Production
      regions: [us-east-1]
scripted_events:
  - hour: 0
    action: create_functions
    count: 1
    runtime: python3.12
    memory_mb: 256
    timeout_seconds: 30
    avg_duration_ms: 100
    invocations_per_hour: 2000
anomalies:
  - name: test-anomaly
    day: 0
    hour: 12
    description: "An unexpected instance launch"
    severity: high
    events:
      - action: launch_instances
        count: 1
        instance_type: m5.large
    expected_detection:
      cost_delta_per_hour: 0.096
      explanation: "One m5.large launched outside a scripted change"
      affected_service: ec2
""",
            encoding="utf-8",
        )
        business = _run_cli(scenario, tmp_path / "business", "--cadence", "business")
        none = _run_cli(scenario, tmp_path / "none", "--cadence", "none")

        business_manifest = _manifest(business)
        none_manifest = _manifest(none)
        assert business_manifest["expected_cost_changes"] == none_manifest["expected_cost_changes"]
        assert business_manifest["demand"]["cadence"]["profile"] == "business"
        assert none_manifest["demand"]["cadence"]["profile"] == "none"

        business_anomalies = business / "ground_truth" / "anomalies.json"
        none_anomalies = none / "ground_truth" / "anomalies.json"
        assert business_anomalies.is_file()
        assert business_anomalies.read_bytes() == none_anomalies.read_bytes()
