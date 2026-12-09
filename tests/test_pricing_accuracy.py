"""End-to-end pricing accuracy tests for CURGen.

These tests verify that CUR line items use correct hourly rates from curgen's
pricing data. They generate data using a teaching scenario, then cross-reference
CUR output against the pricing JSON and ground truth checkpoints.

Previously, the pricing lookup and CUR cost writing were tested independently
but never end-to-end. These tests close that gap.
"""

from __future__ import annotations

import json
import logging
import tempfile
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.observers import (
    GroundTruthObserver,
)
from curgen.observers.cur2 import CUR2Observer
from curgen.pricing import LineItem, PricingLoader
from curgen.scenario import load_scenario

if TYPE_CHECKING:
    from curgen.scenario import ScenarioConfig

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
SCENARIO_PATH = (
    Path(__file__).parent.parent / "scenarios" / "teaching" / "cost_change_detection.yaml"
)
PRICING_PATH = Path(__file__).parent.parent / "pricing" / "aws_pricing.json"


# ---------------------------------------------------------------------------
# Module-scoped fixtures -- generate data once for the whole module
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def output_dir():
    """Create a temporary directory that persists for the whole test module."""
    with tempfile.TemporaryDirectory(prefix="curgen_pricing_test_") as tmpdir:
        yield Path(tmpdir)


@pytest.fixture(scope="module")
def scenario() -> ScenarioConfig:
    """Load the cost_change_detection scenario."""
    return load_scenario(str(SCENARIO_PATH))


@pytest.fixture(scope="module")
def simulation_output(scenario: ScenarioConfig, output_dir: Path) -> Path:
    """Run the full simulation once and return the output directory.

    This is module-scoped so the expensive generation only happens once.
    """
    director = FluxDirector(scenario=scenario, output_dir=output_dir)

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

    director.add_observer(cur_observer)
    director.add_observer(ground_truth_observer)

    director.run()
    return output_dir


@pytest.fixture(scope="module")
def pricing_data() -> dict:
    """Load raw pricing JSON."""
    with PRICING_PATH.open("r", encoding="utf-8") as f:
        return json.load(f)


@pytest.fixture(scope="module")
def pricing_loader() -> PricingLoader:
    """Create a PricingLoader pointed at the project pricing file."""
    return PricingLoader(pricing_file=PRICING_PATH)


@pytest.fixture(scope="module")
def cur_rows(simulation_output: Path) -> list[dict[str, Any]]:
    """Load all CUR 2.0 rows from the emitted Parquet output."""
    table = read_cur2_table(simulation_output)
    rows = table.to_pylist()
    assert len(rows) > 0, "No CUR rows found -- simulation may have failed to produce output"
    return rows


@pytest.fixture(scope="module")
def ground_truth_records(simulation_output: Path) -> list[dict]:
    """Load all ground truth JSONL records."""
    records: list[dict] = []
    gt_dir = simulation_output / "ground_truth"
    for jsonl_path in sorted(gt_dir.glob("*.jsonl")):
        for line in jsonl_path.read_text(encoding="utf-8").strip().split("\n"):
            if line:
                records.append(json.loads(line))
    assert len(records) > 0, "No ground truth records found"
    return records


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _parse_cur_timestamp(ts: str) -> datetime:
    """Parse a CUR-style ISO timestamp into a datetime."""
    return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ")


def _cur_date_key(ts: str) -> str:
    """Extract YYYY-MM-DD from a CUR timestamp string."""
    return ts[:10]


def _naive(dt: datetime) -> datetime:
    """Strip tzinfo from a CUR 2.0 timestamp for comparison with naive sim times."""
    return dt.replace(tzinfo=None)


# ===========================================================================
# Test 1: CUR unblended_cost matches usage x hourly_rate
# ===========================================================================


