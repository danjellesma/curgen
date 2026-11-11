"""Anomaly Ground Truth Verification Tests.

Verify that planted anomalies in archetype scenarios actually produce the cost
changes and CUR records that the ground truth claims.

This is end-to-end verification: run the full simulation, then cross-check the
output across the data streams (ground truth, CUR, anomalies.json).

Key Findings (documented as tests):

1. Wiring: ground_truth/anomalies.json is written only when
   GroundTruthObserver.set_anomaly_definitions() is called. The CLI does this;
   a hand-assembled director must too, which is why the helper below does.
   See: test_anomalies_json_not_written_without_wiring

2. RDS pricing gap (FIXED): GroundTruthObserver._get_hourly_cost() now handles
   RDSResource (and 13 other service types) matching the CUR observer's coverage.
   RDS state_change cost_deltas and hourly checkpoints correctly reflect RDS costs.
"""

from __future__ import annotations

import json
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.observers import (
    GroundTruthObserver,
)
from curgen.observers.cur2 import CUR2Observer
from curgen.scenario import load_scenario

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

ARCHETYPES_DIR = Path(__file__).parent.parent / "scenarios" / "archetypes"

SAAS_STARTUP_SCENARIO = ARCHETYPES_DIR / "saas_startup.yaml"
MID_SIZE_SAAS_SCENARIO = ARCHETYPES_DIR / "mid_size_saas.yaml"

# Hand-copied anomaly metadata. `cost_delta_per_hour` is deliberately absent:
# it is read from the YAML via `_annotated_delta`, so a corrected annotation
# cannot drift from the value the tests check.

# saas_startup anomalies (from the YAML)
SAAS_STARTUP_ANOMALIES = {
    "wrong_instance_type": {
        "day": 5,
        "hour": 14,
        "sim_hour": 5 * 24 + 14,  # 134
        "severity": "high",
        "affected_service": "ec2",
        "instance_type": "r5.2xlarge",
        "count": 2,
    },
    "forgotten_test_rds": {
        "day": 8,
        "hour": 10,
        "sim_hour": 8 * 24 + 10,  # 202
        "severity": "medium",
        "affected_service": "rds",
        "db_instance_class": "db.r5.large",
        "count": 2,
    },
}

