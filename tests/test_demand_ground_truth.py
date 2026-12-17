"""Guards the ground-truth half of the demand process.

The demand curve mutates metered attributes over time, so a detector author needs
the answer key to separate ordinary demand variation from a real capacity or
configuration change. These tests pin the three pieces of that contract:

- every ``cause: "demand"`` state-change record carries the applied multiplier,
  each attribute's baseline and value, and the resource's hourly list cost at
  baseline attributes versus current attributes;
- ``hourly_checkpoint.demand_variation_cost`` sums the per-resource gap between
  current and baseline list cost, and reconciles hour by hour with the total of
  the same scenario run with ``demand: {enabled: false}``; and
- the field is present and exactly ``0.0`` when demand is disabled or no
  resource has anything to vary (an EC2-only world).

The business cadence is exercised over the same week so the per-hour variation
works when every block boundary is a different hour.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from curgen.director import FluxDirector
from curgen.director.demand import DEMAND_ATTRIBUTES
from curgen.observers.ground_truth import GroundTruthObserver
from curgen.scenario import ScenarioConfig, load_scenario
from tests.test_demand import SEED, WEEK_HOURS, WEEK_START

_HEADER = f"""\
scenario_name: demand-ground-truth-multi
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

_EVENTS = """\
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
    action: create_s3_buckets
    count: 1
  - hour: 0
    action: create_log_groups
    count: 1
    retention_days: 30
    stored_bytes: 107374182400
    ingested_bytes_per_month: 53687091200
  - hour: 0
    action: create_sqs_queues
    count: 1
  - hour: 0
    action: create_load_balancers
    count: 1
    lb_type: application
    scheme: internet-facing
  - hour: 0
    action: create_tables
    count: 1
    billing_mode: PROVISIONED
    rcu: 10
    wcu: 10
    storage_gb: 5.0
  - hour: 0
    action: launch_instances
    count: 1
    instance_type: t3.micro
  # The NAT gateway starts with no processed data; this declares the baseline.
  - hour: 1
    action: update_nat_gateways
    count: 1
    selector: resource_type=natgateway
    data_transfer_gb: 100.0
  # S3 starts empty and reaches its baseline through a tag/update path.
  - hour: 1
    action: update_s3_bucket_storage
    count: 1
    selector: resource_type=s3
    storage_gb: 100
  # Scripted re-basing on an elastic service.
  - hour: 10
    action: update_sqs_queues
    count: 1
    selector: resource_type=sqs
    monthly_requests: 5000000
  # Scripted re-basing on damped capacity.
  - hour: 30
    action: update_table_capacity
    count: 1
    selector: resource_type=dynamodb
    rcu: 50
    wcu: 25
  # Scripted re-basing on an ELB.
  - hour: 50
    action: update_load_balancers
    count: 1
    selector: resource_type=elb
    lcu_hours: 12.5
  # Termination removes the queue's variation from the checkpoint total.
  - hour: 120
    action: delete_sqs_queues
    count: 1
    selector: resource_type=sqs
"""

_MULTI_SCENARIO_YAML = _HEADER + _EVENTS
_FLAT_SCENARIO_YAML = (
    _MULTI_SCENARIO_YAML
    + """\
demand:
  enabled: false
"""
)
_BUSINESS_SCENARIO_YAML = (
    _MULTI_SCENARIO_YAML
    + """\
demand:
  cadence:
    profile: business
"""
)

_EC2_ONLY_YAML = f"""\
scenario_name: demand-ground-truth-ec2-only
company: Test Corp
seed: {SEED}
simulation:
  start_date: "{WEEK_START}"
  duration_hours: 24
  accounts:
    - id: "123456789012"
      name: Production
      regions: [us-east-1]
scripted_events:
  - hour: 0
    action: launch_instances
    count: 2
    instance_type: t3.micro
"""


@dataclass(frozen=True)
class _Run:
    """One completed director run with its ground-truth records loaded."""

    director: FluxDirector
    records: list[dict[str, Any]]