@pytest.mark.slow
class TestCURCostMatchesPricing:
    """Verify each CUR row's cost equals the pricing rate for that resource type."""

    def test_ec2_rows_cost_matches_pricing(
        self,
        cur_rows: list[dict[str, Any]],
        pricing_data: dict,
    ) -> None:
        """For every EC2 CUR row, unblended_cost must equal the hourly rate
        from aws_pricing.json for that instance type and region.
        """
        ec2_rows = [r for r in cur_rows if r["line_item_product_code"] == "AmazonEC2"]
        assert len(ec2_rows) > 0, "No EC2 rows found in CUR output"

        mismatches: list[str] = []
        for row in ec2_rows:
            instance_type = row["product_instance_type"]
            region = row["product_region_code"]
            cur_cost = row["line_item_unblended_cost"]
            cur_rate = float(row["line_item_unblended_rate"])

            # Look up expected rate from pricing JSON
            expected_rate = (
                pricing_data.get("services", {})
                .get("ec2", {})
                .get(region, {})
                .get(instance_type, {})
                .get("hourly_price")
            )

            if expected_rate is None:
                mismatches.append(
                    f"No pricing found for ec2/{region}/{instance_type} "
                    f"(CUR row resource={row['line_item_resource_id']})"
                )
                continue

            expected_rate = float(expected_rate)

            # CUR cost for 1 hour should equal the hourly rate
            if abs(cur_cost - expected_rate) > 1e-6:
                mismatches.append(
                    f"Cost mismatch for {instance_type} in {region}: "
                    f"CUR cost={cur_cost:.10f}, expected={expected_rate:.10f}, "
                    f"resource={row['line_item_resource_id']}, "
                    f"period={row['line_item_usage_start_date']}"
                )

            # Also verify the rate column is consistent with the cost
            if abs(cur_rate - cur_cost) > 1e-6:
                mismatches.append(
                    f"Rate/cost inconsistency for {instance_type}: "
                    f"rate={cur_rate:.10f}, cost={cur_cost:.10f}"
                )

        assert not mismatches, f"Found {len(mismatches)} pricing mismatch(es):\n" + "\n".join(
            mismatches[:20]
        )

    def test_all_ec2_rates_are_nonzero(
        self,
        cur_rows: list[dict[str, Any]],
    ) -> None:
        """No running EC2 instance should have a zero-cost CUR row."""
        ec2_rows = [r for r in cur_rows if r["line_item_product_code"] == "AmazonEC2"]
        zero_cost_rows = [r for r in ec2_rows if r["line_item_unblended_cost"] == 0.0]
        assert not zero_cost_rows, (
            f"Found {len(zero_cost_rows)} EC2 CUR rows with zero cost; "
            "running instances should always have a positive cost"
        )

    def test_cur_rate_equals_cost_for_hourly_rows(
        self,
        cur_rows: list[dict[str, Any]],
    ) -> None:
        """For hourly CUR records, UnblendedRate should equal UnblendedCost
        (since usage amount is 1 hour).
        """
        mismatches: list[str] = []
        for row in cur_rows:
            cost = row["line_item_unblended_cost"]
            rate = float(row["line_item_unblended_rate"])
            if abs(cost - rate) > 1e-6:
                mismatches.append(
                    f"product={row['line_item_product_code']}, "
                    f"resource={row['line_item_resource_id']}, "
                    f"cost={cost:.10f}, rate={rate:.10f}"
                )
        assert not mismatches, f"Rate != Cost for {len(mismatches)} rows:\n" + "\n".join(
            mismatches[:20]
        )


# ===========================================================================
# Test 2: Stopped instances are billed at $0
# ===========================================================================


