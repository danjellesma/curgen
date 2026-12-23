"""EC2 Spot instances: scenario validation, pricing, CUR/FOCUS/ground truth.

Spot pricing is declared by the scenario (`spot:` block) because CURGen has no
published Spot price source. These tests cover the declaration and its
validation, the on-demand rate with OS/tenancy premium times the declared
discount, deterministic daily variation, the interval-ledger split, CUR 2.0
`SpotUsage` rows (public on-demand columns kept at on-demand), FOCUS
`PricingCategory="Dynamic"`, ground-truth `spot_price`/`interrupted`/
`purchase_option` records, commitment ineligibility and coverage behavior,
EDP discounts, split cost allocation, daily aggregation and `--jobs`, a month
boundary, and that an on-demand scenario stays unchanged.
"""

from __future__ import annotations

import json
import re
import textwrap
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from curgen.adjustments import resolve_adjustments
from curgen.billing_interval import BillingInterval, extract_billing_key
from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.discounts import resolve_discount
from curgen.expansion import get_interval_cur_metadata, get_interval_line_items
from curgen.focus_files import focus_parquet_files, read_focus_table
from curgen.line_item_descriptions import describe_usage
from curgen.marketplace import resolve_marketplace_subscriptions
from curgen.models import EC2Resource, ResourceState
from curgen.observers.cur2 import CUR2Observer
from curgen.observers.focus import FocusObserver
from curgen.observers.ground_truth import GroundTruthObserver
from curgen.patterns import compile_patterns
from curgen.pricing import PricingLoader
from curgen.scenario import (
    BaselineResource,
    PatternAction,
    ScenarioConfig,
    ScenarioValidationError,
    ScriptedEvent,
    load_scenario,
)
from curgen.selector import select_resources
from curgen.spot import SpotConfig
from curgen.support import resolve_support
from curgen.world import WorldState

from .test_ground_truth_reconciliation import _reconciliation_errors

ACCOUNT = "123456789012"
REGION = "us-east-1"
START = datetime(2024, 1, 1, tzinfo=UTC)
M5_RATE = Decimal("0.096")


