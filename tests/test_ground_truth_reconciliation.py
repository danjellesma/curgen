"""The answer key must reconcile with itself: per-event deltas vs. checkpoints.

Ground truth writes two record shapes. ``state_change`` carries a signed
``cost_delta`` for one event; ``hourly_checkpoint`` carries an absolute
``total_expected_cost`` recomputed from scratch each hour. Those are independent
routes to the same fact, which makes their agreement checkable:

    baseline_total + sum(cost_delta for events up to hour H) == total_expected_cost(H)

``baseline_total`` is recoverable from the output without any new plumbing --
the director primes ``previous_hour_cost`` with the baseline cost, so the hour-0
checkpoint's ``cost_delta_from_previous_hour`` is ``total(0) - baseline_total``.

The invariant holds *through the last checkpoint*. Events inside the final hour
land after it, which is correct rather than a violation: the run ends before
another boundary arrives, so no later total exists to disagree with. Their cost
is reconciled independently against the final bill by
``tests/test_duckdb_reconciliation.py``.

This is the guard for a bug class that shipped undetected for a long time.
``_calculate_cost_delta`` used to decide billability from the base
``ResourceState`` alone, via a hardcoded ``{RUNNING, ACTIVE}``. That set is
actually correct about base states -- every service's billable base state is
one of those two -- so the bug was invisible from base-state reasoning alone.
What it missed was the sub-state dimension 18 of 20 services also require:

- ``modify_volume`` re-prices without changing billability, so five events in
  ``ec2_ebs_lifecycle`` recorded a flat ``0.0`` where cost genuinely rose.
- ``scale_eks_nodegroup`` / ``update_opensearch_domain`` /
  ``modify_elasticache_cluster`` passed a synthetic ``UPDATING`` state the
  resource never took, emitting a spurious ``-cost`` that the completing
  transition never cancelled. A scale cycle permanently lost that cost.
- ECS services flipped billability (``running_count`` 0 -> desired) with no
  notification at all, so 25 services in ``production_realistic_full`` billed
  with no delta recorded anywhere. That single gap was 100% of the residual.

Measured worst-case residual per scenario, before and after the fix:

    scenario                          before      after
    ec2_ebs_lifecycle                2.972603   0.000000
    full_lifecycle_test              2.672329   0.000000
    production_realistic_full       17.068527   0.000000
    cost_change_detection            0.000000   0.000000
    mid_size_saas / saas_startup     0.000000   0.000000

The three EC2-only scenarios reconciled even while the bug was live, which is
exactly why it survived: the existing suite reconciled checkpoints against CUR
2.0 (both derived from the same ledger, so they agreed) and never reconciled
the event stream against the checkpoints.

Every non-``slow`` shipped scenario is asserted exact. Scale scenarios are
marked ``slow`` and run in ``make test``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from curgen.director import FluxDirector
from curgen.observers.cur2 import CUR2Observer
from curgen.observers.ground_truth import GroundTruthObserver
from curgen.scenario import load_scenario

SCENARIOS_DIR = Path(__file__).parent.parent / "scenarios"

#: Non-scale scenarios. Every one is asserted to reconcile exactly.
#: ``large_multi_service`` is included rather than filed under ``scale/``
#: because it is the only scenario exercising ECS, EKS nodegroup scaling and
#: OpenSearch updates together -- the transitions whose deltas were wrong.
SCENARIOS = [
    "archetypes/mid_size_saas.yaml",
    "archetypes/saas_startup.yaml",
    "production_realistic_full.yaml",
    "teaching/attribution_shift.yaml",
    "teaching/baseline_example.yaml",
    "teaching/consolidated_billing.yaml",
    "teaching/cost_change_detection.yaml",
    "teaching/cost_spike_scenarios.yaml",
    "teaching/ec2_ebs_lifecycle.yaml",
    "teaching/full_lifecycle_test.yaml",
    "teaching/multi_account_simple.yaml",
    "teaching/multi_region.yaml",
    "teaching/short_lived_resources.yaml",
    "teaching/simple_lifecycle.yaml",
    "teaching/stochastic_ec2.yaml",
    "teaching/stochastic_simple.yaml",
    "scale/large_multi_service.yaml",
]

#: Absolute tolerance. Costs are float sums over thousands of hourly rates, so
#: exact equality is not available; this is ~1e-9 relative on a $200 total and
#: still four orders of magnitude tighter than any cost that actually moved.
TOLERANCE = 1e-6


def _run_scenario(scenario_relpath: str, output_dir: Path) -> list[dict[str, Any]]:
    """Run one scenario with both observers and return its ground-truth records."""
    scenario_path = SCENARIOS_DIR / scenario_relpath
    scenario = load_scenario(str(scenario_path))

    director = FluxDirector(
        scenario=scenario,
        output_dir=output_dir,
        scenario_path=str(scenario_path),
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

    records: list[dict[str, Any]] = []
    for path in sorted((output_dir / "ground_truth").glob("*.jsonl")):
        for line in path.read_text().splitlines():
            if line.strip():
                records.append(json.loads(line))
    return records


def _reconciliation_errors(records: list[dict[str, Any]]) -> list[str]:
    """Return a description of every hour where deltas and checkpoints disagree.

    Empty when the answer key is internally consistent at every checkpoint.
    """
    checkpoints = [r for r in records if r.get("event_type") == "hourly_checkpoint"]
    if not checkpoints:
        return ["no hourly_checkpoint records were written"]

    # Recover the baseline total the director primed previous_hour_cost with.
    first = checkpoints[0]
    baseline_total = float(first["total_expected_cost"]) - float(
        first["cost_delta_from_previous_hour"]
    )

    deltas = [r for r in records if r.get("event_type") == "state_change"]
    errors: list[str] = []
    cumulative = 0.0
    index = 0

    for checkpoint in checkpoints:
        timestamp = checkpoint["timestamp"]
        while index < len(deltas) and deltas[index]["timestamp"] <= timestamp:
            cumulative += float(deltas[index]["cost_delta"])
            index += 1
        expected = baseline_total + cumulative
        actual = float(checkpoint["total_expected_cost"])
        if abs(expected - actual) > TOLERANCE:
            errors.append(
                f"hour {checkpoint['hour']} ({timestamp}): "
                f"baseline {baseline_total:.6f} + cumulative deltas {cumulative:.6f} "
                f"= {expected:.6f}, but checkpoint reports {actual:.6f} "
                f"(off by {expected - actual:+.6f})"
            )

    return errors


class TestGroundTruthSelfConsistency:
    """Per-event deltas must integrate to the checkpoint totals."""

    @pytest.mark.parametrize("scenario_relpath", SCENARIOS)
    def test_deltas_reconcile_with_checkpoints(self, scenario_relpath: str, tmp_path: Path) -> None:
        """baseline + sum(cost_delta) == total_expected_cost at every hour."""
        records = _run_scenario(scenario_relpath, tmp_path)

        errors = _reconciliation_errors(records)
        assert not errors, (
            f"{scenario_relpath}: ground truth does not reconcile with itself. "
            "Per-event cost_delta records disagree with the hourly checkpoints, "
            "so the answer key cannot be used to validate cost-change detection. "
            "Likely a priced mutation that changes cost without notifying "
            "observers, or a delta computed from base state instead of "
            "is_billable().\n  "
            + "\n  ".join(errors[:10])
            + (f"\n  ... and {len(errors) - 10} more" if len(errors) > 10 else "")
        )

    @pytest.mark.parametrize("scenario_relpath", SCENARIOS)
    def test_every_scenario_writes_both_record_shapes(
        self, scenario_relpath: str, tmp_path: Path
    ) -> None:
        """A scenario that emits no deltas would reconcile vacuously.

        ``simple_lifecycle`` and friends do both, but a scenario that silently
        stopped producing ``state_change`` records would pass the reconciliation
        above while being useless as an answer key.
        """
        records = _run_scenario(scenario_relpath, tmp_path)

        shapes = {r.get("event_type") for r in records}
        assert "hourly_checkpoint" in shapes, f"{scenario_relpath}: no checkpoints written"
        assert "state_change" in shapes, f"{scenario_relpath}: no cost_delta records written"


class TestScenariosRunAsWritten:
    """Every shipped scenario's scripted events do what they say.

    A refused action or a zero-match event means part of the scenario silently
    did nothing, so the answer key describes a run that did not happen.
    Before selectors were scoped to the action's
    resource type, ``large_multi_service`` alone had 341 refused targets.
    Pricing fallbacks are deliberately not asserted here: they are a known,
    tracked gap, not a scenario authoring error.
    """

    @pytest.mark.parametrize("scenario_relpath", SCENARIOS)
    def test_no_refused_or_zero_match_events(self, scenario_relpath: str, tmp_path: Path) -> None:
        scenario_path = SCENARIOS_DIR / scenario_relpath
        director = FluxDirector(
            scenario=load_scenario(str(scenario_path)),
            output_dir=tmp_path,
            scenario_path=str(scenario_path),
        )
        director.run()

        assert director.zero_match_events == [], scenario_relpath
        assert director.refused_actions == [], (
            f"{scenario_relpath}: {len(director.refused_actions)} refused actions, first: "
            f"{director.refused_actions[:3]}"
        )
