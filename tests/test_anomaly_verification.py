"""Planted anomalies do what their scenario says, in ground truth and in the bill.

An anomaly's annotated ``cost_delta_per_hour`` is what a detector is graded on.
These tests run the shipped scenarios and measure the cost each anomaly really
moves: against a counterfactual run without it, and in the CUR 2.0 rows of the
resources it created. ``tests/test_anomaly_observed.py`` covers the ``observed``
block of ``anomalies.json``.
"""

from __future__ import annotations

import functools
import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import polars as pl
import pytest
import yaml

from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.observers import (
    GroundTruthObserver,
)
from curgen.observers.cur2 import CUR2Observer
from curgen.scenario import load_scenario, resolve_payer_account_ids

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

ARCHETYPES_DIR = Path(__file__).parent.parent / "scenarios" / "archetypes"
TEACHING_DIR = Path(__file__).parent.parent / "scenarios" / "teaching"

SAAS_STARTUP_SCENARIO = ARCHETYPES_DIR / "saas_startup.yaml"
MID_SIZE_SAAS_SCENARIO = ARCHETYPES_DIR / "mid_size_saas.yaml"
COMMITMENT_ANOMALIES_SCENARIO = TEACHING_DIR / "commitment_anomalies.yaml"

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
    """Run a scenario with CUR 2.0 and ground truth wired as the CLI wires them."""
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
        commitment_ledger=director.commitment_ledger,
    )
    ground_truth_observer = GroundTruthObserver(
        output_dir=output_dir,
        world_state=director.world,
        pricing_loader=director.pricing_loader,
        commitment_ledger=director.commitment_ledger,
        payer_account_ids=resolve_payer_account_ids(scenario.simulation.accounts),
    )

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


def _get_hourly_checkpoints(records: list[dict]) -> dict[int, dict]:
    """Extract hourly_checkpoint records keyed by sim_hour."""
    return {r["hour"]: r for r in records if r.get("event_type") == "hourly_checkpoint"}


_CUR_AMORTIZED_COLUMNS = [
    "line_item_usage_start_date",
    "line_item_line_item_type",
    "line_item_unblended_cost",
    "reservation_effective_cost",
    "savings_plan_savings_plan_effective_cost",
]


def _per_hour_amortized(output_dir: Path) -> dict[datetime, float]:
    """Return effective (amortized) commitment-aware cost per simulated hour.

    Per row: ``Usage`` contributes its unblended on-demand cost,
    ``DiscountedUsage`` its reservation effective cost, and
    ``SavingsPlanCoveredUsage`` its Savings Plan effective cost. Every other
    line-item type contributes zero, which deliberately excludes fee rows:
    ``RIFee`` is a monthly aggregate posted once for the whole billing period,
    so it cannot be attributed to a single hour without a spreading rule this
    helper does not implement. It is therefore used only where covered plus
    uncovered usage is the whole story (the family-drift and RI-expiration
    checks); an hourly cost step that moves reserved usage onto a fee row is
    measured from the ground-truth checkpoint instead.

    Args:
        output_dir: A single run's output directory (the one containing ``cur2/``).

    Returns:
        A map from hour-aligned ``line_item_usage_start_date`` to effective cost.
    """
    table = read_cur2_table(output_dir, columns=_CUR_AMORTIZED_COLUMNS)
    totals: dict[datetime, float] = {}
    for record in table.to_pylist():
        usage_start = record["line_item_usage_start_date"]
        if usage_start is None:
            continue
        hour = usage_start.replace(minute=0, second=0, microsecond=0)
        line_item_type = record["line_item_line_item_type"]
        if line_item_type == "Usage":
            amount = record["line_item_unblended_cost"]
        elif line_item_type == "DiscountedUsage":
            amount = record["reservation_effective_cost"]
        elif line_item_type == "SavingsPlanCoveredUsage":
            amount = record["savings_plan_savings_plan_effective_cost"]
        else:
            amount = None
        totals[hour] = totals.get(hour, 0.0) + float(amount or 0.0)
    return totals


