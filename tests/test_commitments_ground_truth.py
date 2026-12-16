"""Ground truth commitment events and hourly checkpoints (WP-12).

Ground truth is CURGen's answer key: it explains *why* a cost series moves, not
only *what* it moved to. Before commitments, the answer key was one record per
hour. With Reserved Instances and Savings Plans it also has to explain the
purchase and expiry events that start and end the savings, and its hourly
totals must be the commitment-aware totals a FinOps consumer reads -- on-demand,
amortized and billed -- rather than a second, parallel notion of cost.

The tests here assert three things a consumer relies on:

* The uncommitted fast path is byte-shape unchanged. A scenario with no
  commitments writes exactly the original seven checkpoint keys and never
  invents a lifecycle event.
* Purchases and expiries are reported once, at the right hour, with the fields
  that identify the commitment. A scripted expiry and the boundary scan that
  notices the same shortened term must not double-report.
* The checkpoint totals reconcile, to the cent, with the CUR 2.0 rows the same
  run writes. That is the invariant that makes ground truth usable as an
  independent check on the bill rather than a restatement of it.

The reconciliation scenario deliberately mixes an RI that expires mid-run, a
Compute Savings Plan, consolidated billing across a payer and a member account,
and Fargate Spot -- the four cases where commitment accounting is easiest to
get subtly wrong.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import duckdb
import pytest

from curgen.director import FluxDirector
from curgen.observers.cur2 import CUR2Observer
from curgen.observers.ground_truth import GroundTruthObserver
from curgen.pricing import PricingLoader
from curgen.scenario import ScenarioConfig, resolve_payer_account_ids

ACCOUNT = "123456789012"
MEMBER_ACCOUNT = "210987654321"
REGION = "us-east-1"
START = "2024-01-01T00:00:00"
T0 = datetime(2024, 1, 1, tzinfo=UTC)

#: The keys the uncommitted answer key writes, including the additive
#: ``demand_variation_cost``.
ORIGINAL_CHECKPOINT_KEYS = {
    "timestamp",
    "event_type",
    "hour",
    "active_resources",
    "total_expected_cost",
    "cost_delta_from_previous_hour",
    "changes_this_hour",
    "demand_variation_cost",
}

#: The eight keys a commitment-aware checkpoint adds.
COMMITMENT_CHECKPOINT_KEYS = {
    "total_on_demand_cost",
    "total_amortized_cost",
    "total_billed_cost",
    "commitment_savings",
    "ri_utilization_pct",
    "sp_utilization_pct",
    "ri_coverage_pct",
    "sp_coverage_pct",
}

LIFECYCLE_EVENTS = {"commitment_purchase", "commitment_expiration"}

TOLERANCE = 1e-6


def _scenario(
    *,
    duration_hours: int,
    commitments: list[dict[str, Any]] | None = None,
    events: list[dict[str, Any]] | None = None,
    accounts: list[dict[str, Any]] | None = None,
    baseline_resources: list[dict[str, Any]] | None = None,
    start: str = START,
) -> ScenarioConfig:
    """Build a scenario from the pieces a commitment test varies."""
    raw: dict[str, Any] = {
        "scenario_name": "commitments-ground-truth",
        "company": "Test Corp",
        "seed": 42,
        "simulation": {
            "start_date": start,
            "duration_hours": duration_hours,
            "accounts": accounts or [{"id": ACCOUNT, "name": "Production", "regions": [REGION]}],
        },
        "commitments": commitments or [],
        "scripted_events": events or [],
    }
    if baseline_resources:
        raw["baseline"] = {"resources": baseline_resources}
    return ScenarioConfig.model_validate(raw)


def _run(tmp_path: Path, scenario: ScenarioConfig, name: str = "run") -> Path:
    """Run a director with CUR 2.0 and ground truth observers."""
    out = tmp_path / name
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
    director.add_observer(
        GroundTruthObserver(
            out,
            director.world,
            director.pricing_loader,
            commitment_ledger=director.commitment_ledger,
            payer_account_ids=resolve_payer_account_ids(scenario.simulation.accounts),
        )
    )
    director.run()
    return out


def _gt_records(out: Path) -> list[dict[str, Any]]:
    """Read every ground truth JSONL record of a run, in write order."""
    records: list[dict[str, Any]] = []
    for path in sorted((out / "ground_truth").glob("*.jsonl")):
        for line in path.read_text().splitlines():
            if line.strip():
                records.append(json.loads(line))
    return records


def _checkpoints(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return only the hourly checkpoint records."""
    return [r for r in records if r.get("event_type") == "hourly_checkpoint"]


