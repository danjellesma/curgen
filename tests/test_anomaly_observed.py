"""Tests for the ``observed`` block written into ``ground_truth/anomalies.json``.

Covers the private anomaly metadata attached to compiled scripted events and the
runtime attribution the ground-truth observer records for each declared anomaly.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock

import pyarrow.parquet as pq
import pytest

from curgen import cli
from curgen.cur2_files import cur2_parquet_files
from curgen.director import FluxDirector
from curgen.models import Resource
from curgen.observers.ground_truth import GroundTruthObserver
from curgen.scenario import (
    AnomalyDefinition,
    PatternAction,
    ScenarioConfig,
    load_scenario,
    resolve_payer_account_ids,
)
from curgen.service_names import product_code_for_resource_type

ROOT = Path(__file__).resolve().parent.parent
SCENARIO_PATHS = [
    ROOT / "scenarios" / "archetypes" / "saas_startup.yaml",
    ROOT / "scenarios" / "archetypes" / "mid_size_saas.yaml",
    ROOT / "scenarios" / "presets" / "cost-spike.yaml",
    ROOT / "scenarios" / "teaching" / "commitment_anomalies.yaml",
    ROOT / "scenarios" / "templates" / "anomaly_testbed.yaml",
]

OBSERVED_KEYS = [
    "status",
    "events_scheduled",
    "events_executed",
    "zero_match_events",
    "refused_actions",
    "first_change_at",
    "cost_delta_per_hour",
    "ended_at",
    "resource_ids",
    "product_codes",
    "services",
    "account_ids",
]


@dataclass(frozen=True)
class AnomalyRun:
    """A completed ground-truth-only run and its parsed anomaly output."""

    scenario: ScenarioConfig
    anomalies: list[dict[str, object]]
    checkpoints: dict[int, dict[str, object]]

    def by_name(self, name: str) -> dict[str, object]:
        for anomaly in self.anomalies:
            if anomaly["name"] == name:
                return anomaly
        raise KeyError(name)


def _write_scenario(path: Path, body: str) -> Path:
    path.write_text(body, encoding="utf-8")
    return path


def _run_ground_truth_only(scenario_path: Path, output_dir: Path) -> AnomalyRun:
    """Run a scenario like the CLI does, without rendering CUR or FOCUS."""
    scenario = load_scenario(str(scenario_path))
    director = FluxDirector(
        scenario=scenario,
        output_dir=output_dir,
        scenario_path=str(scenario_path),
    )
    observer = GroundTruthObserver(
        output_dir=output_dir,
        world_state=director.world,
        pricing_loader=director.pricing_loader,
        commitment_ledger=director.commitment_ledger,
        payer_account_ids=resolve_payer_account_ids(scenario.simulation.accounts),
    )
    if scenario.anomalies:
        observer.set_anomaly_definitions(scenario.anomalies)
    director.add_observer(observer)
    director.run()

    anomalies = json.loads((output_dir / "ground_truth" / "anomalies.json").read_text())
    checkpoints: dict[int, dict[str, object]] = {}
    for path in sorted((output_dir / "ground_truth").glob("*.jsonl")):
        for line in path.read_text().splitlines():
            if not line.strip():
                continue
            record = json.loads(line)
            if record.get("event_type") == "hourly_checkpoint":
                checkpoints[int(record["hour"])] = record
    return AnomalyRun(scenario=scenario, anomalies=anomalies, checkpoints=checkpoints)


@pytest.fixture(scope="session")
def anomaly_runs(tmp_path_factory: pytest.TempPathFactory) -> dict[Path, AnomalyRun]:
    """Run every shipped scenario that declares anomalies once per session."""
    runs: dict[Path, AnomalyRun] = {}
    for path in SCENARIO_PATHS:
        output_dir = tmp_path_factory.mktemp(f"anomaly_observed_{path.stem}")
        runs[path] = _run_ground_truth_only(path, output_dir)
    return runs


def _parse_utc(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def _checkpoint_delta_after(run: AnomalyRun, first_change_at: str) -> float:
    """Delta of the first hourly checkpoint at or after an anomaly's first change."""
    moment = _parse_utc(first_change_at)
    candidates = []
    for record in run.checkpoints.values():
        timestamp = datetime.fromisoformat(str(record["timestamp"]))
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=UTC)
        else:
            timestamp = timestamp.astimezone(UTC)
        if timestamp >= moment:
            candidates.append((timestamp, float(record["cost_delta_from_previous_hour"])))
    assert candidates
    return min(candidates)[1]


# ---------------------------------------------------------------------------
# Private anomaly attributes on ScriptedEvent
# ---------------------------------------------------------------------------