# ---------------------------------------------------------------------------
# Runs
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def run_dirs(tmp_path_factory: pytest.TempPathFactory) -> Callable[[Path], Path]:
    """Output directory of each scenario's run, simulated once on first use."""

    @functools.cache
    def run(scenario_path: Path) -> Path:
        output_dir = tmp_path_factory.mktemp(scenario_path.stem)
        _run_scenario_with_anomaly_metadata(str(scenario_path), output_dir)
        return output_dir

    return run


@pytest.fixture(scope="module")
def commitment_anomalies_output(run_dirs: Callable[[Path], Path]) -> Path:
    return run_dirs(COMMITMENT_ANOMALIES_SCENARIO)


# ---------------------------------------------------------------------------
# Each anomaly moves cost by exactly its annotated amount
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
                            "mid_size_saas.yaml annotates 1.05, but 3 db.r5.xlarge postgres at "
                            "$0.50/hr plus storage cost 1.509. The scenario needs correcting"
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
            commitment_ledger=director.commitment_ledger,
            payer_account_ids=resolve_payer_account_ids(scenario.simulation.accounts),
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
        # The annotated deltas describe the cost the anomaly adds at the
        # scenario's declared capacity; the demand curve would damp the
        # DynamoDB capacity (and so the measured delta) away from it.
        raw["demand"] = {"enabled": False}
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

    Bounded on both sides: a lower bound alone passes when the anomaly selects
    the wrong resources, as long as anything at all moved in its hour.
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
# The bill shows the same change
# ---------------------------------------------------------------------------


@pytest.mark.slow
@pytest.mark.parametrize(
    ("scenario_path", "name"),
    [
        (SAAS_STARTUP_SCENARIO, "wrong_instance_type"),
        (SAAS_STARTUP_SCENARIO, "forgotten_test_rds"),
        (MID_SIZE_SAAS_SCENARIO, "fat_finger_gpu_instances"),
        (MID_SIZE_SAAS_SCENARIO, "scaling_stuck_high"),
        (MID_SIZE_SAAS_SCENARIO, "forgotten_qa_databases"),
    ],
    ids=lambda value: value.stem if isinstance(value, Path) else value,
)
def test_cur_bills_what_the_anomaly_was_observed_to_cost(
    run_dirs: Callable[[Path], Path], scenario_path: Path, name: str
) -> None:
    """The resources an anomaly created bill its observed delta, from its hour on.

    Matching on resource ID, not on instance type or product, keeps an
    unrelated resource of the same kind from satisfying the test.
    """
    output_dir = run_dirs(scenario_path)
    anomalies = json.loads((output_dir / "ground_truth" / "anomalies.json").read_text())
    (anomaly,) = [a for a in anomalies if a["name"] == name]
    observed = anomaly["observed"]

    rows = pl.from_arrow(
        read_cur2_table(
            output_dir,
            columns=[
                "line_item_resource_id",
                "line_item_usage_start_date",
                "line_item_unblended_cost",
            ],
        )
    ).filter(pl.col("line_item_resource_id").is_in(observed["resource_ids"]))
    start = load_scenario(str(scenario_path)).simulation.start_date.replace(tzinfo=UTC)
    # A launch is pending at its own tick, so the next hour is the first billed.
    first_billed = start + timedelta(hours=anomaly["sim_hour"] + 1)

    assert rows["line_item_usage_start_date"].min() == first_billed
    first_hour = rows.filter(pl.col("line_item_usage_start_date") == first_billed)
    assert set(first_hour["line_item_resource_id"]) == set(observed["resource_ids"])
    assert first_hour["line_item_unblended_cost"].sum() == pytest.approx(
        observed["cost_delta_per_hour"], abs=1e-6
    )


# ---------------------------------------------------------------------------
# Commitment anomalies: coverage changes are the whole cost story
# ---------------------------------------------------------------------------

#: The commitment_anomalies scenario starts here (a Monday in January).
COMMITMENT_START = datetime(2024, 1, 1, tzinfo=UTC)