@pytest.mark.slow
class TestStoppedInstancesBilling:
    """Verify that stopped EC2 instances produce no CUR rows (i.e., $0 compute)."""

    def test_no_cur_rows_for_stopped_instances(
        self,
        cur_rows: list[dict[str, Any]],
        ground_truth_records: list[dict],
    ) -> None:
        """After an instance transitions to stopped state, it should not appear
        in subsequent CUR rows.

        Uses ground truth state_change records to identify instances that reached
        the ``stopped`` state (as opposed to ``terminated``), since a
        ``StopInstances`` API call fires for both stop and terminate flows.

        In the cost_change_detection scenario, 2 m5.large instances are stopped
        at hour 36 and remain stopped for the rest of the simulation.
        """
        # Find resources that transitioned to "stopped" (not "terminated") via
        # ground truth state_change records.
        stopped_resources: dict[str, datetime] = {}
        for rec in ground_truth_records:
            if rec.get("event_type") != "state_change":
                continue
            if rec.get("new_state") == "stopped":
                rid = rec["resource_id"]
                ts = datetime.fromisoformat(rec["timestamp"])
                stopped_resources[rid] = ts

        assert len(stopped_resources) > 0, (
            "No stopped instances found in ground truth -- "
            "scenario should have stop_instances events at hour 36"
        )

        # Check that no CUR rows exist for these resources after the stop time
        violations: list[str] = []
        for row in cur_rows:
            if row["line_item_product_code"] != "AmazonEC2":
                continue
            resource_id = row["line_item_resource_id"]
            if resource_id not in stopped_resources:
                continue

            stop_time = stopped_resources[resource_id]
            row_start = _naive(row["line_item_usage_start_date"])

            # CUR row start should be before the stop event
            if row_start >= stop_time:
                violations.append(
                    f"Stopped resource {resource_id} has CUR row at "
                    f"{row['line_item_usage_start_date']} "
                    f"(stopped at {stop_time.isoformat()}), "
                    f"cost={row['line_item_unblended_cost']}"
                )

        assert not violations, (
            f"Found {len(violations)} CUR rows for stopped instances after stop time:\n"
            + "\n".join(violations[:20])
        )

    def test_stopped_instance_count_matches_scenario(
        self,
        ground_truth_records: list[dict],
    ) -> None:
        """Verify the scenario produced the expected number of stopped instances.

        cost_change_detection.yaml stops 2 m5.large instances at hour 36.
        We use ground truth state_change records (new_state == "stopped") to
        identify truly stopped (not terminated) instances.
        """
        stopped_ids: set[str] = set()
        for rec in ground_truth_records:
            if rec.get("event_type") == "state_change" and rec.get("new_state") == "stopped":
                stopped_ids.add(rec["resource_id"])

        assert len(stopped_ids) == 2, (
            f"Expected 2 stopped instances from scenario, found {len(stopped_ids)}: {stopped_ids}"
        )


# ===========================================================================
# Test 3: Different instance types produce proportionally correct costs
# ===========================================================================