def test_private_anomaly_attrs_survive_compile_merge_and_sort(tmp_path: Path) -> None:
    scenario = _write_scenario(
        tmp_path / "private.yaml",
        """\
scenario_name: private
company: Test Corp
seed: 1
simulation:
  start_date: "2024-01-01T00:00:00"
  duration_hours: 24
  accounts:
    - id: "123456789012"
      name: Production
      regions: [us-east-1]
scripted_events:
  - hour: 0
    action: launch_instances
    count: 1
    instance_type: t3.micro
anomalies:
  - name: duplicate
    day: 0
    hour: 2
    description: "First duplicate"
    severity: low
    events:
      - action: launch_instances
        count: 1
        instance_type: t3.micro
  - name: duplicate
    day: 0
    hour: 1
    description: "Second duplicate, earlier"
    severity: low
    events:
      - action: launch_instances
        count: 1
        instance_type: t3.micro
""",
    )
    config = load_scenario(str(scenario))
    assert len(config.scripted_events) == 3
    assert [event.hour for event in config.scripted_events] == [0, 1, 2]
    assert config.scripted_events[0]._anomaly_index is None
    assert config.scripted_events[0]._anomaly_index is None
    assert config.scripted_events[1]._anomaly_index == 1
    assert config.scripted_events[2]._anomaly_index == 0

    for event in config.scripted_events:
        dumped = event.model_dump()
        assert "_anomaly_index" not in dumped
        assert "_anomaly_index" not in dumped
        assert "_anomaly_index" not in event.model_dump_json()


def test_private_anomaly_attrs_survive_cli_override_path(tmp_path: Path) -> None:
    scenario = _write_scenario(
        tmp_path / "override.yaml",
        """\
scenario_name: override
company: Test Corp
seed: 1
simulation:
  start_date: "2024-01-01T00:00:00"
  duration_hours: 72
  accounts:
    - id: "123456789012"
      name: Production
      regions: [us-east-1]
anomalies:
  - name: kept
    day: 0
    hour: 2
    description: "Still inside a one-day run"
    severity: low
    events:
      - action: launch_instances
        count: 1
        instance_type: t3.micro
""",
    )
    config, notes = cli.apply_overrides(str(scenario), days=1, start=None)
    assert notes == []
    assert config.simulation.duration_hours == 24
    assert len(config.scripted_events) == 1
    event = config.scripted_events[0]
    assert event._anomaly_index == 0
    assert "_anomaly_index" not in event.model_dump()


# ---------------------------------------------------------------------------
# Synthetic observed cases
# ---------------------------------------------------------------------------


def test_zero_match_anomaly_is_not_fired(tmp_path: Path) -> None:
    scenario = _write_scenario(
        tmp_path / "zero_match.yaml",
        """\
scenario_name: zero-match
company: Test Corp
seed: 1
simulation:
  start_date: "2024-01-01T00:00:00"
  duration_hours: 6
  accounts:
    - id: "123456789012"
      name: Production
      regions: [us-east-1]
anomalies:
  - name: never_matches
    day: 0
    hour: 1
    description: "Selector matches no resource"
    severity: low
    events:
      - action: terminate_instances
        selector: "instance_type=m5.large"
""",
    )
    run = _run_ground_truth_only(scenario, tmp_path / "out")
    anomaly = run.by_name("never_matches")
    assert list(anomaly["observed"]) == OBSERVED_KEYS
    observed = anomaly["observed"]
    assert observed["status"] == "not_fired"
    assert observed["events_scheduled"] == 1
    assert observed["events_executed"] == 1
    assert observed["zero_match_events"] == 1
    assert observed["refused_actions"] == 0
    assert observed["first_change_at"] is None
    assert observed["cost_delta_per_hour"] is None
    assert observed["ended_at"] is None
    assert observed["resource_ids"] == []
    assert observed["product_codes"] == []
    assert observed["services"] == []
    assert observed["account_ids"] == []


def test_ended_anomaly_reports_teardown_time(tmp_path: Path) -> None:
    scenario = _write_scenario(
        tmp_path / "ended.yaml",
        """\
scenario_name: ended
company: Test Corp
seed: 1
simulation:
  start_date: "2024-01-01T00:00:00"
  duration_hours: 6
  accounts:
    - id: "123456789012"
      name: Production
      regions: [us-east-1]
anomalies:
  - name: short_spike
    day: 0
    hour: 1
    description: "Launched then torn down"
    severity: high
    events:
      - action: launch_instances
        count: 1
        instance_type: m5.large
scripted_events:
  - hour: 4
    action: terminate_instances
    count: 1
    selector: "instance_type=m5.large"
""",
    )
    run = _run_ground_truth_only(scenario, tmp_path / "out")
    observed = run.by_name("short_spike")["observed"]
    assert observed["status"] == "fired"
    assert observed["cost_delta_per_hour"] == pytest.approx(0.096, rel=1e-6)
    assert observed["first_change_at"] is not None
    assert observed["ended_at"] == "2024-01-01T04:00:00Z"
    assert len(observed["resource_ids"]) == 1
    assert observed["product_codes"] == ["AmazonEC2"]
    assert observed["services"] == ["ec2"]
    assert observed["account_ids"] == ["123456789012"]