def _run_scenario(base: Path, yaml_text: str) -> _Run:
    base.mkdir(parents=True, exist_ok=True)
    scenario_path = base / "scenario.yaml"
    scenario_path.write_text(yaml_text, encoding="utf-8")
    scenario = load_scenario(str(scenario_path))
    output = base / "run"
    output.mkdir()

    director = FluxDirector(scenario=scenario, output_dir=output, scenario_path=str(scenario_path))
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
    return _Run(director=director, records=records)


def _checkpoints(run: _Run) -> list[dict[str, Any]]:
    return [r for r in run.records if r.get("event_type") == "hourly_checkpoint"]


def _demand_records(run: _Run) -> list[dict[str, Any]]:
    return [
        r
        for r in run.records
        if r.get("event_type") == "state_change" and r.get("cause") == "demand"
    ]


@pytest.fixture(scope="module")
def multi_run(tmp_path_factory: pytest.TempPathFactory) -> _Run:
    return _run_scenario(tmp_path_factory.mktemp("multi-on"), _MULTI_SCENARIO_YAML)


@pytest.fixture(scope="module")
def flat_multi_run(tmp_path_factory: pytest.TempPathFactory) -> _Run:
    return _run_scenario(tmp_path_factory.mktemp("multi-off"), _FLAT_SCENARIO_YAML)


@pytest.fixture(scope="module")
def business_run(tmp_path_factory: pytest.TempPathFactory) -> _Run:
    return _run_scenario(tmp_path_factory.mktemp("multi-business"), _BUSINESS_SCENARIO_YAML)


def _price_record_attributes(
    run: _Run, record: dict[str, Any], attributes: dict[str, float]
) -> float:
    """Independently price one record's attributes through the pricing loader."""
    loader = run.director.pricing_loader
    service = record["resource_type"]
    if service == "lambda":
        items = loader.price_lambda(
            memory_mb=record["memory_mb"],
            region="us-east-1",
            estimated_invocations_per_hour=int(round(attributes["invocations_per_hour"])),
            avg_duration_ms=record["avg_duration_ms"],
        )
    elif service == "natgateway":
        items = loader.price_natgateway(
            data_processed_gb=attributes["data_processed_gb"], region="us-east-1"
        )
    elif service == "s3":
        items = loader.price_s3(
            storage_class="STANDARD",
            storage_gb=attributes["storage_bytes"] / (1024**3),
            region="us-east-1",
        )
    elif service == "cloudwatchlogs":
        items = loader.price_cloudwatchlogs(
            stored_gb=attributes["stored_bytes"] / (1024**3),
            ingested_gb_per_month=attributes["ingested_bytes_per_month"] / (1024**3),
            region="us-east-1",
        )
    elif service == "sqs":
        items = loader.price_sqs(
            fifo_queue=False,
            monthly_requests=int(round(attributes["monthly_requests"])),
            region="us-east-1",
        )
    elif service == "elb":
        items = loader.price_elb(
            lb_type=record["lb_type"],
            lcu_hours=attributes["lcu_hours"],
            region="us-east-1",
        )
    elif service == "dynamodb":
        items = loader.price_dynamodb(
            billing_mode=record["billing_mode"],
            read_capacity_units=int(round(attributes["read_capacity_units"])),
            write_capacity_units=int(round(attributes["write_capacity_units"])),
            storage_gb=5.0,
            region="us-east-1",
        )
    else:  # pragma: no cover - guarded by the scenario under test
        raise AssertionError(f"unexpected demand service {service!r}")
    return sum((float(item.cost) for item in items), 0.0)