@pytest.mark.slow
class TestInstanceTypePriceProportionality:
    """Verify that costs between different instance types are proportional
    to the pricing data.
    """

    def test_m5_large_costs_more_than_t3_micro(
        self,
        cur_rows: list[dict[str, Any]],
        pricing_data: dict,
    ) -> None:
        """m5.large should cost roughly 9.23x more than t3.micro per the pricing
        data ($0.096 / $0.0104 = 9.230...).
        """
        t3_micro_price = pricing_data["services"]["ec2"]["us-east-1"]["t3.micro"]["hourly_price"]
        m5_large_price = pricing_data["services"]["ec2"]["us-east-1"]["m5.large"]["hourly_price"]
        expected_ratio = m5_large_price / t3_micro_price

        # Gather a t3.micro row and an m5.large row from the same hour
        t3_rows = [r for r in cur_rows if r["product_instance_type"] == "t3.micro"]
        m5_rows = [r for r in cur_rows if r["product_instance_type"] == "m5.large"]
        assert len(t3_rows) > 0, "No t3.micro CUR rows found"
        assert len(m5_rows) > 0, "No m5.large CUR rows found"

        t3_cost = t3_rows[0]["line_item_unblended_cost"]
        m5_cost = m5_rows[0]["line_item_unblended_cost"]

        actual_ratio = m5_cost / t3_cost

        assert abs(actual_ratio - expected_ratio) < 0.01, (
            f"Cost ratio mismatch: m5.large/t3.micro = {actual_ratio:.4f}, "
            f"expected {expected_ratio:.4f} "
            f"(m5 cost={m5_cost:.10f}, t3 cost={t3_cost:.10f})"
        )

    def test_per_type_hourly_totals_match_expected(
        self,
        cur_rows: list[dict[str, Any]],
        pricing_data: dict,
    ) -> None:
        """For each instance type present, the average per-row cost should
        equal the pricing data's hourly_price.
        """
        # Group costs by instance type
        costs_by_type: dict[str, list[float]] = defaultdict(list)
        for row in cur_rows:
            if row["line_item_product_code"] == "AmazonEC2":
                itype = row["product_instance_type"]
                costs_by_type[itype].append(row["line_item_unblended_cost"])

        mismatches: list[str] = []
        for itype, costs in costs_by_type.items():
            avg_cost = sum(costs) / len(costs)
            expected = (
                pricing_data.get("services", {})
                .get("ec2", {})
                .get("us-east-1", {})
                .get(itype, {})
                .get("hourly_price")
            )
            if expected is None:
                mismatches.append(f"No pricing data for {itype}")
                continue
            if abs(avg_cost - expected) > 1e-6:
                mismatches.append(
                    f"{itype}: avg CUR cost={avg_cost:.10f}, expected rate={expected}"
                )

        assert not mismatches, "Per-type average cost mismatches:\n" + "\n".join(mismatches)


# ===========================================================================
# Test 4: CUR daily totals match ground truth checkpoint sums
# ===========================================================================