def test_unbound_direct_write_emits_observed_with_event_count(tmp_path: Path) -> None:
    observer = GroundTruthObserver(
        output_dir=tmp_path,
        world_state=MagicMock(),
        pricing_loader=MagicMock(),
    )
    anomalies = [
        AnomalyDefinition(
            name="direct",
            day=0,
            description="Written directly",
            severity="low",
            events=[
                PatternAction(action="launch_instances", count=1),
                PatternAction(action="launch_instances", count=2),
            ],
        )
    ]
    observer.write_anomaly_metadata(anomalies)
    metadata = json.loads((tmp_path / "ground_truth" / "anomalies.json").read_text())
    observed = metadata[0]["observed"]
    assert observed["status"] == "not_fired"
    assert observed["events_scheduled"] == 2
    assert observed["events_executed"] == 0
    assert observed["cost_delta_per_hour"] is None


# ---------------------------------------------------------------------------
# Shipped scenarios and presets
# ---------------------------------------------------------------------------


def test_shipped_observed_entries_have_exact_keys(anomaly_runs: dict[Path, AnomalyRun]) -> None:
    for path in SCENARIO_PATHS:
        run = anomaly_runs[path]
        assert run.anomalies
        for anomaly in run.anomalies:
            assert list(anomaly)[-1] == "observed"
            observed = anomaly["observed"]
            assert list(observed) == OBSERVED_KEYS
            assert observed["status"] in {"fired", "not_fired", "unattributed"}
            for key in (
                "events_scheduled",
                "events_executed",
                "zero_match_events",
                "refused_actions",
            ):
                assert isinstance(observed[key], int)
                assert observed[key] >= 0
            for key in ("resource_ids", "product_codes", "services", "account_ids"):
                assert observed[key] == sorted(observed[key])


def test_saas_startup_observed(anomaly_runs: dict[Path, AnomalyRun]) -> None:
    run = anomaly_runs[ROOT / "scenarios" / "archetypes" / "saas_startup.yaml"]
    wrong = run.by_name("wrong_instance_type")["observed"]
    assert wrong["status"] == "fired"
    assert wrong["cost_delta_per_hour"] == pytest.approx(1.008, rel=1e-6)
    assert wrong["ended_at"] is None
    assert len(wrong["resource_ids"]) == 2
    assert wrong["product_codes"] == ["AmazonEC2"]
    assert wrong["services"] == ["ec2"]
    assert wrong["account_ids"] == ["111122223333"]
    assert _checkpoint_delta_after(run, str(wrong["first_change_at"])) == pytest.approx(
        wrong["cost_delta_per_hour"], rel=1e-9, abs=1e-9
    )

    rds = run.by_name("forgotten_test_rds")["observed"]
    assert rds["status"] == "fired"
    assert rds["cost_delta_per_hour"] == pytest.approx(0.5063, rel=1e-3)
    assert rds["ended_at"] is None
    assert rds["product_codes"] == ["AmazonRDS"]
    assert rds["services"] == ["rds"]


def test_mid_size_saas_observed(anomaly_runs: dict[Path, AnomalyRun]) -> None:
    run = anomaly_runs[ROOT / "scenarios" / "archetypes" / "mid_size_saas.yaml"]
    gpu = run.by_name("fat_finger_gpu_instances")["observed"]
    assert gpu["status"] == "fired"
    assert gpu["cost_delta_per_hour"] == pytest.approx(48.96, rel=1e-6)
    assert gpu["ended_at"] is None
    assert len(gpu["resource_ids"]) == 4

    qa = run.by_name("forgotten_qa_databases")["observed"]
    assert qa["status"] == "fired"
    assert qa["cost_delta_per_hour"] == pytest.approx(1.509, rel=1e-3)
    assert qa["ended_at"] is None

    scaling = run.by_name("scaling_stuck_high")["observed"]
    assert scaling["status"] == "fired"
    assert _checkpoint_delta_after(run, str(scaling["first_change_at"])) == pytest.approx(
        scaling["cost_delta_per_hour"], rel=1e-9, abs=1e-9
    )