class TestDemandRecordShape:
    """`cause: "demand"` records explain the multiplier and both costs."""

    def test_every_demand_record_has_the_demand_object(self, multi_run: _Run) -> None:
        records = _demand_records(multi_run)
        assert records
        for record in records:
            payload = record["demand"]
            assert set(payload) == {
                "factor",
                "attributes",
                "baseline_hourly_cost",
                "hourly_cost",
            }
            assert isinstance(payload["factor"], float)
            assert payload["factor"] > 0
            assert isinstance(payload["baseline_hourly_cost"], float)
            assert isinstance(payload["hourly_cost"], float)
            expected_names = {row.name for row in DEMAND_ATTRIBUTES[record["resource_type"]]}
            assert set(payload["attributes"]) == expected_names
            for name, values in payload["attributes"].items():
                assert set(values) == {"baseline", "value"}, name
                assert isinstance(values["baseline"], float)
                assert isinstance(values["value"], float)
                assert values["baseline"] >= 0
                assert values["value"] >= 0

    def test_costs_are_consistent_with_the_attributes(self, multi_run: _Run) -> None:
        records = _demand_records(multi_run)
        services = {r["resource_type"] for r in records}
        # The scenario exercises elastic, storage and mixed-service resources.
        assert {"lambda", "natgateway", "s3", "cloudwatchlogs", "sqs", "elb"} <= services
        for record in records:
            payload = record["demand"]
            attributes = payload["attributes"]
            baseline_attributes = {name: values["baseline"] for name, values in attributes.items()}
            current_attributes = {name: values["value"] for name, values in attributes.items()}
            expected_baseline = _price_record_attributes(multi_run, record, baseline_attributes)
            expected_current = _price_record_attributes(multi_run, record, current_attributes)
            assert payload["baseline_hourly_cost"] == pytest.approx(
                expected_baseline, rel=1e-12, abs=1e-15
            )
            assert payload["hourly_cost"] == pytest.approx(expected_current, rel=1e-12, abs=1e-15)

    def test_storage_baseline_and_factor(self, multi_run: _Run) -> None:
        s3_records = [r for r in _demand_records(multi_run) if r["resource_type"] == "s3"]
        assert len(s3_records) >= 6  # one per day of growth
        for record in s3_records:
            values = record["demand"]["attributes"]["storage_bytes"]
            baseline = values["baseline"]
            value = values["value"]
            assert baseline == pytest.approx(100 * 1024**3)
            if baseline > 0:
                assert record["demand"]["factor"] == pytest.approx(value / baseline, rel=1e-12)
            # Storage tracks the slow growth trend, not the weekly cycle.
            assert value == pytest.approx(baseline, rel=0.05)

    def test_elastic_factor_matches_the_attribute_ratio(self, multi_run: _Run) -> None:
        lambda_records = [r for r in _demand_records(multi_run) if r["resource_type"] == "lambda"]
        assert len(lambda_records) >= 20
        for record in lambda_records:
            values = record["demand"]["attributes"]["invocations_per_hour"]
            baseline = values["baseline"]
            value = values["value"]
            factor = record["demand"]["factor"]
            # Lambda invocations are rounded to an int, so allow half a unit.
            assert abs(value - baseline * factor) <= 0.5


class TestDemandVariationReconciliation:
    """The checkpoint field equals current total minus the no-demand total."""

    def _assert_reconciles(self, enabled: _Run, disabled: _Run) -> None:
        enabled_cp = _checkpoints(enabled)
        disabled_cp = _checkpoints(disabled)
        assert len(enabled_cp) == len(disabled_cp) == WEEK_HOURS
        assert any(cp["demand_variation_cost"] != 0.0 for cp in enabled_cp)
        for on, off in zip(enabled_cp, disabled_cp, strict=True):
            assert on["hour"] == off["hour"]
            disabled_variation = off["demand_variation_cost"]
            assert disabled_variation == 0.0
            difference = on["total_expected_cost"] - off["total_expected_cost"]
            variation = on["demand_variation_cost"]
            assert math.isclose(variation, difference, rel_tol=1e-6, abs_tol=1e-9), (
                f"hour {on['hour']}: variation {variation:.12g} != "
                f"enabled - disabled {difference:.12g}"
            )
            # The baseline-demand bill is what remains after removing variation.
            assert on["total_expected_cost"] - variation == pytest.approx(
                off["total_expected_cost"], rel=1e-6, abs=1e-9
            )

        cumulative_on = sum(cp["total_expected_cost"] for cp in enabled_cp)
        cumulative_off = sum(cp["total_expected_cost"] for cp in disabled_cp)
        cumulative_variation = sum(cp["demand_variation_cost"] for cp in enabled_cp)
        assert math.isclose(
            cumulative_variation,
            cumulative_on - cumulative_off,
            rel_tol=1e-6,
            abs_tol=1e-9,
        )

    def test_default_cadence_reconciles_with_disabled_run(
        self, multi_run: _Run, flat_multi_run: _Run
    ) -> None:
        self._assert_reconciles(multi_run, flat_multi_run)

    def test_business_cadence_reconciles_with_disabled_run(
        self, business_run: _Run, flat_multi_run: _Run, multi_run: _Run
    ) -> None:
        self._assert_reconciles(business_run, flat_multi_run)
        assert len(_demand_records(business_run)) > len(_demand_records(multi_run))