@pytest.mark.slow
class TestCURMatchesGroundTruth:
    """Cross-reference CUR cost totals against ground truth hourly checkpoints."""

    def test_hourly_cur_total_matches_ground_truth_checkpoint(
        self,
        cur_rows: list[dict[str, Any]],
        ground_truth_records: list[dict],
    ) -> None:
        """For each hourly checkpoint in ground truth, the sum of CUR rows
        for that same hour should equal total_expected_cost.

        Ground truth hourly checkpoints record the expected total hourly cost
        for all running resources at each hour boundary. Under the hour-start
        labeling, a CUR row
        written at hour boundary T covers [T, T+1h) and captures the post-event
        resource state at T — the same state the ground truth checkpoint at T
        snapshots. We therefore group CUR rows by UsageStartDate.
        """
        # Build ground truth map: timestamp -> total_expected_cost
        gt_hourly: dict[str, float] = {}
        for rec in ground_truth_records:
            if rec.get("event_type") == "hourly_checkpoint":
                gt_hourly[rec["timestamp"]] = rec["total_expected_cost"]

        assert len(gt_hourly) > 0, "No hourly_checkpoint records in ground truth"

        # Build CUR map: usage_start_timestamp -> sum of costs
        # A CUR row [T, T+1h) reflects the same state snapshot as the
        # ground truth checkpoint emitted at T
        cur_hourly: dict[str, float] = defaultdict(float)
        for row in cur_rows:
            # Convert CUR timestamp to match ground truth ISO format
            dt = _naive(row["line_item_usage_start_date"])
            iso_key = dt.isoformat()
            cur_hourly[iso_key] += row["line_item_unblended_cost"]

        mismatches: list[str] = []
        matched = 0
        for gt_ts, gt_cost in sorted(gt_hourly.items()):
            cur_cost = cur_hourly.get(gt_ts, 0.0)

            # Use relative tolerance of 0.1% or absolute tolerance of $0.01
            if gt_cost > 0:
                rel_diff = abs(cur_cost - gt_cost) / gt_cost
                if rel_diff > 0.001 and abs(cur_cost - gt_cost) > 0.01:
                    mismatches.append(
                        f"Hour {gt_ts}: CUR total=${cur_cost:.6f}, "
                        f"GT expected=${gt_cost:.6f}, diff={rel_diff:.4%}"
                    )
                else:
                    matched += 1
            elif cur_cost > 0.01:
                mismatches.append(f"Hour {gt_ts}: GT expected $0 but CUR total=${cur_cost:.6f}")
            else:
                matched += 1

        assert matched > 0, "No hourly checkpoints could be matched"
        assert not mismatches, (
            f"CUR vs ground truth hourly mismatch for {len(mismatches)}/{len(gt_hourly)} hours:\n"
            + "\n".join(mismatches[:20])
        )

    def test_daily_cur_totals_match_ground_truth_daily_sums(
        self,
        cur_rows: list[dict[str, Any]],
        ground_truth_records: list[dict],
    ) -> None:
        """Sum ground truth hourly total_expected_cost per day and compare to
        CUR daily cost totals. They should match within tolerance.

        Ground truth checkpoints are emitted at hour boundaries. Under the
        hour-start labeling, a CUR row [T, T+1h) captures the same state
        snapshot as the checkpoint at T, so we group CUR costs by the
        UsageStartDate's day to match the ground truth daily sums.
        """
        # Sum ground truth hourly costs per day
        gt_daily: dict[str, float] = defaultdict(float)
        for rec in ground_truth_records:
            if rec.get("event_type") == "hourly_checkpoint":
                day = rec["timestamp"][:10]
                gt_daily[day] += rec["total_expected_cost"]

        # Sum CUR costs per day by UsageStartDate (aligns with GT checkpoints)
        cur_daily: dict[str, float] = defaultdict(float)
        for row in cur_rows:
            start_dt = row["line_item_usage_start_date"]
            day = start_dt.strftime("%Y-%m-%d")
            cur_daily[day] += row["line_item_unblended_cost"]

        assert len(gt_daily) > 0, "No ground truth daily data"
        assert len(cur_daily) > 0, "No CUR daily data"

        mismatches: list[str] = []
        for day in sorted(gt_daily.keys()):
            gt_total = gt_daily[day]
            cur_total = cur_daily.get(day, 0.0)

            if gt_total > 0:
                rel_diff = abs(cur_total - gt_total) / gt_total
                if rel_diff > 0.001 and abs(cur_total - gt_total) > 0.01:
                    mismatches.append(
                        f"Day {day}: CUR=${cur_total:.4f}, GT=${gt_total:.4f}, diff={rel_diff:.4%}"
                    )
            elif cur_total > 0.01:
                mismatches.append(f"Day {day}: GT expected ~$0 but CUR=${cur_total:.4f}")

        assert not mismatches, f"Daily cost mismatches ({len(mismatches)} days):\n" + "\n".join(
            mismatches
        )

    def test_total_simulation_cost_within_expected_range(
        self,
        cur_rows: list[dict[str, Any]],
    ) -> None:
        """Sanity check: total cost for the 72-hour cost_change_detection
        scenario should be in a reasonable range.

        Expected timeline:
        - Hours 0-11:  10 x t3.micro @ $0.0104 = $0.104/hr  -> 12 hrs x $0.104 = $1.248
        - Hours 12-23: above + 5 x m5.large @ $0.096 = $0.584/hr -> 12 x $0.584 = $7.008
        - Hours 24-35: 5 t3.micro terminated -> $0.532/hr -> 12 hrs x $0.532 = $6.384
        - Hours 36-47: 2 m5.large stopped -> $0.340/hr -> 12 hrs x $0.340 = $4.080
        - Hours 48-71: tag change only, same cost -> 24 hrs x $0.340 = $8.160

        Total approximately: $26.88
        Allow a generous range to account for boundary effects.
        """
        total = sum(r["line_item_unblended_cost"] for r in cur_rows)
        # The simulation runs 72 hours. With the events described, total should
        # be roughly $25-$30.
        assert 20.0 < total < 35.0, (
            f"Total simulation cost ${total:.2f} is outside expected range $20-$35"
        )


# ===========================================================================
# Test 5: Structural and consistency checks
# ===========================================================================