def _checkpoints_by_hour(records: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    """Index checkpoints by simulation hour."""
    return {int(r["hour"]): r for r in _checkpoints(records)}


def _timestamp(value: str) -> datetime:
    """Parse a record timestamp, treating naive values as UTC."""
    parsed = datetime.fromisoformat(value)
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def _connect(out: Path) -> tuple[duckdb.DuckDBPyConnection, str]:
    """A UTC DuckDB connection over every partition of a run's CUR 2.0 output."""
    con = duckdb.connect()
    con.execute("SET TimeZone='UTC'")
    glob = str(out / "cur2" / "data" / "BILLING_PERIOD=*" / "curgen-cur2-00001.zstd.parquet")
    return con, glob


def _scalar(out: Path, sql: str) -> Any:
    """Run one scalar query over a run's Parquet output."""
    con, glob = _connect(out)
    try:
        return con.execute(sql.format(p=glob)).fetchone()[0]  # type: ignore[union-attr]
    finally:
        con.close()


def _rows(out: Path, sql: str) -> list[tuple[Any, ...]]:
    """Run one query over a run's Parquet output."""
    con, glob = _connect(out)
    try:
        return con.execute(sql.format(p=glob)).fetchall()
    finally:
        con.close()


def _hour_bounds(hour: int) -> str:
    """A SQL predicate selecting CUR 2.0 rows billed for ``[hour, hour+1)``."""
    start = datetime(2024, 1, 1) + timedelta(hours=hour)
    end = start + timedelta(hours=1)
    return (
        f"line_item_usage_start_date >= TIMESTAMP '{start:%Y-%m-%d %H:%M:%S}' "
        f"AND line_item_usage_start_date < TIMESTAMP '{end:%Y-%m-%d %H:%M:%S}'"
    )


def _ri_config(
    *,
    name: str = "ri",
    count: int = 2,
    start_hour: int | None = None,
    duration_hours: int | None = None,
    owner_account_id: str | None = None,
    payment_option: str = "Partial Upfront",
    discount_rate: str = "0.25",
) -> dict[str, Any]:
    """A Reserved Instance entry for a scenario's ``commitments:`` block."""
    config: dict[str, Any] = {
        "type": "reserved_instance",
        "name": name,
        "region": REGION,
        "instance_type": "m5.large",
        "count": count,
        "payment_option": payment_option,
        "term": "1yr",
        "discount_rate": discount_rate,
        "owner_account_id": owner_account_id or ACCOUNT,
    }
    if start_hour is not None:
        config["start_hour"] = start_hour
    if duration_hours is not None:
        config["duration_hours"] = duration_hours
    return config


def _sp_config(
    *,
    name: str = "sp",
    hourly_commitment: str = "0.5",
    owner_account_id: str | None = None,
    discount_rate: str = "0.1",
) -> dict[str, Any]:
    """A Compute Savings Plan entry for a scenario's ``commitments:`` block."""
    return {
        "type": "savings_plan",
        "name": name,
        "offering_type": "ComputeSavingsPlans",
        "hourly_commitment": hourly_commitment,
        "payment_option": "No Upfront",
        "term": "1yr",
        "discount_rate": discount_rate,
        "owner_account_id": owner_account_id or ACCOUNT,
    }


def _baseline_ec2(
    *,
    instance_type: str = "m5.large",
    count: int = 2,
    account_id: str = ACCOUNT,
) -> dict[str, Any]:
    """A long-lived baseline EC2 resource for commitment coverage."""
    return {
        "service": "ec2",
        "instance_type": instance_type,
        "count": count,
        "account_id": account_id,
        "age_days": 30,
    }


def _purchase_ri_event(
    *,
    hour: int,
    name: str,
    count: int = 1,
    duration_hours: int | None = None,
    payment_option: str = "Partial Upfront",
    discount_rate: str = "0.25",
) -> dict[str, Any]:
    """A scripted mid-run Reserved Instance purchase."""
    event: dict[str, Any] = {
        "hour": hour,
        "action": "purchase_reserved_instance",
        "name": name,
        "count": count,
        "instance_type": "m5.large",
        "region": REGION,
        "payment_option": payment_option,
        "discount_rate": discount_rate,
    }
    if duration_hours is not None:
        event["duration_hours"] = duration_hours
    return event


def _purchase_sp_event(
    *,
    hour: int,
    name: str,
    hourly_commitment: str = "1",
    discount_rate: str = "0.1",
) -> dict[str, Any]:
    """A scripted mid-run EC2 Instance Savings Plan purchase."""
    return {
        "hour": hour,
        "action": "purchase_savings_plan",
        "name": name,
        "offering_type": "EC2InstanceSavingsPlans",
        "region": REGION,
        "instance_type_family": "m5",
        "hourly_commitment": hourly_commitment,
        "discount_rate": discount_rate,
    }


class TestUncommittedFastPath:
    """A scenario with no commitments keeps the original record shape."""

    def test_checkpoint_keys_and_event_types_are_unchanged(self, tmp_path: Path) -> None:
        scenario = _scenario(
            duration_hours=12,
            events=[
                {"hour": 0, "action": "launch_instances", "count": 1, "instance_type": "m5.large"},
                {"hour": 6, "action": "terminate_instances", "count": 1},
            ],
        )
        out = _run(tmp_path, scenario)
        records = _gt_records(out)

        checkpoints = _checkpoints(records)
        assert len(checkpoints) == 12
        for checkpoint in checkpoints:
            assert set(checkpoint) == ORIGINAL_CHECKPOINT_KEYS, (
                f"hour {checkpoint['hour']} changed the uncommitted checkpoint shape: "
                f"extra={set(checkpoint) - ORIGINAL_CHECKPOINT_KEYS}, "
                f"missing={ORIGINAL_CHECKPOINT_KEYS - set(checkpoint)}"
            )

        assert not [r for r in records if r.get("event_type") in LIFECYCLE_EVENTS]


class TestCommitmentLifecycleEvents:
    """Purchases and expiries are reported once, at the hour they happen."""

    def test_baseline_commitments_emit_no_lifecycle_events(self, tmp_path: Path) -> None:
        """A commitment held before the run has no purchase or expiry inside it."""
        scenario = _scenario(
            duration_hours=10,
            baseline_resources=[_baseline_ec2(count=2)],
            commitments=[_ri_config(name="baseline-ri"), _sp_config(name="baseline-sp")],
        )
        out = _run(tmp_path, scenario)
        records = _gt_records(out)

        assert _checkpoints(records), "the run produced no checkpoints"
        lifecycle = [r for r in records if r.get("event_type") in LIFECYCLE_EVENTS]
        assert lifecycle == []

    def test_scripted_purchases_emit_one_event_each_with_metadata(self, tmp_path: Path) -> None:
        scenario = _scenario(
            duration_hours=10,
            baseline_resources=[_baseline_ec2(count=2)],
            events=[
                _purchase_ri_event(hour=2, name="midrun-ri", count=1),
                _purchase_sp_event(hour=3, name="midrun-sp", hourly_commitment="1"),
            ],
        )
        out = _run(tmp_path, scenario)
        records = _gt_records(out)

        purchases = {
            (r["commitment_family"], r["commitment_name"]): r
            for r in records
            if r.get("event_type") == "commitment_purchase"
        }
        assert set(purchases) == {
            ("reserved_instance", "midrun-ri"),
            ("savings_plan", "midrun-sp"),
        }

        ri = purchases[("reserved_instance", "midrun-ri")]
        assert _timestamp(ri["timestamp"]) == T0 + timedelta(hours=2)
        assert ri["commitment_arn"].startswith("arn:aws:ec2:")
        assert ri["owner_account_id"] == ACCOUNT
        assert ri["term"] == "1yr"
        assert ri["payment_option"] == "Partial Upfront"
        assert ri["cause"] == "scripted_event"
        assert isinstance(ri["start_time"], str) and ri["start_time"]
        assert isinstance(ri["end_time"], str) and ri["end_time"]
        assert _timestamp(ri["start_time"]) == T0 + timedelta(hours=2)
        assert _timestamp(ri["end_time"]) > _timestamp(ri["start_time"])
        assert ri["service"] == "ec2"
        assert ri["region"] == REGION
        assert ri["instance_type"] == "m5.large"
        assert ri["count"] == 1
        assert ri["scope"] == "Region"
        assert ri["offering_class"] == "standard"

        sp = purchases[("savings_plan", "midrun-sp")]
        assert _timestamp(sp["timestamp"]) == T0 + timedelta(hours=3)
        assert sp["commitment_arn"].startswith("arn:aws:savingsplans:")
        assert sp["owner_account_id"] == ACCOUNT
        assert sp["term"] == "1yr"
        assert sp["payment_option"] == "No Upfront"
        assert sp["cause"] == "scripted_event"
        assert _timestamp(sp["start_time"]) == T0 + timedelta(hours=3)
        assert _timestamp(sp["end_time"]) > _timestamp(sp["start_time"])
        assert sp["offering_type"] == "EC2InstanceSavingsPlans"
        assert float(sp["hourly_commitment"]) == pytest.approx(1.0)
        assert sp["region"] == REGION
        assert sp["instance_type_family"] == "m5"

    def test_scripted_expiry_is_reported_once_not_twice(self, tmp_path: Path) -> None:
        """The boundary scan must not re-report a scripted expiry."""
        scenario = _scenario(
            duration_hours=10,
            baseline_resources=[_baseline_ec2(count=2)],
            events=[
                _purchase_ri_event(hour=2, name="ephemeral-ri"),
                {"hour": 5, "action": "expire_commitment", "name": "ephemeral-ri"},
            ],
        )
        out = _run(tmp_path, scenario)
        records = _gt_records(out)

        purchases = [
            r
            for r in records
            if r.get("event_type") == "commitment_purchase"
            and r.get("commitment_name") == "ephemeral-ri"
        ]
        assert len(purchases) == 1
        commitment_id = purchases[0]["commitment_id"]

        expirations = [
            r
            for r in records
            if r.get("event_type") == "commitment_expiration"
            and r.get("commitment_id") == commitment_id
        ]
        assert len(expirations) == 1, (
            "a scripted expiry was reported more than once -- the boundary scan "
            f"did not dedupe: {len(expirations)} records"
        )
        assert _timestamp(expirations[0]["timestamp"]) == T0 + timedelta(hours=5)

    def test_natural_expiry_is_reported_once_at_the_boundary(self, tmp_path: Path) -> None:
        scenario = _scenario(
            duration_hours=10,
            baseline_resources=[_baseline_ec2(count=2)],
            events=[_purchase_ri_event(hour=2, name="short-ri", duration_hours=3)],
        )
        out = _run(tmp_path, scenario)
        records = _gt_records(out)

        purchases = [
            r
            for r in records
            if r.get("event_type") == "commitment_purchase"
            and r.get("commitment_name") == "short-ri"
        ]
        assert len(purchases) == 1
        commitment_id = purchases[0]["commitment_id"]

        expirations = [
            r
            for r in records
            if r.get("event_type") == "commitment_expiration"
            and r.get("commitment_id") == commitment_id
        ]
        assert len(expirations) == 1
        assert _timestamp(expirations[0]["timestamp"]) == T0 + timedelta(hours=5)
        assert expirations[0]["commitment_name"] == "short-ri"


def _reconciliation_scenario() -> ScenarioConfig:
    """RI + SP + consolidated billing + Fargate Spot + a mid-run RI expiry."""
    accounts = [
        {"id": ACCOUNT, "name": "Management", "regions": [REGION]},
        {
            "id": MEMBER_ACCOUNT,
            "name": "Member",
            "regions": [REGION],
            "payer_account_id": ACCOUNT,
        },
    ]
    return _scenario(
        duration_hours=12,
        accounts=accounts,
        baseline_resources=[
            {
                "service": "ec2",
                "instance_type": "m5.large",
                "count": 1,
                "account_id": ACCOUNT,
                "age_days": 30,
            },
            {
                "service": "ec2",
                "instance_type": "m5.large",
                "count": 1,
                "account_id": MEMBER_ACCOUNT,
                "age_days": 30,
            },
            {
                "service": "ec2",
                "instance_type": "c5.xlarge",
                "count": 6,
                "account_id": MEMBER_ACCOUNT,
                "age_days": 30,
            },
            {
                "service": "ebs",
                "volume_type": "gp3",
                "size_gb": 200,
                "account_id": MEMBER_ACCOUNT,
                "age_days": 30,
            },
        ],
        commitments=[
            _ri_config(
                name="ri-expiring",
                count=2,
                start_hour=0,
                duration_hours=6,
                owner_account_id=ACCOUNT,
            ),
            _sp_config(name="sp", hourly_commitment="0.5", owner_account_id=ACCOUNT),
        ],
        events=[
            {
                "hour": 0,
                "action": "run_ecs_tasks",
                "count": 2,
                "launch_type": "FARGATE_SPOT",
                "cpu": "1024",
                "memory": "2048",
                "cluster_name": "c1",
                "task_definition": "t:1",
            },
            {
                "hour": 0,
                "action": "run_ecs_tasks",
                "count": 2,
                "launch_type": "FARGATE",
                "cpu": "1024",
                "memory": "2048",
                "cluster_name": "c1",
                "task_definition": "t:1",
            },
        ],
    )


@pytest.fixture(scope="module")
def reconciled_run(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Run the mixed commitment scenario once and share its output."""
    return _run(tmp_path_factory.mktemp("reconciled"), _reconciliation_scenario())


class TestHourlyCheckpointReconciliation:
    """Commitment-aware checkpoints agree with themselves and with CUR 2.0."""

    def test_keys_and_every_hour_identities(self, reconciled_run: Path) -> None:
        records = _gt_records(reconciled_run)
        checkpoints = _checkpoints(records)

        assert len(checkpoints) == 12
        expected_keys = ORIGINAL_CHECKPOINT_KEYS | COMMITMENT_CHECKPOINT_KEYS
        for checkpoint in checkpoints:
            assert set(checkpoint) == expected_keys, (
                f"hour {checkpoint['hour']} checkpoint keys differ: "
                f"extra={set(checkpoint) - expected_keys}, "
                f"missing={expected_keys - set(checkpoint)}"
            )

            on_demand = float(checkpoint["total_on_demand_cost"])
            amortized = float(checkpoint["total_amortized_cost"])
            assert abs(float(checkpoint["total_expected_cost"]) - amortized) < 1e-12
            assert abs(float(checkpoint["commitment_savings"]) - (on_demand - amortized)) < 1e-9

    def test_whole_run_totals_reconcile_with_cur2(self, reconciled_run: Path) -> None:
        checkpoints = _checkpoints(_gt_records(reconciled_run))
        gt_on_demand = sum(float(c["total_on_demand_cost"]) for c in checkpoints)
        gt_billed = sum(float(c["total_billed_cost"]) for c in checkpoints)
        gt_amortized = sum(float(c["total_amortized_cost"]) for c in checkpoints)

        cur_on_demand = _scalar(
            reconciled_run,
            "SELECT sum(pricing_public_on_demand_cost) FROM read_parquet('{p}')",
        )
        cur_billed = _scalar(
            reconciled_run,
            "SELECT sum(line_item_unblended_cost) FROM read_parquet('{p}')",
        )
        cur_amortized = _scalar(
            reconciled_run,
            """
            SELECT SUM(CASE line_item_line_item_type
                         WHEN 'Usage' THEN line_item_unblended_cost
                         WHEN 'DiscountedUsage' THEN reservation_effective_cost
                         WHEN 'SavingsPlanCoveredUsage'
                              THEN savings_plan_savings_plan_effective_cost
                         WHEN 'RIFee' THEN reservation_unused_recurring_fee
                                           + reservation_unused_amortized_upfront_fee_for_billing_period
                         WHEN 'SavingsPlanRecurringFee'
                              THEN savings_plan_total_commitment_to_date
                                   - savings_plan_used_commitment
                         ELSE 0 END)
            FROM read_parquet('{p}')
            """,
        )

        assert abs(gt_on_demand - cur_on_demand) < TOLERANCE
        assert abs(gt_billed - cur_billed) < TOLERANCE
        assert abs(gt_amortized - cur_amortized) < TOLERANCE

    def test_ri_expires_exactly_once_at_hour_six(self, reconciled_run: Path) -> None:
        expirations = [
            r for r in _gt_records(reconciled_run) if r.get("event_type") == "commitment_expiration"
        ]
        assert len(expirations) == 1
        expiry = expirations[0]
        assert expiry["commitment_name"] == "ri-expiring"
        assert expiry["commitment_family"] == "reserved_instance"
        assert _timestamp(expiry["timestamp"]) == T0 + timedelta(hours=6)

    def test_expiry_causes_a_positive_spike_at_hour_six(self, reconciled_run: Path) -> None:
        checkpoints = _checkpoints_by_hour(_gt_records(reconciled_run))

        covered_eff_h5 = _scalar(
            reconciled_run,
            f"""
            SELECT sum(reservation_effective_cost) FROM read_parquet('{{p}}')
            WHERE line_item_line_item_type = 'DiscountedUsage'
              AND {_hour_bounds(5)}
            """,
        )
        # After the RI expires the two m5.large hours shift out of RI coverage.
        # The Compute Savings Plan is already fully spent on the c5/Fargate
        # usage before that, so it merely re-shuffles which eligible rows it
        # covers; its effective cost stays at the full commitment. The whole
        # spike is therefore the reserved hours' on-demand cost minus the
        # effective cost the RI billed for them at hour 5.
        od_rate = _scalar(
            reconciled_run,
            f"""
            SELECT max(pricing_public_on_demand_rate) FROM read_parquet('{{p}}')
            WHERE product_instance_type = 'm5.large'
              AND {_hour_bounds(6)}
            """,
        )
        expected_spike = float(od_rate) * 2 - float(covered_eff_h5)

        assert expected_spike > 0.0
        assert (
            abs(float(checkpoints[6]["cost_delta_from_previous_hour"]) - expected_spike) < TOLERANCE
        )
        amortized_change = float(checkpoints[6]["total_amortized_cost"]) - float(
            checkpoints[5]["total_amortized_cost"]
        )
        assert abs(amortized_change - expected_spike) < TOLERANCE

    def test_utilization_and_coverage_match_cur2_at_hour_one(self, reconciled_run: Path) -> None:
        checkpoints = _checkpoints_by_hour(_gt_records(reconciled_run))
        hour_one = checkpoints[1]

        # Two reserved m5.large hours are consumed in full, and the 0.5 plan is
        # exhausted by six c5.xlarge hours plus two Fargate tasks.
        assert abs(float(hour_one["ri_utilization_pct"]) - 100.0) < 1e-9
        assert abs(float(hour_one["sp_utilization_pct"]) - 100.0) < 1e-9

        ri_coverage, sp_coverage = _rows(
            reconciled_run,
            f"""
            SELECT
              sum(CASE WHEN line_item_line_item_type = 'DiscountedUsage'
                       THEN pricing_public_on_demand_cost ELSE 0 END)
                / sum(pricing_public_on_demand_cost) * 100,
              sum(CASE WHEN line_item_line_item_type = 'SavingsPlanCoveredUsage'
                       THEN pricing_public_on_demand_cost ELSE 0 END)
                / sum(pricing_public_on_demand_cost) * 100
            FROM read_parquet('{{p}}')
            WHERE {_hour_bounds(1)}
            """,
        )[0]
        assert abs(float(hour_one["ri_coverage_pct"]) - float(ri_coverage)) < 1e-9
        assert abs(float(hour_one["sp_coverage_pct"]) - float(sp_coverage)) < 1e-9

    def test_fargate_spot_is_never_commitment_covered(self, reconciled_run: Path) -> None:
        # Literal invariant: no Spot-labelled usage type may be covered.
        spot_typelike = _rows(
            reconciled_run,
            """
            SELECT DISTINCT line_item_line_item_type FROM read_parquet('{p}')
            WHERE line_item_usage_type ILIKE '%spot%'
            """,
        )
        assert {row[0] for row in spot_typelike} <= {"Usage"}

        # Fargate Spot bills the same usage type as on-demand Fargate, so the
        # Spot rows are identified by their published Spot rate instead. They
        # must all remain Usage: never DiscountedUsage or SavingsPlanCoveredUsage.
        spot_rate = float(
            PricingLoader()
            .price_ecs_fargate(cpu="1024", memory="2048", region=REGION, spot=True)[0]
            .rate
        )
        rendered = _rows(
            reconciled_run,
            """
            SELECT DISTINCT line_item_line_item_type, pricing_public_on_demand_rate
            FROM read_parquet('{p}')
            WHERE line_item_product_code = 'AmazonECS'
              AND line_item_usage_type LIKE 'Fargate-vCPU-Hours%'
            """,
        )
        spot_rows = {
            line_item_type
            for line_item_type, rate in rendered
            if rate is not None and float(rate) == pytest.approx(spot_rate)
        }
        assert spot_rows == {"Usage"}, (
            "Fargate Spot usage was covered by a commitment: "
            f"render types at the Spot rate were {sorted(spot_rows)}"
        )