class TestZeroVariation:
    """No demand means no demand variation, exactly."""

    def test_disabled_demand_has_exactly_zero_variation(self, flat_multi_run: _Run) -> None:
        checkpoints = _checkpoints(flat_multi_run)
        assert checkpoints
        for checkpoint in checkpoints:
            assert "demand_variation_cost" in checkpoint
            assert checkpoint["demand_variation_cost"] == 0.0
        assert _demand_records(flat_multi_run) == []

    def test_ec2_only_world_has_exactly_zero_variation(self, tmp_path: Path) -> None:
        run = _run_scenario(tmp_path / "ec2-only", _EC2_ONLY_YAML)
        checkpoints = _checkpoints(run)
        assert checkpoints
        for checkpoint in checkpoints:
            assert "demand_variation_cost" in checkpoint
            assert checkpoint["demand_variation_cost"] == 0.0
        assert _demand_records(run) == []


def test_on_demand_rebase_adopts_supplied_baselines_without_writing_an_event(
    tmp_path: Path,
) -> None:
    """The rebase hook updates ground-truth baselines immediately and emits no record."""
    scenario = ScenarioConfig.model_validate(
        {
            "seed": SEED,
            "company": "Test Corp",
            "simulation": {
                "start_date": f"{WEEK_START}Z",
                "duration_hours": 24,
                "accounts": [
                    {"id": "123456789012", "name": "Production", "regions": ["us-east-1"]}
                ],
            },
            "scripted_events": [],
        }
    )
    output = tmp_path / "run"
    director = FluxDirector(scenario=scenario, output_dir=output)
    queue_id = director.create_sqs_queue(
        queue_name="queue", account_id="123456789012", region="us-east-1"
    )
    director.env.run(until=director.env.now + 100)
    queue = director.world.get_resource(queue_id)
    assert queue is not None
    queue.monthly_requests = 600
    observer = GroundTruthObserver(
        output_dir=output,
        world_state=director.world,
        pricing_loader=director.pricing_loader,
    )
    observer._demand_attribute_state[queue_id] = {"monthly_requests": (1000.0, 600.0)}
    observer._demand_variation[queue_id] = -1.0

    observer.on_demand_rebase(queue, ("monthly_requests", "not_tracked"))
    assert observer._demand_attribute_state[queue_id] == {"monthly_requests": (600.0, 600.0)}
    assert observer._demand_variation[queue_id] == pytest.approx(0.0)
    assert not (output / "ground_truth").exists()

    # A resource with no tracked demand attributes is a no-op.
    other_id = director.create_sqs_queue(
        queue_name="other", account_id="123456789012", region="us-east-1"
    )
    other = director.world.get_resource(other_id)
    assert other is not None
    observer.on_demand_rebase(other, ("monthly_requests",))
    assert other_id not in observer._demand_attribute_state
    assert other_id not in observer._demand_variation
    assert not (output / "ground_truth").exists()


def test_legacy_two_argument_demand_hook_still_called() -> None:
    """An observer overriding the original ``(resource, timestamp)`` hook keeps working."""
    from curgen.director.core import _accepts_demand_detail
    from curgen.observers.base import Observer

    class Legacy(Observer):
        def on_demand_change(self, resource, timestamp):  # type: ignore[override]
            pass

    class Modern(Observer):
        def on_demand_change(self, resource, timestamp, detail=None):  # type: ignore[override]
            pass

    assert _accepts_demand_detail(Legacy) is False
    assert _accepts_demand_detail(Modern) is True
    assert _accepts_demand_detail(Observer) is True