# mid_size_saas anomalies (from the YAML)
MID_SIZE_SAAS_ANOMALIES = {
    "fat_finger_gpu_instances": {
        "day": 5,
        "hour": 14,
        "sim_hour": 5 * 24 + 14,  # 134
        "severity": "critical",
        "affected_service": "ec2",
        "instance_type": "p3.8xlarge",
        "count": 4,
    },
    "scaling_stuck_high": {
        "day": 10,
        "hour": 9,
        "sim_hour": 10 * 24 + 9,  # 249
        "severity": "high",
        "affected_service": "ec2",
        "instance_type": "c5.xlarge",
        "count": 15,
    },
    "forgotten_qa_databases": {
        "day": 15,
        "hour": 11,
        "sim_hour": 15 * 24 + 11,  # 371
        "severity": "medium",
        "affected_service": "rds",
        "db_instance_class": "db.r5.xlarge",
        "count": 3,
    },
    "dynamodb_capacity_explosion": {
        "day": 22,
        "hour": 3,
        "sim_hour": 22 * 24 + 3,  # 531
        "severity": "high",
        "affected_service": "dynamodb",
        "count": 3,
    },
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _annotated_delta(scenario_path: Path, name: str) -> float:
    """The ``expected_detection.cost_delta_per_hour`` the scenario YAML declares."""
    for anomaly in load_scenario(str(scenario_path)).anomalies:
        if anomaly.name == name:
            assert anomaly.expected_detection is not None
            return anomaly.expected_detection.cost_delta_per_hour
    raise KeyError(f"{name} not in {scenario_path}")


def _run_scenario_with_anomaly_metadata(scenario_path: str, output_dir: Path) -> None:
    """Run a scenario with all observers, including anomaly metadata wiring.

    This correctly calls set_anomaly_definitions() on the GroundTruthObserver,
    which the CLI and existing test helpers do NOT do.
    """
    scenario = load_scenario(scenario_path)
    director = FluxDirector(
        scenario=scenario,
        output_dir=output_dir,
        scenario_path=scenario_path,
    )
    cur_observer = CUR2Observer(
        output_dir=output_dir,
        world_state=director.world,
        pricing_loader=director.pricing_loader,
        interval_ledger=director.interval_ledger,
        scenario=scenario,
    )
    ground_truth_observer = GroundTruthObserver(
        output_dir=output_dir,
        world_state=director.world,
        pricing_loader=director.pricing_loader,
    )

    # Wire anomaly definitions -- this is the missing link in the CLI
    if scenario.anomalies:
        ground_truth_observer.set_anomaly_definitions(scenario.anomalies)

    director.add_observer(cur_observer)
    director.add_observer(ground_truth_observer)
    director.run()


def _read_all_ground_truth(output_dir: Path) -> list[dict]:
    """Read all ground truth JSONL records."""
    gt_dir = output_dir / "ground_truth"
    records: list[dict] = []
    for f in sorted(gt_dir.glob("*.jsonl")):
        for line in f.read_text().strip().split("\n"):
            if line.strip():
                records.append(json.loads(line))
    return records


def _read_anomalies_json(output_dir: Path) -> list[dict] | None:
    """Read anomalies.json if it exists. Returns None if missing."""
    anomalies_path = output_dir / "ground_truth" / "anomalies.json"
    if not anomalies_path.exists():
        return None
    return json.loads(anomalies_path.read_text())


def _read_all_cur_rows(output_dir: Path) -> list[dict]:
    """Read all CUR rows from the CUR 2.0 Parquet file.

    Returns dicts keyed by legacy CUR 1.0 column-name aliases so the many
    downstream assertions in this file (written against CURObserver's CSV
    output) don't need to change.
    """
    table = read_cur2_table(output_dir)
    rows: list[dict] = []
    for record in table.to_pylist():
        usage_start = record["line_item_usage_start_date"]
        rows.append(
            {
                "lineItem/ResourceId": record["line_item_resource_id"] or "",
                "lineItem/UsageType": record["line_item_usage_type"] or "",
                "lineItem/ProductCode": record["line_item_product_code"] or "",
                "lineItem/UsageStartDate": (
                    usage_start.strftime("%Y-%m-%dT%H:%M:%SZ") if usage_start else ""
                ),
                "lineItem/UnblendedCost": str(record["line_item_unblended_cost"]),
            }
        )
    return rows


def _get_hourly_checkpoints(records: list[dict]) -> dict[int, dict]:
    """Extract hourly_checkpoint records keyed by sim_hour."""
    return {r["hour"]: r for r in records if r.get("event_type") == "hourly_checkpoint"}


def _get_state_changes(records: list[dict]) -> list[dict]:
    """Extract state_change records."""
    return [r for r in records if r.get("event_type") == "state_change"]


def _parse_timestamp(ts: str) -> datetime:
    """Parse ISO timestamp to datetime (handles trailing Z)."""
    ts = ts.replace("Z", "+00:00")
    dt = datetime.fromisoformat(ts)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt


# ---------------------------------------------------------------------------
# Session-scoped fixtures: generate each scenario once per test session
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
def saas_startup_output(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Generate saas_startup scenario data once for all tests."""
    if not SAAS_STARTUP_SCENARIO.exists():
        pytest.skip(f"Scenario not found: {SAAS_STARTUP_SCENARIO}")
    output_dir = tmp_path_factory.mktemp("saas_startup")
    _run_scenario_with_anomaly_metadata(str(SAAS_STARTUP_SCENARIO), output_dir)
    return output_dir


@pytest.fixture(scope="session")
def mid_size_saas_output(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Generate mid_size_saas scenario data once for all tests."""
    if not MID_SIZE_SAAS_SCENARIO.exists():
        pytest.skip(f"Scenario not found: {MID_SIZE_SAAS_SCENARIO}")
    output_dir = tmp_path_factory.mktemp("mid_size_saas")
    _run_scenario_with_anomaly_metadata(str(MID_SIZE_SAAS_SCENARIO), output_dir)
    return output_dir


# ---------------------------------------------------------------------------
# 1. Anomaly metadata exists in ground truth (anomalies.json)
# ---------------------------------------------------------------------------


@pytest.mark.slow
class TestAnomalyMetadataExists:
    """Verify anomalies.json is written and contains expected definitions."""

    def test_saas_startup_anomalies_json_exists(self, saas_startup_output: Path) -> None:
        """anomalies.json should exist when set_anomaly_definitions is called."""
        anomalies = _read_anomalies_json(saas_startup_output)
        assert anomalies is not None, (
            "ground_truth/anomalies.json was not written. "
            "This confirms the integration gap: set_anomaly_definitions() must "
            "be called on GroundTruthObserver before finalize()."
        )
        assert len(anomalies) == 2, f"Expected 2 anomalies in saas_startup, got {len(anomalies)}"

    def test_saas_startup_anomaly_fields(self, saas_startup_output: Path) -> None:
        """Each anomaly definition should have the expected fields."""
        anomalies = _read_anomalies_json(saas_startup_output)
        assert anomalies is not None
        names = {a["name"] for a in anomalies}
        assert names == {"wrong_instance_type", "forgotten_test_rds"}

        for anomaly in anomalies:
            expected = SAAS_STARTUP_ANOMALIES[anomaly["name"]]
            assert anomaly["day"] == expected["day"]
            assert anomaly["hour"] == expected["hour"]
            assert anomaly["sim_hour"] == expected["sim_hour"]
            assert anomaly["severity"] == expected["severity"]
            assert "description" in anomaly and len(anomaly["description"]) > 0

            # expected_detection metadata
            detection = anomaly.get("expected_detection")
            assert detection is not None, f"Anomaly {anomaly['name']} missing expected_detection"
            assert detection["cost_delta_per_hour"] == _annotated_delta(
                SAAS_STARTUP_SCENARIO, anomaly["name"]
            )
            assert detection["affected_service"] == expected["affected_service"]

    def test_mid_size_saas_anomalies_json_exists(self, mid_size_saas_output: Path) -> None:
        """mid_size_saas should have 4 anomalies."""
        anomalies = _read_anomalies_json(mid_size_saas_output)
        assert anomalies is not None
        assert len(anomalies) == 4

    def test_mid_size_saas_anomaly_fields(self, mid_size_saas_output: Path) -> None:
        """Each mid_size_saas anomaly should have correct metadata."""
        anomalies = _read_anomalies_json(mid_size_saas_output)
        assert anomalies is not None
        names = {a["name"] for a in anomalies}
        assert names == set(MID_SIZE_SAAS_ANOMALIES.keys())

        for anomaly in anomalies:
            expected = MID_SIZE_SAAS_ANOMALIES[anomaly["name"]]
            assert anomaly["sim_hour"] == expected["sim_hour"]
            assert anomaly["severity"] == expected["severity"]

    def test_anomalies_json_not_written_without_wiring(self) -> None:
        """Document that without set_anomaly_definitions, anomalies.json is absent.

        This is the integration gap: the CLI creates a GroundTruthObserver but
        never calls set_anomaly_definitions(), so anomalies.json is not written
        even though the scenario defines anomalies.
        """
        if not SAAS_STARTUP_SCENARIO.exists():
            pytest.skip("Scenario not found")

        with tempfile.TemporaryDirectory() as tmpdir:
            output_dir = Path(tmpdir)
            # Replicate what the CLI and test_scenario_determinism do:
            # no call to set_anomaly_definitions
            scenario = load_scenario(str(SAAS_STARTUP_SCENARIO))
            director = FluxDirector(
                scenario=scenario,
                output_dir=output_dir,
                scenario_path=str(SAAS_STARTUP_SCENARIO),
            )
            director.add_observer(
                CUR2Observer(
                    output_dir=output_dir,
                    world_state=director.world,
                    pricing_loader=director.pricing_loader,
                    interval_ledger=director.interval_ledger,
                    scenario=scenario,
                )
            )
            director.add_observer(
                GroundTruthObserver(
                    output_dir=output_dir,
                    world_state=director.world,
                    pricing_loader=director.pricing_loader,
                )
            )
            director.run()

            anomalies = _read_anomalies_json(output_dir)
            assert anomalies is None, (
                "anomalies.json was unexpectedly written without "
                "set_anomaly_definitions() being called"
            )


# ---------------------------------------------------------------------------
# 2. Each anomaly moves cost by exactly its annotated amount
# ---------------------------------------------------------------------------

# Annotations are written to 4-5 decimal places; rel covers the large ones.
DELTA_REL_TOL = 1e-3
DELTA_ABS_TOL = 1e-4


def _anomaly_cases() -> list[pytest.ParameterSet]:
    """One case per anomaly in every archetype, read from the YAML itself."""
    cases = []
    for scenario_path in (SAAS_STARTUP_SCENARIO, MID_SIZE_SAAS_SCENARIO):
        for anomaly in yaml.safe_load(scenario_path.read_text())["anomalies"]:
            marks = []
            if anomaly["name"] == "forgotten_qa_databases":
                marks.append(
                    pytest.mark.xfail(
                        strict=True,
                        reason=(
                            "db.r5.xlarge is absent from the pricing data and bills a flat "
                            "fallback, so it measures ~0.5225 against an intended 1.05. Do not "
                            "'fix' the annotation"
                        ),
                    )
                )
            cases.append(
                pytest.param(scenario_path, anomaly["name"], marks=marks, id=anomaly["name"])
            )
    return cases


def _checkpoint_totals(raw: dict, output_dir: Path) -> dict[int, float]:
    """Run a scenario dict with ground truth only; return total cost per hour."""
    scenario_path = output_dir / "scenario.yaml"
    scenario_path.write_text(yaml.safe_dump(raw))
    scenario = load_scenario(str(scenario_path))
    director = FluxDirector(
        scenario=scenario, output_dir=output_dir, scenario_path=str(scenario_path)
    )
    director.add_observer(
        GroundTruthObserver(
            output_dir=output_dir,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
        )
    )
    director.run()
    return {
        record["hour"]: record["total_expected_cost"]
        for record in _read_all_ground_truth(output_dir)
        if record["event_type"] == "hourly_checkpoint"
    }


def _measure_anomaly(scenario_path: Path, name: str, tmp_path: Path) -> tuple[float, float]:
    """Return (cost moved by the anomaly, divergence before it fired).

    Runs the scenario twice -- as written, and with this one anomaly removed --
    truncated a few hours past it, and differences the hourly checkpoint totals.
    That isolates the anomaly from everything else happening in the same hour
    (stochastic churn, other scripted events), which differencing a single run's
    ``cost_delta_from_previous_hour`` cannot: that figure measured this suite's
    DynamoDB anomaly as -11.83 when it was moving +0.41. Truncation keeps each
    run to a fraction of a second.

    The stochastic planner draws from its own generator, so removing an anomaly
    does not change what churn is planned; the before-divergence is returned so
    the test can assert that.
    """
    base = yaml.safe_load(scenario_path.read_text())
    anomaly = next(a for a in base["anomalies"] if a["name"] == name)
    sim_hour = anomaly["day"] * 24 + anomaly["hour"]
    horizon = sim_hour + 3

    totals = []
    for keep in (True, False):
        raw = yaml.safe_load(scenario_path.read_text())
        raw["simulation"]["duration_hours"] = horizon
        raw["scripted_events"] = [e for e in raw.get("scripted_events", []) if e["hour"] < horizon]
        raw["anomalies"] = [
            a
            for a in raw["anomalies"]
            if a["day"] * 24 + a["hour"] < horizon and (keep or a["name"] != name)
        ]
        run_dir = tmp_path / ("with" if keep else "without")
        run_dir.mkdir()
        totals.append(_checkpoint_totals(raw, run_dir))

    with_anomaly, without = totals
    # A launch lands in PENDING at sim_hour and bills once it reaches RUNNING,
    # so the full effect is visible by the next checkpoint.
    moved = with_anomaly[sim_hour + 1] - without[sim_hour + 1]
    before = with_anomaly[sim_hour - 1] - without[sim_hour - 1]
    return moved, before


class TestAnomalyCostDelta:
    """Every anomaly's annotated ``cost_delta_per_hour`` matches what it actually does.

    Bounded on both sides. The tests this replaces were lower-bound-only (or a
    bare ``> 0.001``) against a hand-copied constant, which let an anomaly that
    selected the wrong resources pass for as long as anything at all moved in its hour.
    """

    @pytest.mark.parametrize(("scenario_path", "name"), _anomaly_cases())
    def test_anomaly_moves_cost_by_annotated_delta(
        self, scenario_path: Path, name: str, tmp_path: Path
    ) -> None:
        moved, before = _measure_anomaly(scenario_path, name, tmp_path)
        assert before == pytest.approx(0.0, abs=1e-9), (
            f"runs diverged before {name} fired ({before}); the counterfactual is not clean"
        )
        expected = _annotated_delta(scenario_path, name)
        assert moved == pytest.approx(expected, rel=DELTA_REL_TOL, abs=DELTA_ABS_TOL), (
            f"{name} moved hourly cost by {moved:.6f}, annotated {expected}"
        )


# ---------------------------------------------------------------------------
# 3. Anomaly resources appear in CUR
# ---------------------------------------------------------------------------


@pytest.mark.slow
class TestAnomalyCURRecords:
    """Verify that anomaly resources appear in CUR billing data after firing."""

    def test_saas_startup_wrong_instance_type_cur(self, saas_startup_output: Path) -> None:
        """CUR should contain r5.2xlarge billing rows after the anomaly fires."""
        rows = _read_all_cur_rows(saas_startup_output)
        anomaly = SAAS_STARTUP_ANOMALIES["wrong_instance_type"]
        start_date = datetime(2024, 3, 1, tzinfo=UTC)
        anomaly_time = start_date + timedelta(hours=anomaly["sim_hour"])

        # Find CUR rows with r5.2xlarge usage type after anomaly time
        matching_rows = []
        for row in rows:
            usage_type = row.get("lineItem/UsageType", "")
            if "r5.2xlarge" not in usage_type:
                continue
            usage_start_str = row.get("lineItem/UsageStartDate", "")
            if not usage_start_str:
                continue
            usage_start = _parse_timestamp(usage_start_str)
            if usage_start >= anomaly_time:
                matching_rows.append(row)

        assert len(matching_rows) > 0, (
            f"No CUR rows found for r5.2xlarge after anomaly time {anomaly_time.isoformat()}"
        )

        # Verify the cost in the CUR rows is non-trivial
        total_cost = sum(float(r.get("lineItem/UnblendedCost", "0")) for r in matching_rows)
        assert total_cost > 0.0, "CUR rows for r5.2xlarge have zero total cost"

    def test_saas_startup_forgotten_rds_cur(self, saas_startup_output: Path) -> None:
        """CUR should contain RDS billing rows after the forgotten_test_rds anomaly."""
        rows = _read_all_cur_rows(saas_startup_output)
        anomaly = SAAS_STARTUP_ANOMALIES["forgotten_test_rds"]
        start_date = datetime(2024, 3, 1, tzinfo=UTC)
        anomaly_time = start_date + timedelta(hours=anomaly["sim_hour"])

        # Find RDS CUR rows after anomaly time
        matching_rows = []
        for row in rows:
            product_code = row.get("lineItem/ProductCode", "")
            if product_code != "AmazonRDS":
                continue
            usage_start_str = row.get("lineItem/UsageStartDate", "")
            if not usage_start_str:
                continue
            usage_start = _parse_timestamp(usage_start_str)
            if usage_start >= anomaly_time:
                matching_rows.append(row)

        assert len(matching_rows) > 0, (
            f"No AmazonRDS CUR rows found after anomaly time {anomaly_time.isoformat()}"
        )

    def test_saas_startup_cur_cost_increase_after_ec2_anomaly(
        self, saas_startup_output: Path
    ) -> None:
        """Total EC2 hourly cost should increase after wrong_instance_type fires."""
        rows = _read_all_cur_rows(saas_startup_output)
        anomaly = SAAS_STARTUP_ANOMALIES["wrong_instance_type"]
        start_date = datetime(2024, 3, 1, tzinfo=UTC)
        anomaly_time = start_date + timedelta(hours=anomaly["sim_hour"])

        # Compute EC2 cost in hour before anomaly vs hour after
        hour_before_start = anomaly_time - timedelta(hours=1)

        cost_before = 0.0
        cost_after = 0.0

        for row in rows:
            product_code = row.get("lineItem/ProductCode", "")
            if product_code != "AmazonEC2":
                continue
            usage_start_str = row.get("lineItem/UsageStartDate", "")
            if not usage_start_str:
                continue
            usage_start = _parse_timestamp(usage_start_str)
            cost = float(row.get("lineItem/UnblendedCost", "0"))

            if hour_before_start <= usage_start < anomaly_time:
                cost_before += cost
            elif anomaly_time <= usage_start < anomaly_time + timedelta(hours=1):
                cost_after += cost

        # After the anomaly fires, the cost should be higher
        assert cost_after > cost_before, (
            f"EC2 cost did not increase after wrong_instance_type anomaly. "
            f"Before: ${cost_before:.4f}, After: ${cost_after:.4f}"
        )

    def test_mid_size_saas_ec2_anomalies_in_cur(self, mid_size_saas_output: Path) -> None:
        """EC2 anomalies in mid_size_saas should produce CUR rows."""
        rows = _read_all_cur_rows(mid_size_saas_output)
        start_date = datetime(2024, 3, 1, tzinfo=UTC)

        # Check fat_finger_gpu_instances (p3.8xlarge)
        gpu_anomaly = MID_SIZE_SAAS_ANOMALIES["fat_finger_gpu_instances"]
        gpu_time = start_date + timedelta(hours=gpu_anomaly["sim_hour"])

        p3_rows = [
            r
            for r in rows
            if "p3.8xlarge" in r.get("lineItem/UsageType", "")
            and _parse_timestamp(r["lineItem/UsageStartDate"]) >= gpu_time
        ]
        assert len(p3_rows) > 0, "No CUR rows for p3.8xlarge after fat_finger_gpu_instances anomaly"

        # Check scaling_stuck_high (c5.xlarge)
        scaling_anomaly = MID_SIZE_SAAS_ANOMALIES["scaling_stuck_high"]
        scaling_time = start_date + timedelta(hours=scaling_anomaly["sim_hour"])

        c5_rows_after = [
            r
            for r in rows
            if "c5.xlarge" in r.get("lineItem/UsageType", "")
            and _parse_timestamp(r["lineItem/UsageStartDate"]) >= scaling_time
        ]
        assert len(c5_rows_after) > 0, "No CUR rows for c5.xlarge after scaling_stuck_high anomaly"

    def test_saas_startup_wrong_instance_type_cur_magnitude(
        self, saas_startup_output: Path
    ) -> None:
        """CUR bills the r5.2xlarge hour at exactly the annotated delta."""
        rows = _read_all_cur_rows(saas_startup_output)
        anomaly = SAAS_STARTUP_ANOMALIES["wrong_instance_type"]
        start_date = datetime(2024, 3, 1, tzinfo=UTC)
        anomaly_time = start_date + timedelta(hours=anomaly["sim_hour"])

        # Sum one hour of r5.2xlarge CUR costs starting from anomaly time.
        # A resource launched at hour H is PENDING at tick H (brief boot
        # transition), so under the hour-start labeling its first billed
        # row is [H+1h, H+2h) — the hour after the anomaly event.
        first_billed = anomaly_time + timedelta(hours=1)
        first_billed_end = anomaly_time + timedelta(hours=2)
        total_cost = 0.0
        for row in rows:
            usage_type = row.get("lineItem/UsageType", "")
            if "r5.2xlarge" not in usage_type:
                continue
            usage_start_str = row.get("lineItem/UsageStartDate", "")
            if not usage_start_str:
                continue
            usage_start = _parse_timestamp(usage_start_str)
            if first_billed <= usage_start < first_billed_end:
                total_cost += float(row.get("lineItem/UnblendedCost", "0"))

        expected = _annotated_delta(SAAS_STARTUP_SCENARIO, "wrong_instance_type")
        assert total_cost > 0, "No CUR cost for r5.2xlarge in the anomaly hour"

        assert total_cost == pytest.approx(expected, rel=DELTA_REL_TOL, abs=DELTA_ABS_TOL), (
            f"CUR cost {total_cost:.6f} for the first billed r5.2xlarge hour does not match "
            f"the annotated {expected}"
        )


# ---------------------------------------------------------------------------
# 4. Cross-validation: ground truth state_change records match anomalies
# ---------------------------------------------------------------------------


@pytest.mark.slow
class TestGroundTruthStateChanges:
    """Verify ground truth state_change records align with anomaly events."""

    def test_saas_startup_wrong_instance_type_state_change(self, saas_startup_output: Path) -> None:
        """State change records should show r5.2xlarge transition to running.

        EC2 instances go through pending -> pending (creation, delta=0) then
        pending -> running (start, delta>0). We look for the running transition.
        """
        records = _read_all_ground_truth(saas_startup_output)
        state_changes = _get_state_changes(records)
        anomaly = SAAS_STARTUP_ANOMALIES["wrong_instance_type"]
        start_date = datetime(2024, 3, 1, tzinfo=UTC)
        anomaly_time = start_date + timedelta(hours=anomaly["sim_hour"])

        # Find state changes for r5.2xlarge transitioning to running
        matching = []
        for sc in state_changes:
            if sc.get("instance_type") != "r5.2xlarge":
                continue
            if sc.get("new_state") != "running":
                continue
            sc_time = _parse_timestamp(sc["timestamp"])
            hours_diff = abs((sc_time - anomaly_time).total_seconds()) / 3600
            if hours_diff <= 1:
                matching.append(sc)

        assert len(matching) >= anomaly["count"], (
            f"Expected at least {anomaly['count']} running state changes for "
            f"r5.2xlarge near sim_hour {anomaly['sim_hour']}, "
            f"found {len(matching)}"
        )

        # Verify they have positive cost_delta
        for sc in matching:
            assert sc["cost_delta"] > 0, (
                f"State change for r5.2xlarge to running should have positive "
                f"cost_delta, got {sc['cost_delta']}"
            )

    def test_saas_startup_forgotten_rds_state_change(self, saas_startup_output: Path) -> None:
        """State change records should show RDS creation at anomaly hour."""
        records = _read_all_ground_truth(saas_startup_output)
        state_changes = _get_state_changes(records)
        anomaly = SAAS_STARTUP_ANOMALIES["forgotten_test_rds"]
        start_date = datetime(2024, 3, 1, tzinfo=UTC)
        anomaly_time = start_date + timedelta(hours=anomaly["sim_hour"])

        # Find RDS state changes near anomaly hour
        matching = []
        for sc in state_changes:
            if sc.get("resource_type") != "rds":
                continue
            sc_time = _parse_timestamp(sc["timestamp"])
            hours_diff = abs((sc_time - anomaly_time).total_seconds()) / 3600
            if hours_diff <= 1:
                matching.append(sc)

        assert len(matching) > 0, f"No RDS state changes found near sim_hour {anomaly['sim_hour']}"

    def test_saas_startup_forgotten_rds_state_change_has_cost_delta(
        self, saas_startup_output: Path
    ) -> None:
        """RDS state changes should have non-zero cost_delta when becoming active."""
        records = _read_all_ground_truth(saas_startup_output)
        state_changes = _get_state_changes(records)
        anomaly = SAAS_STARTUP_ANOMALIES["forgotten_test_rds"]
        start_date = datetime(2024, 3, 1, tzinfo=UTC)
        anomaly_time = start_date + timedelta(hours=anomaly["sim_hour"])

        # Find RDS -> active state changes
        matching = [
            sc
            for sc in state_changes
            if sc.get("resource_type") == "rds"
            and sc.get("new_state") == "active"
            and abs((_parse_timestamp(sc["timestamp"]) - anomaly_time).total_seconds()) / 3600 <= 1
        ]

        assert len(matching) > 0, "No RDS -> active state changes found"
        for sc in matching:
            assert sc["cost_delta"] > 0, (
                f"RDS state change to active has cost_delta={sc['cost_delta']}"
            )