@pytest.mark.slow
class TestCURStructuralIntegrity:
    """Additional structural checks to ensure CUR data is well-formed."""

    def test_all_cur_rows_have_required_columns(
        self,
        cur_rows: list[dict[str, Any]],
    ) -> None:
        """Every CUR row must have all pinned CUR 2.0 schema columns as keys."""
        from curgen.schemas import cur2_schema

        expected_columns = cur2_schema().names
        for i, row in enumerate(cur_rows):
            missing = [col for col in expected_columns if col not in row]
            assert not missing, f"CUR row {i} missing columns: {missing}"

    def test_usage_period_is_exactly_one_hour(
        self,
        cur_rows: list[dict[str, Any]],
    ) -> None:
        """Each CUR row should cover exactly a 1-hour usage period."""
        from datetime import timedelta

        bad_rows: list[str] = []
        for row in cur_rows:
            start = row["line_item_usage_start_date"]
            end = row["line_item_usage_end_date"]
            duration = end - start
            if duration != timedelta(hours=1):
                bad_rows.append(
                    f"resource={row['line_item_resource_id']}, "
                    f"start={start}, "
                    f"end={end}, "
                    f"duration={duration}"
                )
        assert not bad_rows, (
            f"Found {len(bad_rows)} CUR rows with non-1-hour usage period:\n"
            + "\n".join(bad_rows[:10])
        )

    def test_no_cur_rows_after_termination(
        self,
        cur_rows: list[dict[str, Any]],
        ground_truth_records: list[dict],
    ) -> None:
        """Terminated instances should produce no CUR rows after termination.

        Uses ground truth state_change records (new_state == "terminated") as
        the authoritative source for termination timestamps.
        """
        # Find terminated resources via ground truth
        terminated: dict[str, datetime] = {}
        for rec in ground_truth_records:
            if rec.get("event_type") == "state_change" and rec.get("new_state") == "terminated":
                rid = rec["resource_id"]
                ts = datetime.fromisoformat(rec["timestamp"])
                # Keep the earliest termination time per resource
                if rid not in terminated or ts < terminated[rid]:
                    terminated[rid] = ts

        assert len(terminated) > 0, "No terminated instances found in ground truth"

        violations: list[str] = []
        for row in cur_rows:
            if row["line_item_product_code"] != "AmazonEC2":
                continue
            rid = row["line_item_resource_id"]
            if rid not in terminated:
                continue

            term_time = terminated[rid]
            row_start = _naive(row["line_item_usage_start_date"])
            if row_start >= term_time:
                violations.append(
                    f"Terminated {rid} has CUR row at {row['line_item_usage_start_date']} "
                    f"(terminated at {term_time.isoformat()})"
                )

        assert not violations, (
            f"Found {len(violations)} CUR rows for terminated instances:\n"
            + "\n".join(violations[:20])
        )

    def test_cur_row_count_matches_expected_resource_hours(
        self,
        cur_rows: list[dict[str, Any]],
    ) -> None:
        """Verify the total number of EC2 CUR rows is consistent with the
        scenario's resource lifecycle.

        cost_change_detection scenario (72 hours):
        - 10 t3.micro launched at hour 0, 5 terminated at hour 24
        - 5 m5.large launched at hour 12, 2 stopped at hour 36

        We expect several hundred EC2 CUR rows total.
        """
        ec2_rows = [r for r in cur_rows if r["line_item_product_code"] == "AmazonEC2"]
        # With 15 instances over 72 hours with various start/stop/terminate,
        # we expect several hundred rows.
        assert len(ec2_rows) > 100, f"Expected hundreds of EC2 CUR rows, found only {len(ec2_rows)}"
        assert len(ec2_rows) < 1500, f"Unexpectedly high EC2 CUR row count: {len(ec2_rows)}"


# ===========================================================================
# Test 6: Pricing lookup memoization
# ===========================================================================


