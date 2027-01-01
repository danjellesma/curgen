"""The answer key must reconcile with itself: per-event deltas vs. checkpoints.

Ground truth writes two record shapes. ``state_change`` carries a signed
``cost_delta`` for one event; ``hourly_checkpoint`` carries an absolute
``total_expected_cost`` recomputed from scratch each hour. Those are independent
routes to the same fact, which makes their agreement checkable:

    baseline_total + sum(cost_delta for events up to hour H) == total_expected_cost(H)

``baseline_total`` is recoverable from the output: the director primes
``previous_hour_cost`` with the baseline cost, so the hour-0 checkpoint's
``cost_delta_from_previous_hour`` is ``total(0) - baseline_total``. An hour that bills
something once, such as an S3 early delete, adds its ``one_time_cost`` on the right.

It catches a priced mutation that never notifies observers, and a delta computed
from base state instead of ``is_billable()``. Comparing checkpoints with CUR 2.0
catches neither, because both derive from the same ledger.

The invariant holds through the last checkpoint. Events inside the final hour
land after it, and ``tests/test_duckdb_reconciliation.py`` reconciles their cost
against the bill.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from curgen.director import FluxDirector
from curgen.observers.cur2 import CUR2Observer
from curgen.observers.ground_truth import GroundTruthObserver
from curgen.scenario import load_scenario

SCENARIOS_DIR = Path(__file__).parent.parent / "scenarios"

#: Every teaching and archetype scenario, found on disk so a new one is covered
#: without being listed. ``large_multi_service`` is the only scale scenario here:
#: it alone exercises ECS, EKS node group scaling and OpenSearch updates together.
SCENARIOS = [
    *sorted(
        path.relative_to(SCENARIOS_DIR).as_posix()
        for folder in ("archetypes", "teaching")
        for path in (SCENARIOS_DIR / folder).glob("*.yaml")
    ),
    "production_realistic_full.yaml",
    "scale/large_multi_service.yaml",
]

#: Fixed fleets with no events, so nothing ever changes.
EVENTLESS_SCENARIOS = {"teaching/support_plans.yaml"}

#: Absolute tolerance. Costs are float sums over thousands of hourly rates, so
#: exact equality is not available; this is ~1e-9 relative on a $200 total and
#: still four orders of magnitude tighter than any cost that actually moved.
TOLERANCE = 1e-6


@dataclass(frozen=True)
class _Run:
    """One scenario's ground-truth records plus what its director refused or skipped."""

    records: list[dict[str, Any]]
    zero_match_events: list[Any]
    refused_actions: list[Any]


def _run_scenario(scenario_relpath: str, output_dir: Path) -> _Run:
    """Run one scenario with both observers.

    Every check in this module reads the same run. Observers only read world
    state (the Director-Observer contract), so the refusal and zero-match lists
    are the same as in an observer-free run.
    """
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
    return _Run(
        records=records,
        zero_match_events=list(director.zero_match_events),
        refused_actions=list(director.refused_actions),
    )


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
        # A one-time charge is part of its own hour only, so it has no cost_delta.
        one_time = float(checkpoint.get("one_time_cost", 0.0))
        timestamp = checkpoint["timestamp"]
        while index < len(deltas) and deltas[index]["timestamp"] <= timestamp:
            cumulative += float(deltas[index]["cost_delta"])
            index += 1
        expected = baseline_total + cumulative + one_time
        actual = float(checkpoint["total_expected_cost"])
        if abs(expected - actual) > TOLERANCE:
            errors.append(
                f"hour {checkpoint['hour']} ({timestamp}): "
                f"baseline {baseline_total:.6f} + cumulative deltas {cumulative:.6f} "
                f"= {expected:.6f}, but checkpoint reports {actual:.6f} "
                f"(off by {expected - actual:+.6f})"
            )

    return errors


@pytest.mark.parametrize("scenario_relpath", SCENARIOS)
def test_scenario_answer_key_is_sound(scenario_relpath: str, tmp_path: Path) -> None:
    """One run per scenario, three checks on it.

    They share one test so that each scenario is simulated once on any worker layout.
    """
    run = _run_scenario(scenario_relpath, tmp_path)

    # 1. Both record shapes are written. A scenario that emits no deltas would
    # reconcile vacuously: one that silently stopped producing state_change
    # records would pass check 2 while being useless as an answer key.
    shapes = {r.get("event_type") for r in run.records}
    assert "hourly_checkpoint" in shapes, f"{scenario_relpath}: no checkpoints written"
    assert ("state_change" in shapes) == (scenario_relpath not in EVENTLESS_SCENARIOS), (
        f"{scenario_relpath}: wrote {shapes}"
    )

    # 2. Per-event deltas integrate to the checkpoint totals:
    # baseline + sum(cost_delta) == total_expected_cost at every hour.
    errors = _reconciliation_errors(run.records)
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

    # 3. Every scripted event does what it says. A refused action or a
    # zero-match event means part of the scenario silently did nothing, so the
    # answer key describes a run that did not happen.
    # Pricing fallbacks are deliberately not asserted: they are a known, tracked
    # gap, not a scenario authoring error.
    assert run.zero_match_events == [], scenario_relpath
    assert run.refused_actions == [], (
        f"{scenario_relpath}: {len(run.refused_actions)} refused actions, first: "
        f"{run.refused_actions[:3]}"
    )