def _base_raw(
    *,
    spot: dict[str, Any] | None = None,
    events: list[dict[str, Any]] | None = None,
    baseline: list[dict[str, Any]] | None = None,
    commitments: list[dict[str, Any]] | None = None,
    duration_hours: int = 24,
    start_date: str = "2024-01-01T00:00:00",
    region: str = REGION,
    seed: int = 42,
    discount: dict[str, Any] | None = None,
    split_cost_allocation: bool = False,
    aggregation_enabled: bool = False,
    hourly_window_days: int = 7,
    patterns: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    raw: dict[str, Any] = {
        "scenario_name": "ec2-spot",
        "company": "Test Corp",
        "seed": seed,
        "simulation": {
            "start_date": start_date,
            "duration_hours": duration_hours,
            "accounts": [{"id": ACCOUNT, "name": "Production", "regions": [region]}],
        },
        "scripted_events": events or [],
        "commitments": commitments or [],
    }
    if spot is not None:
        raw["spot"] = spot
    if baseline is not None:
        raw["baseline"] = {"resources": baseline}
    if discount is not None:
        raw["discount"] = discount
    if patterns is not None:
        raw["patterns"] = patterns
    if split_cost_allocation or aggregation_enabled:
        output: dict[str, Any] = {}
        if split_cost_allocation:
            output["split_cost_allocation"] = True
        if aggregation_enabled:
            output["cur"] = {
                "aggregation_enabled": True,
                "hourly_window_days": hourly_window_days,
            }
        raw["output"] = output
    return raw


def _scenario(**kwargs: Any) -> ScenarioConfig:
    return ScenarioConfig.model_validate(_base_raw(**kwargs))


def _run(
    tmp_path: Path,
    scenario: ScenarioConfig,
    *,
    jobs: int | None = None,
    focus: bool = True,
    ground_truth: bool = True,
    name: str = "run",
) -> Path:
    output_dir = tmp_path / name
    output_dir.mkdir(parents=True, exist_ok=True)
    director = FluxDirector(scenario=scenario, output_dir=output_dir)
    director.add_observer(
        CUR2Observer(
            output_dir=output_dir,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
            interval_ledger=director.interval_ledger,
            scenario=scenario,
            commitment_ledger=director.commitment_ledger,
            jobs=jobs,
        )
    )
    if focus:
        director.add_observer(
            FocusObserver(
                output_dir=output_dir,
                world_state=director.world,
                pricing_loader=director.pricing_loader,
                interval_ledger=director.interval_ledger,
                scenario=scenario,
                commitment_ledger=director.commitment_ledger,
                jobs=jobs,
            )
        )
    if ground_truth:
        director.add_observer(
            GroundTruthObserver(
                output_dir=output_dir,
                world_state=director.world,
                pricing_loader=director.pricing_loader,
                commitment_ledger=director.commitment_ledger,
                marketplace_subscriptions=resolve_marketplace_subscriptions(scenario),
                adjustments=resolve_adjustments(scenario),
                simulation=scenario.simulation,
                discount=resolve_discount(scenario),
                support=resolve_support(scenario),
            )
        )
    director.run()
    return output_dir


def _cur_rows(output_dir: Path) -> list[dict[str, Any]]:
    return read_cur2_table(output_dir).to_pylist()


def _focus_rows(output_dir: Path) -> list[dict[str, Any]]:
    return read_focus_table(output_dir).to_pylist()


def _gt_records(output_dir: Path) -> list[dict[str, Any]]:
    return [
        json.loads(line)
        for path in sorted((output_dir / "ground_truth").glob("*.jsonl"))
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _spot_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [row for row in rows if "SpotUsage:" in str(row.get("line_item_usage_type", ""))]


def _spot_price(
    config: SpotConfig, seed: int, region: str, instance_type: str, day: date
) -> Decimal:
    return (Decimal("0.096") * config.price_multiplier(seed, region, instance_type, day)).quantize(
        Decimal("0.0000000001")
    )


def _platform_loader(tmp_path: Path, *, base: str = "0.096") -> PricingLoader:
    data: dict[str, Any] = {
        "version": "2.4.0",
        "last_updated": "2026-12-11",
        "services": {
            "ec2": {
                REGION: {"m5.large": {"hourly_price": float(base)}},
                "eu-west-1": {"m5.large": {"hourly_price": 0.1}},
            }
        },
        "platform_premiums": {"ec2": {"Windows": {"Shared": {"m5.large": 0.092}}}},
    }
    path = tmp_path / "aws_pricing.json"
    path.write_text(json.dumps(data))
    return PricingLoader(pricing_file=path)


class TestSpotValidation:
    """Scenario and model validation for the `spot:` block and Spot launches."""

    def _write(self, tmp_path: Path, body: str) -> Path:
        path = tmp_path / "scenario.yaml"
        path.write_text(textwrap.dedent(body))
        return path

    def test_spot_launch_without_spot_block_is_a_load_error(self, tmp_path: Path) -> None:
        path = self._write(
            tmp_path,
            """
            company: Test Corp
            seed: 42
            simulation:
              start_date: "2024-01-01T00:00:00"
              duration_hours: 24
              accounts: [{id: "123456789012", name: prod, regions: [us-east-1]}]
            scripted_events:
              - {hour: 0, action: launch_instances, count: 1, instance_type: m5.large,
                 purchase_option: spot}
            """,
        )
        with pytest.raises(ScenarioValidationError, match="top-level spot block"):
            load_scenario(str(path))

    def test_spot_baseline_without_spot_block_is_a_load_error(self) -> None:
        with pytest.raises(ValidationError, match="top-level spot block"):
            _scenario(
                baseline=[
                    {
                        "service": "ec2",
                        "count": 1,
                        "instance_type": "m5.large",
                        "purchase_option": "spot",
                    }
                ]
            )

    def test_spot_pattern_without_spot_block_is_a_load_error(self) -> None:
        with pytest.raises(ValidationError, match="top-level spot block"):
            _scenario(
                patterns=[
                    {
                        "name": "spot-window",
                        "schedule": "daily 00:00",
                        "actions_on_start": [
                            {
                                "action": "launch_instances",
                                "count": 1,
                                "instance_type": "m5.large",
                                "purchase_option": "spot",
                            }
                        ],
                    }
                ]
            )

    def test_discount_percent_is_required_and_bounded(self) -> None:
        with pytest.raises(ValidationError):
            SpotConfig.model_validate({})
        with pytest.raises(ValidationError):
            SpotConfig(discount_percent=0)
        with pytest.raises(ValidationError):
            SpotConfig(discount_percent=100)
        assert SpotConfig(discount_percent=65).discount_percent == 65

    def test_instance_type_overrides_are_bounded(self) -> None:
        with pytest.raises(ValidationError):
            SpotConfig(discount_percent=60, instance_types={"m5.large": 0})
        with pytest.raises(ValidationError):
            SpotConfig(discount_percent=60, instance_types={"m5.large": 100})
        with pytest.raises(ValidationError):
            SpotConfig(discount_percent=60, instance_types={" ": 50})
        config = SpotConfig(discount_percent=60, instance_types={"m5.large": 70})
        assert config.discount_fraction("m5.large") == Decimal("0.7")
        assert config.discount_fraction("m5.xlarge") == Decimal("0.6")

    def test_price_variation_percent_is_bounded(self) -> None:
        with pytest.raises(ValidationError):
            SpotConfig(discount_percent=60, price_variation_percent=-1)
        with pytest.raises(ValidationError):
            SpotConfig(discount_percent=60, price_variation_percent=50.1)
        assert (
            SpotConfig(discount_percent=60, price_variation_percent=50).price_variation_percent
            == 50
        )

    def test_unknown_spot_key_is_an_error(self) -> None:
        with pytest.raises(ValidationError):
            ScenarioConfig.model_validate(
                _base_raw(spot={"discount_percent": 65, "unknown_key": 1})
            )

    @pytest.mark.parametrize("tenancy", ["Dedicated", "Host"])
    def test_spot_with_dedicated_or_host_tenancy_is_rejected(self, tenancy: str) -> None:
        with pytest.raises(ValidationError, match="Shared tenancy"):
            ScriptedEvent(
                hour=0,
                action="launch_instances",
                purchase_option="spot",
                tenancy=tenancy,
            )
        with pytest.raises(ValidationError, match="Shared tenancy"):
            BaselineResource(
                service="ec2",
                instance_type="m5.large",
                purchase_option="spot",
                tenancy=tenancy,
            )
        with pytest.raises(ValidationError, match="Shared tenancy"):
            PatternAction(
                action="launch_instances",
                purchase_option="spot",
                tenancy=tenancy,
            )
        with pytest.raises(ValidationError, match="Shared tenancy"):
            _scenario(
                spot={"discount_percent": 65},
                events=[
                    {
                        "hour": 0,
                        "action": "launch_instances",
                        "instance_type": "m5.large",
                        "purchase_option": "spot",
                        "tenancy": tenancy,
                    }
                ],
            )

    def test_invalid_purchase_option_is_rejected(self) -> None:
        with pytest.raises(ValidationError):
            ScriptedEvent(hour=0, action="launch_instances", purchase_option="reserved")

    def test_pattern_action_carries_purchase_option_to_the_event(self) -> None:
        scenario = _scenario(
            spot={"discount_percent": 65},
            patterns=[
                {
                    "name": "spot-pattern",
                    "schedule": "daily 00:00",
                    "actions_on_start": [
                        {
                            "action": "launch_instances",
                            "count": 1,
                            "instance_type": "m5.large",
                            "purchase_option": "spot",
                        }
                    ],
                }
            ],
        )
        action = scenario.patterns[0].actions_on_start[0]
        assert action.purchase_option == "spot"
        events = compile_patterns(
            scenario.patterns, scenario.simulation.start_date, scenario.simulation.duration_hours
        )
        assert events[0].purchase_option == "spot"


class TestSpotRate:
    """The Spot rate is the on-demand rate (with premium) times the multiplier."""

    def test_spot_rate_is_discounted_on_demand_rate(self, tmp_path: Path) -> None:
        loader = _platform_loader(tmp_path)
        config = SpotConfig(discount_percent=65)
        multiplier = config.price_multiplier(42, REGION, "m5.large", date(2024, 1, 1))
        assert multiplier == Decimal("0.3500000000")

        items = loader.price_ec2(
            region=REGION,
            instance_type="m5.large",
            purchase_option="spot",
            spot_price_multiplier=multiplier,
            availability_zone="us-east-1f",
        )
        assert len(items) == 1
        item = items[0]
        assert item.rate == Decimal("0.0336000000")
        assert item.on_demand_rate == Decimal("0.096")
        assert item.public_on_demand_cost == Decimal("0.096")
        assert item.quantity * item.rate == Decimal("0.0336000000")
        assert item.usage_type == "SpotUsage:m5.large"
        assert item.operation == "RunInstances:SV006"
        assert item.unit == "Hrs"
        assert item.meter == "Compute Usage"
        assert item.product_attributes["spot"] == "True"
        assert item.product_attributes["instanceType"] == "m5.large"

    def test_spot_rate_includes_the_platform_premium(self, tmp_path: Path) -> None:
        loader = _platform_loader(tmp_path)
        config = SpotConfig(discount_percent=65)
        multiplier = config.price_multiplier(42, REGION, "m5.large", date(2024, 1, 1))
        item = loader.price_ec2(
            region=REGION,
            instance_type="m5.large",
            operating_system="Windows",
            tenancy="Shared",
            purchase_option="spot",
            spot_price_multiplier=multiplier,
            availability_zone="us-east-1c",
        )[0]
        assert item.on_demand_rate == Decimal("0.188")
        assert item.rate == Decimal("0.0658000000")
        assert item.operation == "RunInstances:0002:SV003"

    def test_instance_type_discount_override(self, tmp_path: Path) -> None:
        loader = _platform_loader(tmp_path)
        config = SpotConfig(discount_percent=65, instance_types={"m5.large": 70})
        multiplier = config.price_multiplier(42, REGION, "m5.large", date(2024, 1, 1))
        assert multiplier == Decimal("0.3000000000")
        item = loader.price_ec2(
            region=REGION,
            instance_type="m5.large",
            purchase_option="spot",
            spot_price_multiplier=multiplier,
            availability_zone="us-east-1a",
        )[0]
        assert item.rate == Decimal("0.0288000000")

    def test_spot_usage_type_carries_region_prefix(self, tmp_path: Path) -> None:
        loader = _platform_loader(tmp_path)
        config = SpotConfig(discount_percent=65)
        multiplier = config.price_multiplier(42, "eu-west-1", "m5.large", date(2024, 1, 1))
        item = loader.price_ec2(
            region="eu-west-1",
            instance_type="m5.large",
            purchase_option="spot",
            spot_price_multiplier=multiplier,
            availability_zone="eu-west-1b",
        )[0]
        assert item.usage_type == "EU-SpotUsage:m5.large"
        assert item.operation == "RunInstances:SV002"
        assert item.on_demand_rate == Decimal("0.1")
        assert item.rate == Decimal("0.0350000000")

    def test_on_demand_price_is_unchanged(self, tmp_path: Path) -> None:
        loader = _platform_loader(tmp_path)
        on_demand = loader.price_ec2(region=REGION, instance_type="m5.large")[0]
        assert on_demand.rate == Decimal("0.096")
        assert on_demand.usage_type == "BoxUsage:m5.large"
        assert on_demand.operation == "RunInstances"
        assert on_demand.public_on_demand_rate is None
        assert "spot" not in on_demand.product_attributes

    def test_spot_multiplier_is_always_below_on_demand(self) -> None:
        config = SpotConfig(discount_percent=1, price_variation_percent=50)
        for offset in range(120):
            day = date(2024, 1, 1) + timedelta(days=offset)
            multiplier = config.price_multiplier(42, REGION, "m5.large", day)
            assert Decimal(0) < multiplier < Decimal(1), (day, multiplier)
            factor = config.daily_factor(42, REGION, "m5.large", day)
            assert Decimal("0.5") <= factor <= Decimal("1.5"), (day, factor)

    def test_wrong_multiplier_or_missing_multiplier_is_rejected(self) -> None:
        loader = PricingLoader()
        with pytest.raises(ValueError, match="spot_price_multiplier"):
            loader.price_ec2(region=REGION, instance_type="m5.large", purchase_option="spot")

    def test_spot_description_strips_the_zone_suffix_for_the_os_name(self) -> None:
        assert (
            describe_usage(
                product_code="AmazonEC2",
                usage_type="USW2-SpotUsage:m5.large",
                operation="RunInstances:0010:SV006",
                pricing_unit="Hrs",
                rate=0.0321,
                region="us-west-2",
                instance_type="m5.large",
            )
            == "$0.0321 per Spot RHEL m5.large Instance Hour"
        )
        assert (
            describe_usage(
                product_code="AmazonEC2",
                usage_type="SpotUsage:m5.large",
                operation="RunInstances:SV002",
                pricing_unit="Hrs",
                rate=0.0336,
                region="us-east-1",
                instance_type="m5.large",
            )
            == "$0.0336 per Spot Linux m5.large Instance Hour"
        )

    def test_expansion_prices_spot_interval_from_its_key(self, tmp_path: Path) -> None:
        loader = _platform_loader(tmp_path)
        interval = BillingInterval(
            resource_id="i-spot",
            resource_type="ec2",
            account_id=ACCOUNT,
            region=REGION,
            start_time=START,
            end_time=START + timedelta(hours=1),
            key=(
                ResourceState.RUNNING,
                ACCOUNT,
                REGION,
                "m5.large",
                "Linux",
                "Shared",
                "spot",
                "0.35",
            ),
            is_billable=True,
            availability_zone="us-east-1b",
        )
        items = get_interval_line_items(interval, loader)
        assert len(items) == 1
        assert items[0].rate == Decimal("0.0336000000")
        assert items[0].public_on_demand_cost == Decimal("0.096")
        assert items[0].operation == "RunInstances:SV002"
        meta = get_interval_cur_metadata(interval, loader)
        assert meta.product_code == "AmazonEC2"
        assert meta.usage_type == "SpotUsage:m5.large"
        assert meta.base_rate == pytest.approx(0.0336)
        assert meta.instance_type == "m5.large"

    def test_billing_key_appends_spot_purchase_and_daily_multiplier(self) -> None:
        on_demand = EC2Resource(
            id="i-on",
            account_id=ACCOUNT,
            region=REGION,
            state=ResourceState.RUNNING,
            created_at=START,
            instance_type="m5.large",
            launch_time=START,
        )
        assert extract_billing_key(on_demand) == (
            ResourceState.RUNNING,
            ACCOUNT,
            REGION,
            "m5.large",
            "Linux",
            "Shared",
        )
        spot = EC2Resource(
            id="i-spot",
            account_id=ACCOUNT,
            region=REGION,
            state=ResourceState.RUNNING,
            created_at=START,
            instance_type="m5.large",
            purchase_option="spot",
            spot_price_multiplier=Decimal("0.35"),
            spot_price_day="2024-01-01",
            launch_time=START,
        )
        assert extract_billing_key(spot) == (
            ResourceState.RUNNING,
            ACCOUNT,
            REGION,
            "m5.large",
            "Linux",
            "Shared",
            "spot",
            "0.35",
        )


class TestDailyVariation:
    """Daily Spot variation is deterministic, bounded, split and random-free."""

    def test_factor_is_a_deterministic_hash_of_seed_region_type_and_date(self) -> None:
        config = SpotConfig(discount_percent=65, price_variation_percent=10)
        day = date(2024, 1, 15)
        first = config.daily_factor(42, REGION, "m5.large", day)
        assert first == config.daily_factor(42, REGION, "m5.large", day)
        assert first != config.daily_factor(43, REGION, "m5.large", day)
        assert first != config.daily_factor(42, "us-west-2", "m5.large", day)
        assert first != config.daily_factor(42, REGION, "m5.xlarge", day)
        assert first != config.daily_factor(42, REGION, "m5.large", day + timedelta(days=1))

    def test_zero_variation_is_flat(self) -> None:
        config = SpotConfig(discount_percent=65)
        day = date(2024, 1, 15)
        assert config.daily_factor(42, REGION, "m5.large", day) == Decimal(1)
        assert config.price_multiplier(42, REGION, "m5.large", day) == Decimal("0.3500000000")

    def test_apply_spot_prices_does_not_touch_world_random_or_other_resources(
        self, tmp_path: Path
    ) -> None:
        scenario = _scenario(spot={"discount_percent": 65, "price_variation_percent": 10})
        director = FluxDirector(scenario=scenario, output_dir=tmp_path)
        spot = EC2Resource(
            id="i-spot",
            account_id=ACCOUNT,
            region=REGION,
            state=ResourceState.RUNNING,
            created_at=START,
            instance_type="m5.large",
            purchase_option="spot",
            spot_price_multiplier=Decimal("0.35"),
            spot_price_day="2024-01-01",
            launch_time=START,
        )
        on_demand = EC2Resource(
            id="i-on-demand",
            account_id=ACCOUNT,
            region=REGION,
            state=ResourceState.RUNNING,
            created_at=START,
            instance_type="m5.large",
            launch_time=START,
        )
        director.world.add_resource(spot)
        director.world.add_resource(on_demand)
        before_state = director.world.random.getstate()
        next_day = datetime(2024, 1, 2, tzinfo=UTC)
        director._apply_spot_prices(next_day)  # noqa: SLF001 - direct unit exercise
        assert director.world.random.getstate() == before_state
        config = scenario.spot
        assert config is not None
        expected = config.price_multiplier(42, REGION, "m5.large", date(2024, 1, 2))
        assert spot.spot_price_multiplier == expected
        assert spot.spot_price_day == "2024-01-02"
        assert on_demand.spot_price_multiplier is None
        assert on_demand.purchase_option == "on_demand"

    def test_daily_rate_splits_interval_and_records_spot_price(self, tmp_path: Path) -> None:
        config = SpotConfig(discount_percent=65, price_variation_percent=10)
        scenario = _scenario(
            spot=config.model_dump(),
            baseline=[
                {
                    "service": "ec2",
                    "count": 1,
                    "instance_type": "m5.large",
                    "purchase_option": "spot",
                }
            ],
            duration_hours=72,
        )
        output = _run(tmp_path, scenario)
        rows = _spot_rows(_cur_rows(output))
        assert rows
        by_day: dict[date, set[float]] = {}
        for row in rows:
            day = row["line_item_usage_start_date"].replace(tzinfo=UTC).date()
            by_day.setdefault(day, set()).add(float(row["line_item_unblended_cost"]))
        assert len(by_day) == 3
        for day, costs in by_day.items():
            assert len(costs) == 1, (day, costs)
            expected = float(_spot_price(config, 42, REGION, "m5.large", day))
            assert next(iter(costs)) == pytest.approx(expected, abs=1e-12)

        records = _gt_records(output)
        spot_records = [r for r in records if r.get("cause") == "spot_price"]
        assert len(spot_records) == 2
        for record in spot_records:
            assert record["event_type"] == "state_change"
            assert record["purchase_option"] == "spot"
            assert "interrupted" not in record
            assert record["previous_state"] == record["new_state"] == "running"
        assert {r["timestamp"] for r in spot_records} == {
            "2024-01-02T00:00:00",
            "2024-01-03T00:00:00",
        }
        for record in spot_records:
            day = datetime.fromisoformat(str(record["timestamp"])).date()
            previous_day = day - timedelta(days=1)
            expected_delta = float(
                _spot_price(config, 42, REGION, "m5.large", day)
                - _spot_price(config, 42, REGION, "m5.large", previous_day)
            )
            assert float(record["cost_delta"]) == pytest.approx(expected_delta, abs=1e-9)
        assert _reconciliation_errors(records) == []

    def test_no_variation_produces_no_daily_repricing(self, tmp_path: Path) -> None:
        scenario = _scenario(
            spot={"discount_percent": 65},
            baseline=[
                {
                    "service": "ec2",
                    "count": 1,
                    "instance_type": "m5.large",
                    "purchase_option": "spot",
                }
            ],
            duration_hours=48,
        )
        output = _run(tmp_path, scenario)
        rows = _spot_rows(_cur_rows(output))
        assert rows
        assert {row["line_item_unblended_rate"] for row in rows} == {"0.0336000000"}
        assert not [r for r in _gt_records(output) if r.get("cause") == "spot_price"]


class TestInterruption:
    """`interrupt_spot_instances` terminates only running Spot instances."""

    def test_interrupt_terminates_spot_and_refuses_on_demand(self, tmp_path: Path) -> None:
        spot_config = {"discount_percent": 65}
        scenario = _scenario(
            spot=spot_config,
            events=[
                {
                    "hour": 0,
                    "action": "launch_instances",
                    "count": 1,
                    "instance_type": "m5.large",
                    "tags": {"role": "mixed"},
                },
                {
                    "hour": 0,
                    "action": "launch_instances",
                    "count": 1,
                    "instance_type": "m5.large",
                    "purchase_option": "spot",
                    "tags": {"role": "mixed"},
                },
                {
                    "hour": 6,
                    "action": "interrupt_spot_instances",
                    "count": 2,
                    "selector": "tag:role=mixed",
                },
            ],
            duration_hours=12,
        )
        output = _run(tmp_path, scenario, focus=False)
        rows = _cur_rows(output)
        spot_resource_ids = {row["line_item_resource_id"] for row in _spot_rows(rows)}
        on_demand_ids = {
            row["line_item_resource_id"]
            for row in rows
            if row["line_item_usage_type"] == "BoxUsage:m5.large"
        }
        assert len(spot_resource_ids) == 1 and spot_resource_ids.isdisjoint(on_demand_ids)

        records = _gt_records(output)
        # The interruption event selected both instances: the Spot one was
        # terminated, the on-demand one was refused.
        director_refusals = json.loads((output / "manifest.json").read_text())["diagnostics"][
            "refused_actions"
        ]
        assert len(director_refusals) == 1
        assert director_refusals[0]["action"] == "interrupt_spot_instances"
        assert director_refusals[0]["resource_id"] in on_demand_ids

        interrupted = [r for r in records if r.get("interrupted") is True]
        assert interrupted
        assert {r["resource_id"] for r in interrupted} == spot_resource_ids
        for record in interrupted:
            assert record["purchase_option"] == "spot"
        spot_records = [
            r
            for r in records
            if r.get("event_type") == "state_change" and r.get("resource_id") in spot_resource_ids
        ]
        assert spot_records
        assert all(r.get("purchase_option") == "spot" for r in spot_records)
        on_demand_records = [
            r
            for r in records
            if r.get("event_type") == "state_change" and r.get("resource_id") in on_demand_ids
        ]
        assert on_demand_records
        assert all("purchase_option" not in r and "interrupted" not in r for r in on_demand_records)

        # No partial-hour billing: the interruption at hour 6 closes the
        # interval at 06:00, so no spot row starts at or after that boundary
        # and the cost delta removes one whole hourly rate.
        boundary = START + timedelta(hours=6)
        spot_hours = [
            row["line_item_usage_start_date"].replace(tzinfo=UTC)
            for row in _spot_rows(rows)
            if row["line_item_resource_id"] in spot_resource_ids
        ]
        assert spot_hours
        assert all(hour < boundary for hour in spot_hours)
        stop_record = next(r for r in spot_records if r["new_state"] == "stopping")
        assert float(stop_record["cost_delta"]) == pytest.approx(
            -float(Decimal("0.0336")), abs=1e-9
        )

    def test_interrupt_can_select_only_spot_instances(self, tmp_path: Path) -> None:
        scenario = _scenario(
            spot={"discount_percent": 65},
            baseline=[
                {"service": "ec2", "count": 1, "instance_type": "m5.large"},
                {
                    "service": "ec2",
                    "count": 1,
                    "instance_type": "m5.large",
                    "purchase_option": "spot",
                },
            ],
            events=[
                {
                    "hour": 2,
                    "action": "interrupt_spot_instances",
                    "count": 1,
                    "selector": "purchase_option=spot",
                }
            ],
            duration_hours=4,
        )
        output = _run(tmp_path, scenario, focus=False)
        refusals = json.loads((output / "manifest.json").read_text())["diagnostics"][
            "refused_actions"
        ]
        assert refusals == []
        assert [r for r in _gt_records(output) if r.get("interrupted") is True]

    def test_interrupt_refuses_a_stopped_spot_instance(self, tmp_path: Path) -> None:
        scenario = _scenario(
            spot={"discount_percent": 65},
            baseline=[
                {
                    "service": "ec2",
                    "count": 1,
                    "instance_type": "m5.large",
                    "purchase_option": "spot",
                    "state": "stopped",
                }
            ],
            events=[
                {"hour": 1, "action": "interrupt_spot_instances", "count": 1, "selector": "all"}
            ],
            duration_hours=3,
        )
        output = _run(tmp_path, scenario, focus=False)
        refusals = json.loads((output / "manifest.json").read_text())["diagnostics"][
            "refused_actions"
        ]
        assert len(refusals) == 1
        assert refusals[0]["action"] == "interrupt_spot_instances"
        assert not [r for r in _gt_records(output) if r.get("interrupted") is True]

    def test_normal_termination_of_spot_is_not_interrupted(self, tmp_path: Path) -> None:
        scenario = _scenario(
            spot={"discount_percent": 65},
            baseline=[
                {
                    "service": "ec2",
                    "count": 1,
                    "instance_type": "m5.large",
                    "purchase_option": "spot",
                }
            ],
            events=[{"hour": 2, "action": "terminate_instances", "count": 1, "selector": "all"}],
            duration_hours=4,
        )
        output = _run(tmp_path, scenario, focus=False)
        spot_records = [
            r
            for r in _gt_records(output)
            if r.get("event_type") == "state_change" and r.get("resource_id", "").startswith("i-")
        ]
        assert spot_records
        assert all(r.get("purchase_option") == "spot" for r in spot_records)
        assert all("interrupted" not in r for r in spot_records)

    def test_action_target_type_is_ec2(self) -> None:
        world = WorldState(seed=42)
        on_demand = EC2Resource(
            id="i-on",
            account_id=ACCOUNT,
            region=REGION,
            state=ResourceState.RUNNING,
            created_at=START,
            instance_type="m5.large",
            launch_time=START,
        )
        spot = EC2Resource(
            id="i-spot",
            account_id=ACCOUNT,
            region=REGION,
            state=ResourceState.RUNNING,
            created_at=START,
            instance_type="m5.large",
            purchase_option="spot",
            spot_price_multiplier=Decimal("0.35"),
            spot_price_day="2024-01-01",
            launch_time=START,
        )
        world.add_resource(on_demand)
        world.add_resource(spot)
        selected = select_resources(world, "all", 5, EC2Resource)
        assert {r.id for r in selected} == {"i-on", "i-spot"}
        assert [r.id for r in select_resources(world, "purchase_option=spot", 5)] == ["i-spot"]
        assert [r.id for r in select_resources(world, "purchase_option=on_demand", 5)] == ["i-on"]


class TestCurFocusGroundTruthAgreement:
    """The three outputs use the same Spot rate and agree on totals."""

    def _scenario(self) -> ScenarioConfig:
        return _scenario(
            spot={"discount_percent": 65, "price_variation_percent": 10},
            baseline=[
                {
                    "service": "ec2",
                    "count": 2,
                    "instance_type": "m5.large",
                    "purchase_option": "spot",
                    "tags": {"role": "spot"},
                },
                {
                    "service": "ec2",
                    "count": 1,
                    "instance_type": "m5.large",
                    "tags": {"role": "on-demand"},
                },
            ],
            duration_hours=48,
        )

    def test_cur_focus_and_ground_truth_totals_agree(self, tmp_path: Path) -> None:
        scenario = self._scenario()
        output = _run(tmp_path, scenario)
        cur_rows = _cur_rows(output)
        focus_rows = _focus_rows(output)
        records = _gt_records(output)

        cur_total = sum(float(row["line_item_unblended_cost"]) for row in cur_rows)
        focus_billed = sum(Decimal(str(row["BilledCost"])) for row in focus_rows)
        focus_effective = sum(Decimal(str(row["EffectiveCost"])) for row in focus_rows)
        focus_list = sum(Decimal(str(row["ListCost"])) for row in focus_rows)
        focus_contracted = sum(Decimal(str(row["ContractedCost"])) for row in focus_rows)
        gt_total = sum(
            float(record["total_expected_cost"])
            for record in records
            if record.get("event_type") == "hourly_checkpoint"
        )
        assert focus_billed == pytest.approx(Decimal(str(cur_total)), abs=Decimal("1e-6"))
        assert focus_effective == pytest.approx(Decimal(str(cur_total)), abs=Decimal("1e-6"))
        assert focus_list == pytest.approx(Decimal(str(cur_total)), abs=Decimal("1e-6"))
        assert focus_contracted == pytest.approx(Decimal(str(cur_total)), abs=Decimal("1e-6"))
        assert gt_total == pytest.approx(cur_total, abs=1e-6)
        assert _reconciliation_errors(records) == []

        assert scenario.spot is not None
        config = scenario.spot
        spot_cur = _spot_rows(cur_rows)
        assert spot_cur
        assert len(spot_cur) == 2 * 48
        expected_rates_by_day = {
            day: _spot_price(config, 42, REGION, "m5.large", day)
            for day in (date(2024, 1, 1), date(2024, 1, 2))
        }
        for row in spot_cur:
            day = row["line_item_usage_start_date"].replace(tzinfo=UTC).date()
            expected_rate = expected_rates_by_day[day]
            assert float(row["line_item_unblended_rate"]) == pytest.approx(
                float(expected_rate), abs=1e-12
            )
            assert float(row["line_item_unblended_cost"]) == pytest.approx(
                float(expected_rate), abs=1e-12
            )
            assert row["pricing_public_on_demand_rate"] == "0.0960000000"
            assert float(row["pricing_public_on_demand_cost"]) == pytest.approx(0.096)
            assert row["line_item_usage_type"] == "SpotUsage:m5.large"
            assert re.fullmatch(r"RunInstances:SV\d{3}", str(row["line_item_operation"]))
            assert row["line_item_line_item_type"] == "Usage"
            assert row["pricing_term"] == "On-Demand"
            assert row["pricing_purchase_option"] is None
            product_keys = {key for key, _ in (row["product"] or [])}
            assert "marketoption" not in product_keys
            assert "purchaseOption" not in product_keys
            description = str(row["line_item_line_item_description"])
            assert description.startswith("$")
            assert description.endswith(" per Spot Linux m5.large Instance Hour")

        spot_focus = [
            row
            for row in focus_rows
            if json.loads(str(row["SkuPriceDetails"])).get("x_Spot") == "True"
        ]
        assert len(spot_focus) == 2 * 48
        for row in spot_focus:
            day = row["ChargePeriodStart"].replace(tzinfo=UTC).date()
            expected_rate = expected_rates_by_day[day]
            assert row["PricingCategory"] == "Dynamic"
            assert row["ChargeCategory"] == "Usage"
            assert row["SkuMeter"] == "Compute Usage"
            assert float(row["BilledCost"]) == pytest.approx(float(expected_rate), abs=1e-12)
            assert float(row["ContractedCost"]) == pytest.approx(float(expected_rate), abs=1e-12)
            assert float(row["ListCost"]) == pytest.approx(float(expected_rate), abs=1e-12)
            assert float(row["EffectiveCost"]) == pytest.approx(float(expected_rate), abs=1e-12)
            assert float(row["ContractedUnitPrice"]) == pytest.approx(
                float(expected_rate), abs=1e-12
            )
            assert float(row["ListUnitPrice"]) == pytest.approx(float(expected_rate), abs=1e-12)
            for column in (
                "CommitmentDiscountId",
                "CommitmentDiscountName",
                "CommitmentDiscountType",
                "CommitmentDiscountStatus",
                "CommitmentDiscountCategory",
                "CommitmentDiscountQuantity",
                "CommitmentDiscountUnit",
            ):
                assert row[column] is None, column

    def test_region_prefix_and_zone_derived_operation(self, tmp_path: Path) -> None:
        scenario = _scenario(
            spot={"discount_percent": 65},
            baseline=[
                {
                    "service": "ec2",
                    "count": 1,
                    "instance_type": "m5.large",
                    "purchase_option": "spot",
                    "availability_zone": "eu-west-1b",
                }
            ],
            duration_hours=2,
            region="eu-west-1",
        )
        output = _run(tmp_path, scenario, focus=False)
        spot = _spot_rows(_cur_rows(output))
        assert spot
        row = spot[0]
        assert row["line_item_usage_type"] == "EU-SpotUsage:m5.large"
        assert row["line_item_operation"] == "RunInstances:SV002"
        assert row["line_item_availability_zone"] == "eu-west-1b"
        expected_on_demand = PricingLoader().get_hourly_price("ec2", "eu-west-1", "m5.large")
        assert float(row["pricing_public_on_demand_cost"]) == pytest.approx(expected_on_demand)


class TestCommitmentsCoverage:
    """Spot is never covered, and its cost stays in coverage denominators."""

    def test_spot_is_never_covered_even_with_unused_commitment(self, tmp_path: Path) -> None:
        scenario = _scenario(
            spot={"discount_percent": 65},
            baseline=[
                {
                    "service": "ec2",
                    "count": 1,
                    "instance_type": "m5.large",
                    "purchase_option": "spot",
                },
                {"service": "ec2", "count": 1, "instance_type": "m5.large"},
            ],
            commitments=[
                {
                    "type": "savings_plan",
                    "name": "large-unused-sp",
                    "offering_type": "ComputeSavingsPlans",
                    "hourly_commitment": "0.5",
                    "term": "1yr",
                    "payment_option": "No Upfront",
                    "owner_account_id": ACCOUNT,
                    "discount_rate": "0.2",
                }
            ],
            duration_hours=24,
        )
        output = _run(tmp_path, scenario, focus=False)
        rows = _cur_rows(output)
        spot_rows = _spot_rows(rows)
        assert spot_rows
        assert all(row["line_item_line_item_type"] == "Usage" for row in spot_rows)
        for row in spot_rows:
            assert row["savings_plan_savings_plan_a_r_n"] is None
            assert row["reservation_reservation_a_r_n"] is None

        # The on-demand baseline is covered, with plan commitment still unused.
        assert any(row["line_item_line_item_type"] == "SavingsPlanCoveredUsage" for row in rows)
        assert not any(
            row["line_item_line_item_type"] == "SavingsPlanCoveredUsage"
            and "SpotUsage:" in str(row["line_item_usage_type"])
            for row in rows
        )

        # Per hour: on-demand 0.096 (covered) + spot 0.0336 (uncovered).
        eligible = float(Decimal("0.096") + Decimal("0.0336"))
        checkpoints = [
            record
            for record in _gt_records(output)
            if record.get("event_type") == "hourly_checkpoint"
        ]
        assert checkpoints
        for checkpoint in checkpoints:
            assert float(checkpoint["total_on_demand_cost"]) == pytest.approx(eligible, abs=1e-9)
            expected_coverage = 0.096 / eligible * 100.0
            assert float(checkpoint["sp_coverage_pct"]) == pytest.approx(
                expected_coverage, abs=1e-6
            )
            assert float(checkpoint["sp_utilization_pct"]) < 100.0

        document = json.loads(
            (output / "ground_truth" / "contract_truth.json").read_text(encoding="utf-8")
        )
        period = document["billing_periods"][0]
        assert float(period["eligible_on_demand_cost"]) == pytest.approx(24 * eligible)
        assert float(period["savings_plans"]["covered_on_demand_cost"]) == pytest.approx(24 * 0.096)
        assert float(period["savings_plans"]["coverage_pct"]) == pytest.approx(
            expected_coverage, abs=1e-6
        )
        assert float(period["savings_plans"]["coverage_pct"]) < 100.0
        assert float(period["savings_plans"]["used_usd"]) < float(
            period["savings_plans"]["commitment_usd"]
        )

        # CUR public on-demand cost is higher than contract truth's eligible
        # cost because Spot rows report the on-demand rate in that column.
        cur_eligible = sum(
            float(row["pricing_public_on_demand_cost"])
            for row in rows
            if row["line_item_line_item_type"] in ("Usage", "SavingsPlanCoveredUsage")
        )
        assert cur_eligible > float(period["eligible_on_demand_cost"])
        assert cur_eligible == pytest.approx(24 * float(Decimal("0.096") + Decimal("0.096")))


class TestRiAndSpIneligibility:
    """Even unused Reserved Instances and Savings Plans never cover Spot."""

    def test_unused_ri_and_sp_never_cover_spot(self, tmp_path: Path) -> None:
        scenario = _scenario(
            spot={"discount_percent": 65},
            baseline=[
                {
                    "service": "ec2",
                    "count": 1,
                    "instance_type": "m5.large",
                    "purchase_option": "spot",
                },
                {"service": "ec2", "count": 1, "instance_type": "m5.large"},
            ],
            commitments=[
                {
                    "type": "reserved_instance",
                    "name": "ri-m5",
                    "service": "ec2",
                    "region": REGION,
                    "instance_type": "m5.large",
                    "operating_system": "Linux",
                    "tenancy": "Shared",
                    "count": 1,
                    "term": "1yr",
                    "payment_option": "No Upfront",
                    "owner_account_id": ACCOUNT,
                    "discount_rate": "0.3",
                },
                {
                    "type": "savings_plan",
                    "name": "sp-unused",
                    "offering_type": "ComputeSavingsPlans",
                    "hourly_commitment": "0.5",
                    "term": "1yr",
                    "payment_option": "No Upfront",
                    "owner_account_id": ACCOUNT,
                    "discount_rate": "0.2",
                },
            ],
            duration_hours=4,
        )
        output = _run(tmp_path, scenario, focus=False)
        rows = _cur_rows(output)
        spot_rows = _spot_rows(rows)
        assert spot_rows
        for row in spot_rows:
            assert row["line_item_line_item_type"] == "Usage"
            assert row["reservation_reservation_a_r_n"] is None
            assert row["savings_plan_savings_plan_a_r_n"] is None
        assert any(row["line_item_line_item_type"] == "DiscountedUsage" for row in rows)
        assert not any(
            row["line_item_line_item_type"] != "Usage"
            and "SpotUsage:" in str(row["line_item_usage_type"])
            for row in rows
        )
        # Spot spend is still in the coverage denominator.
        checkpoint = next(
            record
            for record in _gt_records(output)
            if record.get("event_type") == "hourly_checkpoint"
        )
        eligible = float(Decimal("0.096") + Decimal("0.0336"))
        assert float(checkpoint["total_on_demand_cost"]) == pytest.approx(eligible, abs=1e-9)
        assert float(checkpoint["ri_coverage_pct"]) == pytest.approx(
            0.096 / eligible * 100.0, abs=1e-6
        )
        assert float(checkpoint["sp_coverage_pct"]) == pytest.approx(0.0, abs=1e-9)


class TestEdpDiscount:
    """A declared EDP discount applies to Spot as to other EC2 usage."""

    def test_edp_discount_nets_spot_costs_in_cur_and_focus(self, tmp_path: Path) -> None:
        scenario = _scenario(
            spot={"discount_percent": 60},
            baseline=[
                {
                    "service": "ec2",
                    "count": 1,
                    "instance_type": "m5.large",
                    "purchase_option": "spot",
                }
            ],
            discount={"type": "edp", "percent": 10, "services": {"ec2": 20}},
            duration_hours=2,
        )
        output = _run(tmp_path, scenario)
        rows = _cur_rows(output)
        spot_rows = _spot_rows(rows)
        assert spot_rows
        gross = float(Decimal("0.096") * Decimal("0.4"))  # 0.0384
        net = gross * 0.8
        row = spot_rows[0]
        assert float(row["line_item_unblended_cost"]) == pytest.approx(gross)
        assert float(row["line_item_net_unblended_cost"]) == pytest.approx(net)
        assert float(row["discount_total_discount"]) == pytest.approx(gross * -0.2)
        discount_rows = [
            r
            for r in rows
            if r["line_item_line_item_type"] == "EdpDiscount"
            and r["line_item_resource_id"] == row["line_item_resource_id"]
        ]
        assert discount_rows
        assert float(discount_rows[0]["line_item_unblended_cost"]) == pytest.approx(gross * -0.2)
        assert "SpotUsage:" in str(discount_rows[0]["line_item_usage_type"])

        focus_spot = [
            r
            for r in _focus_rows(output)
            if json.loads(str(r["SkuPriceDetails"])).get("x_Spot") == "True"
        ]
        assert focus_spot
        for focus_row in focus_spot:
            assert focus_row["PricingCategory"] == "Dynamic"
            assert float(focus_row["ListCost"]) == pytest.approx(gross)
            assert float(focus_row["ListUnitPrice"]) == pytest.approx(gross)
            assert float(focus_row["BilledCost"]) == pytest.approx(net)
            assert float(focus_row["ContractedCost"]) == pytest.approx(net)
            assert float(focus_row["EffectiveCost"]) == pytest.approx(net)
            assert float(focus_row["ContractedUnitPrice"]) == pytest.approx(net)

        checkpoints = [
            record
            for record in _gt_records(output)
            if record.get("event_type") == "hourly_checkpoint"
        ]
        assert checkpoints
        assert all(
            float(checkpoint["total_expected_cost"]) == pytest.approx(gross, abs=1e-9)
            for checkpoint in checkpoints
        )


class TestSplitCost:
    """Split cost allocation divides the host's Spot cost."""

    def test_split_rows_sum_to_the_host_spot_cost(self, tmp_path: Path) -> None:
        cluster = "kelp-ecs"
        scenario = _scenario(
            spot={"discount_percent": 65},
            baseline=[
                {
                    "service": "ec2",
                    "count": 1,
                    "instance_type": "m5.xlarge",
                    "purchase_option": "spot",
                    "tags": {"team": "platform", "ecs-cluster": cluster},
                }
            ],
            events=[
                {
                    "hour": 0,
                    "action": "create_ecs_clusters",
                    "count": 1,
                    "cluster_name": cluster,
                    "tags": {"team": "platform"},
                },
                {
                    "hour": 0,
                    "action": "create_ecs_services",
                    "count": 1,
                    "cluster_name": cluster,
                    "service_name": "web",
                    "launch_type": "EC2",
                    "desired_size": 4,
                    "cpu": "512",
                    "memory": "1024",
                    "tags": {"team": "platform"},
                },
            ],
            duration_hours=4,
            split_cost_allocation=True,
        )
        output = _run(tmp_path, scenario, focus=False, ground_truth=False)
        rows = _cur_rows(output)
        host_rows = [
            r
            for r in rows
            if "SpotUsage:" in str(r["line_item_usage_type"])
            and r["split_line_item_parent_resource_id"] is None
        ]
        assert host_rows
        expected_rate = float(Decimal("0.192") * Decimal("0.35"))
        for host in host_rows:
            assert float(host["line_item_unblended_cost"]) == pytest.approx(expected_rate)
            assert float(host["pricing_public_on_demand_cost"]) == pytest.approx(0.192)

        split_rows = [
            r
            for r in rows
            if r["line_item_product_code"] == "AmazonECS"
            and r["split_line_item_parent_resource_id"] is not None
        ]
        assert split_rows
        parent_ids = {r["line_item_resource_id"] for r in host_rows}
        assert {r["split_line_item_parent_resource_id"] for r in split_rows} <= parent_ids

        by_hour: dict[tuple[str, datetime], float] = {}
        for r in split_rows:
            key = (
                str(r["split_line_item_parent_resource_id"]),
                r["line_item_usage_start_date"].replace(tzinfo=UTC),
            )
            by_hour[key] = (
                by_hour.get(key, 0.0)
                + float(r["split_line_item_split_cost"])
                + float(r["split_line_item_unused_cost"])
            )
        host_costs = {
            (
                str(r["line_item_resource_id"]),
                r["line_item_usage_start_date"].replace(tzinfo=UTC),
            ): float(r["line_item_unblended_cost"])
            for r in host_rows
        }
        assert set(by_hour) <= set(host_costs)
        for key, total in by_hour.items():
            assert total == pytest.approx(host_costs[key], abs=1e-6)
            assert total < 0.192


class TestAggregationAndJobs:
    """Daily aggregation splits on the daily Spot rate; --jobs is byte-neutral."""

    def test_daily_aggregation_and_jobs_agree(self, tmp_path: Path) -> None:
        base = _scenario(
            spot={"discount_percent": 65, "price_variation_percent": 10},
            baseline=[
                {
                    "service": "ec2",
                    "count": 1,
                    "instance_type": "m5.large",
                    "purchase_option": "spot",
                }
            ],
            duration_hours=48,
        )
        full_one = _run(tmp_path, base, jobs=1, focus=False, ground_truth=False, name="full1")
        full_three = _run(tmp_path, base, jobs=3, focus=False, ground_truth=False, name="full3")
        assert read_cur2_table(full_one).equals(read_cur2_table(full_three))

        scenario = _scenario(
            spot={"discount_percent": 65, "price_variation_percent": 10},
            baseline=[
                {
                    "service": "ec2",
                    "count": 1,
                    "instance_type": "m5.large",
                    "purchase_option": "spot",
                }
            ],
            duration_hours=48,
            aggregation_enabled=True,
            hourly_window_days=1,
        )
        agg_one = _run(tmp_path, scenario, jobs=1, focus=False, ground_truth=False, name="agg1")
        agg_three = _run(tmp_path, scenario, jobs=3, focus=False, ground_truth=False, name="agg3")
        assert read_cur2_table(agg_one).equals(read_cur2_table(agg_three))

        full_rows = _spot_rows(_cur_rows(full_one))
        agg_rows = _spot_rows(_cur_rows(agg_one))
        assert agg_rows
        assert len(agg_rows) < len(full_rows)
        assert sum(float(r["line_item_unblended_cost"]) for r in agg_rows) == pytest.approx(
            sum(float(r["line_item_unblended_cost"]) for r in full_rows), abs=1e-9
        )
        daily = [
            r
            for r in agg_rows
            if r["line_item_usage_start_date"].replace(tzinfo=UTC).date() == date(2024, 1, 1)
        ]
        hourly = [
            r
            for r in agg_rows
            if r["line_item_usage_start_date"].replace(tzinfo=UTC).date() == date(2024, 1, 2)
        ]
        assert len(daily) == 1
        assert daily[0]["line_item_usage_amount"] == pytest.approx(24.0)
        assert len(hourly) == 24
        config = base.spot
        assert config is not None
        day_one_rate = _spot_price(config, 42, REGION, "m5.large", date(2024, 1, 1))
        assert float(daily[0]["line_item_unblended_rate"]) == pytest.approx(
            float(day_one_rate), abs=1e-12
        )
        assert {r["line_item_unblended_rate"] for r in hourly} == {
            f"{_spot_price(config, 42, REGION, 'm5.large', date(2024, 1, 2)):.10f}"
        }


class TestMonthBoundary:
    """Daily Spot repricing splits cleanly across a calendar month boundary."""

    def test_month_boundary(self, tmp_path: Path) -> None:
        config = SpotConfig(discount_percent=65, price_variation_percent=10)
        scenario = _scenario(
            spot=config.model_dump(),
            baseline=[
                {
                    "service": "ec2",
                    "count": 1,
                    "instance_type": "m5.large",
                    "purchase_option": "spot",
                }
            ],
            start_date="2024-01-31T00:00:00",
            duration_hours=48,
        )
        output = _run(tmp_path, scenario)
        cur_files = sorted((output / "cur2" / "data").glob("BILLING_PERIOD=*"))
        assert [p.name for p in cur_files] == [
            "BILLING_PERIOD=2024-01",
            "BILLING_PERIOD=2024-02",
        ]
        focus_files = focus_parquet_files(output)
        assert len(focus_files) == 2
        rows = _spot_rows(_cur_rows(output))
        assert rows
        january = [
            r for r in rows if r["line_item_usage_start_date"].replace(tzinfo=UTC).month == 1
        ]
        february = [
            r for r in rows if r["line_item_usage_start_date"].replace(tzinfo=UTC).month == 2
        ]
        assert len(january) == 24 and len(february) == 24
        assert {r["line_item_unblended_rate"] for r in january} == {
            f"{_spot_price(config, 42, REGION, 'm5.large', date(2024, 1, 31)):.10f}"
        }
        assert {r["line_item_unblended_rate"] for r in february} == {
            f"{_spot_price(config, 42, REGION, 'm5.large', date(2024, 2, 1)):.10f}"
        }
        records = _gt_records(output)
        price_records = [r for r in records if r.get("cause") == "spot_price"]
        assert len(price_records) == 1
        assert price_records[0]["timestamp"] == "2024-02-01T00:00:00"
        assert _reconciliation_errors(records) == []


class TestOnDemandUnchanged:
    """A scenario without Spot usage is unchanged by the Spot feature."""

    def test_unused_spot_block_does_not_change_on_demand_output(self, tmp_path: Path) -> None:
        events = [
            {"hour": 0, "action": "launch_instances", "count": 2, "instance_type": "m5.large"},
            {
                "hour": 6,
                "action": "stop_instances",
                "count": 1,
                "selector": "instance_type=m5.large",
            },
        ]
        plain = _scenario(events=events, duration_hours=12)
        with_block = _scenario(
            events=events,
            duration_hours=12,
            spot={"discount_percent": 65, "price_variation_percent": 10},
        )
        plain_out = _run(tmp_path, plain, name="plain")
        block_out = _run(tmp_path, with_block, name="block")
        assert read_cur2_table(plain_out).equals(read_cur2_table(block_out))
        assert read_focus_table(plain_out).equals(read_focus_table(block_out))
        assert _gt_records(plain_out) == _gt_records(block_out)

        rows = _cur_rows(block_out)
        assert not _spot_rows(rows)
        assert {r["line_item_usage_type"] for r in rows} == {"BoxUsage:m5.large"}
        assert {r["line_item_operation"] for r in rows} == {"RunInstances"}
        for row in rows:
            product_keys = {key for key, _ in (row["product"] or [])}
            assert "spot" not in product_keys
            assert row["pricing_purchase_option"] is None

        records = _gt_records(block_out)
        for record in records:
            assert "purchase_option" not in record
            assert "interrupted" not in record
            assert record.get("cause") != "spot_price"


def test_spot_purchase_option_is_rejected_on_other_actions() -> None:
    with pytest.raises(ValidationError, match="only valid for launch_instances"):
        ScriptedEvent(hour=0, action="create_rds_instances", purchase_option="spot")


def test_changing_a_spot_instance_type_uses_the_new_types_discount(tmp_path: Path) -> None:
    raw = _base_raw(
        spot={"discount_percent": 50, "instance_types": {"m5.large": 70}},
        events=[
            {
                "hour": 0,
                "action": "launch_instances",
                "count": 1,
                "instance_type": "m5.large",
                "purchase_option": "spot",
                "tags": {"role": "spot"},
            },
            {"hour": 2, "action": "stop_instances", "selector": "tag:role=spot"},
            {
                "hour": 4,
                "action": "modify_instance_type",
                "selector": "tag:role=spot",
                "new_instance_type": "r5.large",
            },
            {"hour": 5, "action": "start_instances", "selector": "tag:role=spot"},
        ],
    )
    director = FluxDirector(scenario=ScenarioConfig.model_validate(raw), output_dir=tmp_path)
    director.run()
    assert director.refused_actions == []
    (spot,) = director.world.get_all_resources()
    assert isinstance(spot, EC2Resource)
    assert (spot.instance_type, spot.spot_price_multiplier) == ("r5.large", Decimal("0.5"))