class TestPricingLookupMemoization:
    """Verify memoization of price_*() lookups.

    Repeated calls with identical price-determining inputs must hit the
    per-instance cache (exactly one underlying computation), return results
    identical to a fresh loader's, and be immune to mutation of the returned
    list. lru_cache-backed services expose cache_info(); the EKS node group
    lookup (unhashable list argument) is counted by monkeypatching its
    uncached implementation.
    """

    @pytest.fixture
    def loader(self) -> PricingLoader:
        return PricingLoader(pricing_file=PRICING_PATH)

    def test_repeated_ec2_calls_compute_once(self, loader: PricingLoader) -> None:
        """Three identical lookups must trigger exactly one underlying call."""
        for _ in range(3):
            items = loader.price_ec2("ec2", "us-east-1", "m5.large")
            assert len(items) == 1

        info = loader._price_ec2_cache.cache_info()
        assert info.misses == 1, f"expected 1 underlying computation, got {info.misses}"
        assert info.hits == 2, f"expected 2 cache hits, got {info.hits}"

    def test_price_ec2_single_underlying_call_via_monkeypatch(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Count underlying invocations by wrapping the uncached impl."""
        calls: list[tuple[str, str, str]] = []
        original = PricingLoader._price_ec2_uncached

        def counting(
            loader: PricingLoader,
            service: str,
            region: str,
            instance_type: str,
            operating_system: str = "Linux",
            tenancy: str = "Shared",
        ) -> list[LineItem]:
            calls.append((service, region, instance_type))
            return original(loader, service, region, instance_type, operating_system, tenancy)

        monkeypatch.setattr(PricingLoader, "_price_ec2_uncached", counting)
        loader = PricingLoader(pricing_file=PRICING_PATH)
        for _ in range(3):
            loader.price_ec2("ec2", "us-east-1", "m5.large")

        assert len(calls) == 1, f"expected 1 underlying call, got {len(calls)}: {calls}"

    def test_eks_nodegroup_dict_memo_single_underlying_call(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Equal but distinct list arguments must hit the memo (content-keyed)."""
        calls: list[tuple[tuple[str, ...], int, str]] = []
        original = PricingLoader._price_eks_nodegroup_uncached

        def counting(
            loader: PricingLoader,
            instance_types: list[str],
            desired_size: int,
            region: str,
        ) -> list[LineItem]:
            calls.append((tuple(instance_types), desired_size, region))
            return original(loader, list(instance_types), desired_size, region)

        monkeypatch.setattr(PricingLoader, "_price_eks_nodegroup_uncached", counting)
        loader = PricingLoader(pricing_file=PRICING_PATH)
        loader.price_eks_nodegroup(["m5.large", "m5.xlarge"], 4, "us-east-1")
        # Second call passes an equal but distinct list object.
        loader.price_eks_nodegroup(["m5.large", "m5.xlarge"], 4, "us-east-1")

        assert len(calls) == 1, f"expected 1 underlying call, got {len(calls)}: {calls}"

    def test_eks_nodegroup_order_sensitive_key(self, loader: PricingLoader) -> None:
        """Node order is price-determining (first type prices the remainder),
        so swapped orders must not be served from the same cache entry."""
        first = loader.price_eks_nodegroup(["m5.large", "m5.xlarge"], 4, "us-east-1")
        second = loader.price_eks_nodegroup(["m5.xlarge", "m5.large"], 4, "us-east-1")
        assert first is not second

    def test_cached_result_equals_fresh_instance_result(self) -> None:
        """A cached lookup must equal the same lookup on a fresh loader."""
        loader = PricingLoader(pricing_file=PRICING_PATH)
        fresh = PricingLoader(pricing_file=PRICING_PATH)

        # Warm the cache (first call computes, second returns the cached list).
        loader.price_rds(
            engine="postgres",
            db_instance_class="db.m5.large",
            allocated_storage=100,
            storage_type="gp3",
            multi_az=True,
            region="us-east-1",
        )
        loader.price_s3("STANDARD", 500.0, "us-east-1", put_requests=1_000_000)
        loader.price_eks_nodegroup(["m5.large"], 3, "us-east-1")

        assert loader.price_rds(
            engine="postgres",
            db_instance_class="db.m5.large",
            allocated_storage=100,
            storage_type="gp3",
            multi_az=True,
            region="us-east-1",
        ) == fresh.price_rds(
            engine="postgres",
            db_instance_class="db.m5.large",
            allocated_storage=100,
            storage_type="gp3",
            multi_az=True,
            region="us-east-1",
        )
        assert loader.price_s3(
            "STANDARD", 500.0, "us-east-1", put_requests=1_000_000
        ) == fresh.price_s3("STANDARD", 500.0, "us-east-1", put_requests=1_000_000)
        assert loader.price_eks_nodegroup(
            ["m5.large"], 3, "us-east-1"
        ) == fresh.price_eks_nodegroup(["m5.large"], 3, "us-east-1")

    def test_get_hourly_price_wrappers_return_bit_identical_floats(self) -> None:
        """Repeated and fresh-loader get_* calls must return identical floats."""
        loader = PricingLoader(pricing_file=PRICING_PATH)
        fresh = PricingLoader(pricing_file=PRICING_PATH)

        rds_kwargs: dict = {
            "engine": "postgres",
            "db_instance_class": "db.m5.large",
            "allocated_storage": 100,
            "storage_type": "gp3",
            "multi_az": True,
            "region": "us-east-1",
        }
        first = loader.get_rds_hourly_price(**rds_kwargs)
        second = loader.get_rds_hourly_price(**rds_kwargs)
        uncached = fresh.get_rds_hourly_price(**rds_kwargs)
        assert first == second == uncached
        assert first.hex() == second.hex() == uncached.hex()

        s3_kwargs: dict = {
            "storage_class": "STANDARD",
            "storage_gb": 500.0,
            "region": "us-east-1",
            "put_requests": 1_000_000,
        }
        s3_first = loader.get_s3_hourly_price(**s3_kwargs)
        s3_second = loader.get_s3_hourly_price(**s3_kwargs)
        s3_uncached = fresh.get_s3_hourly_price(**s3_kwargs)
        assert s3_first == s3_second == s3_uncached
        assert s3_first.hex() == s3_second.hex() == s3_uncached.hex()

    def test_mutating_returned_list_does_not_corrupt_cache(self, loader: PricingLoader) -> None:
        """Callers mutating a returned list must not affect later cached calls."""
        original = loader.price_s3("STANDARD", 500.0, "us-east-1", put_requests=1_000_000)
        assert len(original) >= 2, "expected a multi-item result for this test"
        snapshot = list(original)

        original.clear()
        original.append(snapshot[0])

        again = loader.price_s3("STANDARD", 500.0, "us-east-1", put_requests=1_000_000)
        assert again is not original
        assert again == snapshot

    def test_caches_are_per_instance(self) -> None:
        """Two loaders must not share cache entries."""
        loader_a = PricingLoader(pricing_file=PRICING_PATH)
        loader_b = PricingLoader(pricing_file=PRICING_PATH)

        loader_a.price_ec2("ec2", "us-east-1", "m5.large")
        assert loader_b._price_ec2_cache.cache_info().misses == 0

        loader_b.price_ec2("ec2", "us-east-1", "m5.large")
        assert loader_b._price_ec2_cache.cache_info().misses == 1

    def test_fallback_price_stable_across_cached_calls(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Fallback lookups must warn on the computing call and keep
        returning the fallback price on subsequent (cached) calls."""
        loader = PricingLoader(pricing_file=PRICING_PATH)
        with caplog.at_level(logging.WARNING):
            first = loader.get_hourly_price("ec2", "us-east-1", "x99.nonexistent")
            assert "fallback" in caplog.text.lower()

        assert first == loader.get_hourly_price("ec2", "us-east-1", "x99.nonexistent")
