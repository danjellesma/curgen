"""Regression gate for ISSUE-05: ground truth ignores is_billable() sub-state rules.

``GroundTruthObserver._calculate_total_expected_cost()``
(``src/curgen/observers/ground_truth.py``) sums the hourly cost of every
resource whose base ``ResourceState`` is ``RUNNING`` or ``ACTIVE``. That is
not the same rule CUR 2.0 uses: the interval ledger
(``src/curgen/billing_interval.py``) gates every interval through
``is_billable()``, which additionally checks service-specific sub-state
fields (``cloudfront_state``/``enabled``, ``kms_state``, ``nat_state``,
etc. -- see the ``is_billable()`` docstring for the full list). Ground
truth is CURGen's whole premise ("the known answer"), so whenever the two
rules disagree, ground truth silently over-counts.

This was confirmed to reproduce for CloudFront: ``disable_cloudfront_distribution``
(``director.py``) moves ``cloudfront_state`` from ``DEPLOYED`` to
``DISABLING``/``DISABLED`` and sets ``enabled = False``, but never touches
the base ``resource.state``, which stays ``ACTIVE`` for the rest of the
simulation. ``is_billable()`` correctly excludes it from that point on;
``_calculate_total_expected_cost()`` does not, so ground truth keeps
reporting the distribution's hourly cost forever after it stops billing.

Two other candidates from the ISSUE-05 report were checked and do **not**
reproduce -- see the module-level notes on each test below.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from curgen.billing_interval import is_billable
from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.models import CloudFrontDistributionResource, CloudFrontState, ResourceState
from curgen.observers.cur2 import CUR2Observer
from curgen.observers.ground_truth import GroundTruthObserver
from curgen.pricing import PricingLoader
from curgen.scenario import (
    AccountConfig,
    ScenarioConfig,
    ScriptedEvent,
    SimulationConfig,
)
from curgen.world import WorldState

ACCOUNT_ID = "123456789012"
ACCOUNT_NAME = "Production"
REGION = "us-east-1"
T0 = datetime(2024, 1, 1, 0, 0, 0)


def make_scenario() -> ScenarioConfig:
    """Build the in-process scenario used to exercise the divergence.

    Hour 0 creates an ECS cluster (control-plane-free, never billable) and a
    CloudFront distribution (deploys within 60-180 simulated seconds, well
    before the hour-1 boundary). Hour 3 disables the distribution: this is
    the moment CUR and ground truth start disagreeing.
    """
    return ScenarioConfig(
        scenario_name="ISSUE-05 billability divergence",
        version="1.0",
        company="Test Corp",
        seed=42,
        simulation=SimulationConfig(
            start_date=T0,
            duration_hours=8,
            accounts=[AccountConfig(id=ACCOUNT_ID, name=ACCOUNT_NAME, regions=[REGION])],
        ),
        scripted_events=[
            ScriptedEvent(
                hour=0,
                action="create_ecs_clusters",
                count=1,
                cluster_name="issue05-cluster",
            ),
            ScriptedEvent(
                hour=0,
                action="create_cloudfront_distributions",
                count=1,
                price_class="PriceClass_All",
                data_transfer_gb=100.0,
            ),
            ScriptedEvent(
                hour=3,
                action="disable_cloudfront_distributions",
                selector="resource_type=cloudfront",
            ),
        ],
    )


def run_simulation(scenario: ScenarioConfig, output_dir: Path) -> FluxDirector:
    """Run `scenario` with CUR and ground truth observers, writing directly into `output_dir`.

    Follows the construction pattern documented in the module docstring of
    tests/test_golden.py and used by tests/test_scale.py::run_scale_simulation
    -- constructing FluxDirector in Python rather than the CLI avoids the
    nested `<scenario>_<timestamp>/` run directory `cli.py` creates.
    """
    director = FluxDirector(scenario=scenario, output_dir=output_dir)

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
    return director


def load_ground_truth_checkpoints(output_dir: Path) -> list[dict]:
    """Load hourly_checkpoint records from the ground_truth JSONL files, sorted by timestamp."""
    import json

    checkpoints: list[dict] = []
    for f in sorted((output_dir / "ground_truth").glob("*.jsonl")):
        for line in f.read_text().strip().split("\n"):
            if not line:
                continue
            rec = json.loads(line)
            if rec.get("event_type") == "hourly_checkpoint":
                checkpoints.append(rec)
    checkpoints.sort(key=lambda r: r["timestamp"])
    return checkpoints


def load_cur_total_by_hour(output_dir: Path) -> dict[str, float]:
    """Sum CUR 2.0 unblended cost per `line_item_usage_start_date`.

    A ground-truth checkpoint at hour T corresponds to CUR rows with
    `line_item_usage_start_date == T` (same hour, not shifted) -- confirmed
    against tests/test_cross_observer_consistency.py::test_hourly_cur_total_approximates_ground_truth.
    """
    from collections import defaultdict

    rows = read_cur2_table(output_dir).to_pylist()

    totals: dict[str, float] = defaultdict(float)
    for row in rows:
        key = row["line_item_usage_start_date"].replace(tzinfo=None).isoformat()
        totals[key] += float(row.get("line_item_unblended_cost") or 0.0)
    return totals


def test_ground_truth_reconciles_with_cur_after_cloudfront_disable(tmp_path: Path) -> None:
    """GT hourly total should match the CUR total for the same hour, every hour.

    It does for hours 0-2. From hour 3 onward -- once the CloudFront
    distribution is disabled -- ground truth keeps counting its hourly cost
    while CUR (via is_billable()) correctly drops it, so the two diverge by
    exactly the distribution's hourly cost for the rest of the run.
    """
    scenario = make_scenario()
    director = run_simulation(scenario, tmp_path)
    assert director.current_hour == director.total_hours - 1

    checkpoints = load_ground_truth_checkpoints(tmp_path)
    cur_by_hour = load_cur_total_by_hour(tmp_path)
    assert checkpoints, "expected at least one ground-truth hourly checkpoint"

    mismatches = []
    for rec in checkpoints:
        gt_total = rec["total_expected_cost"]
        cur_total = cur_by_hour.get(rec["timestamp"], 0.0)
        if abs(gt_total - cur_total) > 1e-9:
            mismatches.append((rec["hour"], rec["timestamp"], gt_total, cur_total))

    assert not mismatches, (
        "Ground truth total_expected_cost diverges from the CUR total for the "
        f"same hour at {len(mismatches)} checkpoint(s): "
        f"{[(h, ts, f'gt={gt:.6f}', f'cur={cur:.6f}') for h, ts, gt, cur in mismatches]}"
    )


def test_calculate_total_expected_cost_excludes_disabled_cloudfront(tmp_path: Path) -> None:
    """Direct, cheap pin on the mechanism: a disabled CloudFront distribution.

    Constructed with base ``state=ACTIVE`` (as a real disabled distribution
    stays, per ``disable_cloudfront_distribution`` in director.py) but
    ``cloudfront_state=DISABLED`` and ``enabled=False``. ``is_billable()``
    rejects it (requires DEPLOYED + enabled); ``_calculate_total_expected_cost()``
    only looks at the base state, so it should contribute 0.0 and currently
    contributes its full hourly price instead.

    Note: the ISSUE-05 report also suggested an ECS cluster as the "cheap,
    direct" example. That does NOT reproduce here: `_get_hourly_cost()` in
    ground_truth.py has no branch for `ECSClusterResource` at all (nor does
    `pricing.py` define a price for one), so an ECS cluster contributes
    0.0 in ground truth unconditionally -- correct by construction, not
    because billability is checked. A strict-xfail against that resource
    type would XPASS and fail this test suite, so it's omitted here in
    favor of CloudFront, which has a nonzero price and genuinely diverges.
    """
    resource = CloudFrontDistributionResource(
        id="arn:aws:cloudfront::123456789012:distribution/DISABLED1",
        account_id=ACCOUNT_ID,
        region=REGION,
        state=ResourceState.ACTIVE,
        created_at=T0,
        distribution_id="DISABLED1",
        distribution_arn="arn:aws:cloudfront::123456789012:distribution/DISABLED1",
        domain_name="d111111abcdef8.cloudfront.net",
        origin_domain="origin-disabled1.example.com",
        enabled=False,
        cloudfront_state=CloudFrontState.DISABLED,
        monthly_requests=1_000_000,
        data_transfer_gb=100.0,
    )
    assert is_billable(resource) is False, "fixture setup: resource must be non-billable"

    world = WorldState(seed=42)
    world.add_resource(resource)

    observer = GroundTruthObserver(
        output_dir=tmp_path,
        world_state=world,
        pricing_loader=PricingLoader(),
    )

    total = observer._calculate_total_expected_cost()  # noqa: SLF001

    assert total == 0.0, (
        f"expected 0.0 for a disabled/non-DEPLOYED CloudFront distribution "
        f"(is_billable() says False), but _calculate_total_expected_cost() "
        f"returned {total!r}"
    )