def test_cost_spike_observed(anomaly_runs: dict[Path, AnomalyRun]) -> None:
    run = anomaly_runs[ROOT / "scenarios" / "presets" / "cost-spike.yaml"]

    nat = run.by_name("nat_traffic_loop")["observed"]
    assert nat["status"] == "fired"
    assert nat["cost_delta_per_hour"] == pytest.approx(17.0, rel=1e-3)
    assert nat["ended_at"] == "2026-10-25T09:00:00Z"
    assert nat["product_codes"] == ["AmazonEC2"]
    assert nat["services"] == ["nat_gateway"]

    runaway = run.by_name("runaway_queue_workers")["observed"]
    assert runaway["status"] == "fired"
    assert runaway["cost_delta_per_hour"] == pytest.approx(10.2, rel=1e-6)
    assert runaway["ended_at"] == "2026-10-19T03:00:00Z"

    for name in ("forgotten_load_test_fleet", "forgotten_qa_database"):
        observed = run.by_name(name)["observed"]
        assert observed["status"] == "fired"
        assert _checkpoint_delta_after(run, str(observed["first_change_at"])) == pytest.approx(
            observed["cost_delta_per_hour"], rel=1e-9, abs=1e-9
        )


def test_commitment_anomalies_observed(anomaly_runs: dict[Path, AnomalyRun]) -> None:
    run = anomaly_runs[ROOT / "scenarios" / "teaching" / "commitment_anomalies.yaml"]

    expiry = run.by_name("ri_expiration_spike")["observed"]
    assert expiry["status"] == "unattributed"
    assert expiry["events_scheduled"] == 1
    assert expiry["events_executed"] == 1
    assert expiry["zero_match_events"] == 0
    assert expiry["refused_actions"] == 0
    assert expiry["cost_delta_per_hour"] is None
    assert expiry["first_change_at"] is None
    assert expiry["ended_at"] is None
    assert expiry["resource_ids"] == []
    assert expiry["product_codes"] == []
    assert expiry["services"] == []
    assert expiry["account_ids"] == []

    drift = run.by_name("instance_family_drift_misses_sp")["observed"]
    assert drift["status"] == "fired"
    assert drift["cost_delta_per_hour"] == pytest.approx(0.252, rel=1e-6)
    assert drift["ended_at"] is None
    assert _checkpoint_delta_after(run, str(drift["first_change_at"])) == pytest.approx(
        drift["cost_delta_per_hour"], rel=1e-9, abs=1e-9
    )

    rightsizing = run.by_name("underutilized_ri_after_rightsizing")["observed"]
    assert rightsizing["status"] == "fired"
    assert rightsizing["cost_delta_per_hour"] == pytest.approx(-0.51, rel=1e-6)
    assert rightsizing["ended_at"] is None, "a cost decrease has nothing to end"


def test_anomaly_testbed_observed(anomaly_runs: dict[Path, AnomalyRun]) -> None:
    run = anomaly_runs[ROOT / "scenarios" / "templates" / "anomaly_testbed.yaml"]

    weekend = run.by_name("weekend_load_test")["observed"]
    assert weekend["status"] == "fired"
    assert weekend["cost_delta_per_hour"] == pytest.approx(4.08, rel=1e-6)
    assert weekend["ended_at"] == "2024-03-15T10:00:00Z"
    assert len(weekend["resource_ids"]) == 6

    for name in ("wrong_instance_type", "forgotten_test_db", "dynamodb_capacity_drift"):
        observed = run.by_name(name)["observed"]
        assert observed["status"] == "fired"
        assert _checkpoint_delta_after(run, str(observed["first_change_at"])) == pytest.approx(
            observed["cost_delta_per_hour"], rel=1e-9, abs=1e-9
        )


def test_product_codes_match_the_cur(tmp_path: Path) -> None:
    """Every resource type maps to a product code its own CUR rows carry."""
    path = ROOT / "scenarios" / "teaching" / "full_lifecycle_test.yaml"
    assert cli.main(["run", "--scenario", str(path), "--output", str(tmp_path)]) == 0
    (run,) = tmp_path.iterdir()
    types: dict[str, str] = {}
    for file in (run / "ground_truth").glob("*.jsonl"):
        for line in file.read_text().splitlines():
            record = json.loads(line)
            if record["event_type"] == "state_change":
                types[record["resource_id"]] = record["resource_type"]
    billed: dict[str, set[str]] = {}
    for file in cur2_parquet_files(run):
        table = pq.read_table(
            file, columns=["line_item_resource_id", "line_item_product_code"], partitioning=None
        )
        for row in table.group_by(table.column_names).aggregate([]).to_pylist():
            if row["line_item_resource_id"] in types:
                resource_type = types[row["line_item_resource_id"]]
                billed.setdefault(resource_type, set()).add(row["line_item_product_code"])
    assert len(billed) >= 10
    for resource_type, codes in billed.items():
        assert product_code_for_resource_type(resource_type) in codes, resource_type


def test_every_resource_type_has_a_product_code() -> None:
    pending = list(Resource.__subclasses__())
    assert pending
    for model in pending:
        pending.extend(model.__subclasses__())
        default = model.model_fields["resource_type"].default
        assert product_code_for_resource_type(default)