@pytest.mark.slow
class TestCommitmentAnomalies:
    """Verify the commitment anomaly benchmark against ground truth and CUR.

    Each anomaly is a commitment-coverage change rather than a resource-count
    change, so these tests check the ground-truth hourly checkpoints and the
    CUR 2.0 rows.
    """

    def test_ri_expiration_moves_cost_in_ground_truth(
        self, commitment_anomalies_output: Path
    ) -> None:
        """The reservation expiry is reported and raises amortized cost by 0.0768."""
        records = _read_all_ground_truth(commitment_anomalies_output)
        expirations = [
            record
            for record in records
            if record.get("event_type") == "commitment_expiration"
            and record.get("commitment_name") == "ri-m5-expiring"
        ]
        assert len(expirations) == 1, (
            f"expected one commitment_expiration for ri-m5-expiring, got {len(expirations)}"
        )

        checkpoints = _get_hourly_checkpoints(records)
        expected = _annotated_delta(COMMITMENT_ANOMALIES_SCENARIO, "ri_expiration_spike")
        assert checkpoints[48]["cost_delta_from_previous_hour"] == pytest.approx(
            expected, rel=1e-6, abs=1e-9
        )
        assert checkpoints[48]["ri_coverage_pct"] < checkpoints[47]["ri_coverage_pct"], (
            "RI coverage did not fall after the reservation expired"
        )

    def test_ri_expiration_moves_cost_in_cur(self, commitment_anomalies_output: Path) -> None:
        """CUR's effective cost for the hour of expiry rises by the same delta."""
        amortized = _per_hour_amortized(commitment_anomalies_output)
        before = amortized[COMMITMENT_START + timedelta(hours=47)]
        after = amortized[COMMITMENT_START + timedelta(hours=48)]
        expected = _annotated_delta(COMMITMENT_ANOMALIES_SCENARIO, "ri_expiration_spike")
        assert after - before == pytest.approx(expected, rel=1e-6, abs=1e-9), (
            f"CUR effective cost moved by {after - before:.6f}, annotated {expected}"
        )

    def test_rightsizing_leaves_a_paid_unused_reservation(
        self, commitment_anomalies_output: Path
    ) -> None:
        """Terminating 3 c5.xlarge saves only 0.34/hr; the RIFee keeps billing."""
        records = _read_all_ground_truth(commitment_anomalies_output)
        checkpoints = _get_hourly_checkpoints(records)
        expected = _annotated_delta(
            COMMITMENT_ANOMALIES_SCENARIO, "underutilized_ri_after_rightsizing"
        )

        assert checkpoints[71]["ri_utilization_pct"] == pytest.approx(100.0, abs=1e-9)
        # One c5.xlarge is left for a reservation of two.
        assert checkpoints[72]["ri_utilization_pct"] == pytest.approx(50.0, abs=1e-9)
        assert checkpoints[72]["cost_delta_from_previous_hour"] == pytest.approx(
            expected, rel=1e-6, abs=1e-9
        )

        table = read_cur2_table(
            commitment_anomalies_output,
            columns=[
                "line_item_usage_start_date",
                "line_item_usage_type",
                "line_item_line_item_type",
                "line_item_unblended_cost",
                "reservation_unused_recurring_fee",
            ],
        )
        rows = table.to_pylist()

        ri_fees = [
            row
            for row in rows
            if row["line_item_line_item_type"] == "RIFee"
            and "c5.xlarge" in (row["line_item_usage_type"] or "")
        ]
        assert ri_fees, "no RIFee row for the c5.xlarge reservation"
        assert any((row["reservation_unused_recurring_fee"] or 0.0) > 0 for row in ri_fees), (
            "the c5.xlarge RIFee carries no unused recurring fee after rightsizing"
        )

        def c5_usage_cost(hour: int) -> float:
            target = COMMITMENT_START + timedelta(hours=hour)
            return sum(
                float(row["line_item_unblended_cost"] or 0.0)
                for row in rows
                if row["line_item_line_item_type"] == "Usage"
                and "c5.xlarge" in (row["line_item_usage_type"] or "")
                and row["line_item_usage_start_date"].replace(minute=0, second=0, microsecond=0)
                == target
            )

        usage_delta = c5_usage_cost(72) - c5_usage_cost(71)
        assert usage_delta == pytest.approx(expected, rel=1e-6, abs=1e-9), (
            f"uncovered c5.xlarge usage moved by {usage_delta:.6f}, annotated {expected}"
        )

        after_rightsizing = [
            row
            for row in rows
            if "c5.xlarge" in (row["line_item_usage_type"] or "")
            and row["line_item_usage_start_date"] >= COMMITMENT_START + timedelta(hours=72)
        ]
        assert after_rightsizing
        assert all(
            row["line_item_line_item_type"] == "DiscountedUsage" for row in after_rightsizing
        ), "the surviving c5.xlarge should be covered by the reservation"

    def test_instance_family_drift_misses_the_plan(self, commitment_anomalies_output: Path) -> None:
        """r5.large hours are uncovered: plan utilization falls and CUR bills Usage."""
        records = _read_all_ground_truth(commitment_anomalies_output)
        checkpoints = _get_hourly_checkpoints(records)
        expected = _annotated_delta(
            COMMITMENT_ANOMALIES_SCENARIO, "instance_family_drift_misses_sp"
        )

        assert checkpoints[25]["cost_delta_from_previous_hour"] == pytest.approx(
            expected, rel=1e-6, abs=1e-9
        )
        assert checkpoints[25]["sp_utilization_pct"] is not None
        assert checkpoints[25]["sp_utilization_pct"] < 100

        table = read_cur2_table(
            commitment_anomalies_output,
            columns=[
                "line_item_usage_start_date",
                "line_item_usage_type",
                "line_item_line_item_type",
                "savings_plan_savings_plan_a_r_n",
            ],
        )
        r5_rows = [
            row for row in table.to_pylist() if "r5.large" in (row["line_item_usage_type"] or "")
        ]
        assert r5_rows, "no CUR rows for r5.large"
        assert all(row["line_item_line_item_type"] == "Usage" for row in r5_rows), (
            "r5.large should not be covered by the m5-scoped EC2 Instance plan"
        )
        assert all(row["savings_plan_savings_plan_a_r_n"] is None for row in r5_rows), (
            "r5.large rows should carry no Savings Plan ARN"
        )

        amortized = _per_hour_amortized(commitment_anomalies_output)
        before = amortized[COMMITMENT_START + timedelta(hours=24)]
        after = amortized[COMMITMENT_START + timedelta(hours=25)]
        assert after - before == pytest.approx(expected, rel=1e-6, abs=1e-9), (
            f"CUR effective cost moved by {after - before:.6f}, annotated {expected}"
        )

    def test_expiration_counterfactual_saves_the_delta_every_hour(self, tmp_path: Path) -> None:
        """Without the expiry, the remaining 48 hours are cheaper by delta each hour."""
        raw = yaml.safe_load(COMMITMENT_ANOMALIES_SCENARIO.read_text())
        with_dir = tmp_path / "with_expiry"
        with_dir.mkdir()
        with_expiry = _checkpoint_totals(raw, with_dir)

        raw_without = yaml.safe_load(COMMITMENT_ANOMALIES_SCENARIO.read_text())
        raw_without["anomalies"] = [
            anomaly
            for anomaly in raw_without["anomalies"]
            if anomaly["name"] != "ri_expiration_spike"
        ]
        without_dir = tmp_path / "without_expiry"
        without_dir.mkdir()
        without_expiry = _checkpoint_totals(raw_without, without_dir)

        expected = _annotated_delta(COMMITMENT_ANOMALIES_SCENARIO, "ri_expiration_spike")
        measured = sum(with_expiry[hour] for hour in range(48, 96)) - sum(
            without_expiry[hour] for hour in range(48, 96)
        )
        assert measured == pytest.approx(expected * (96 - 48), rel=1e-9), (
            f"expiry cost the run {measured:.6f} over 48 hours, annotated "
            f"{expected * (96 - 48):.6f}"
        )
