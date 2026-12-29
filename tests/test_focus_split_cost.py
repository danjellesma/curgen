"""FOCUS split cost allocation (``output.split_cost_allocation`` with FOCUS on).

FOCUS replaces a container host's charge with allocated charges, so three things
have to hold: the allocated rows add up to exactly the charge they replace, they
agree with the split rows CUR 2.0 writes in the same run, and nothing else in the
file moves. Every case runs one real ``FluxDirector`` and reads both outputs back.
The runs cross a month end, so each covers two billing periods.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Callable
from datetime import datetime
from decimal import Decimal
from functools import cache
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq
import pytest

from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.focus_files import focus_parquet_files, read_focus_table
from curgen.focus_split import ALLOCATED_COLUMNS, ALLOCATED_METHOD_ID, apportion
from curgen.observers.cur2 import CUR2Observer
from curgen.observers.focus import FocusObserver
from curgen.scenario import load_scenario
from tests.test_split_cost_output import ACCOUNT_ID, ADJUSTED_SCENARIO, SCENARIO

VERSIONS = ("1.4", "1.5")
GRANULARITIES = ("hourly", "daily")

#: Two container hosts at public prices; and the same hosts with the node group
#: under a Reserved Instance, the ECS hosts partly under a Savings Plan, an EDP
#: discount, a credit and tax.
SCENARIOS = {
    "on_demand": SCENARIO.replace("2026-01-05", "2026-01-31").replace(
        "duration_hours: 4", "duration_hours: 30"
    ),
    "committed": ADJUSTED_SCENARIO.replace("2026-01-05", "2026-01-31"),
}

SUMMED = (
    "BilledCost",
    "CommitmentDiscountQuantity",
    "ConsumedQuantity",
    "ContractedCost",
    "EffectiveCost",
    "ListCost",
    "PricingCurrencyEffectiveCost",
    "PricingQuantity",
)

Rows = list[dict[str, Any]]
RunFactory = Callable[..., Path]


@pytest.fixture(scope="module")
def run(tmp_path_factory: pytest.TempPathFactory) -> RunFactory:
    """Return a cached runner: ``run(scenario, granularity, split=...)`` -> run directory."""

    @cache
    def _run(name: str, granularity: str, *, split: bool = True) -> Path:
        base = tmp_path_factory.mktemp(f"{name}_{granularity}_{split}")
        path = base / "scenario.yaml"
        path.write_text(SCENARIOS[name], encoding="utf-8")
        scenario = load_scenario(str(path))
        scenario.output.split_cost_allocation = split
        scenario.output.cur.granularity = granularity  # type: ignore[assignment]
        director = FluxDirector(scenario=scenario, output_dir=base / "run")
        shared: dict[str, Any] = {
            "output_dir": base / "run",
            "world_state": director.world,
            "pricing_loader": director.pricing_loader,
            "interval_ledger": director.interval_ledger,
            "scenario": scenario,
            "commitment_ledger": director.commitment_ledger,
        }
        director.add_observer(CUR2Observer(**shared))
        director.add_observer(FocusObserver(**shared, versions=VERSIONS, granularity=granularity))
        director.run()
        return base / "run"

    return _run


def _focus_rows(run_dir: Path, version: str = "1.5") -> Rows:
    return read_focus_table(run_dir, version=version).to_pylist()


def _origin_key(row: dict[str, Any]) -> tuple[Any, ...]:
    """Every column of a row except the summed, allocated and row-ID ones."""
    skipped = {*SUMMED, *ALLOCATED_COLUMNS, "InvoiceDetailId"}
    return tuple(value for name, value in sorted(row.items()) if name not in skipped)


def _totals(rows: Rows, key: Callable[[dict[str, Any]], Any]) -> dict[Any, list[Decimal | None]]:
    """Sum the summable metrics per key, keeping an all-null metric null."""
    totals: dict[Any, list[Decimal | None]] = defaultdict(lambda: [None] * len(SUMMED))
    for row in rows:
        bucket = totals[key(row)]
        for index, name in enumerate(SUMMED):
            if row[name] is not None:
                bucket[index] = (bucket[index] or Decimal(0)) + row[name]
    return dict(totals)


@pytest.mark.parametrize("version", VERSIONS)
@pytest.mark.parametrize("scenario", SCENARIOS)
class TestAllocatedChargesReplaceTheOrigin:
    """The spec's rule: dimensions repeat, summable metrics add up."""

    def test_hourly_rows_sum_to_the_charge_they_replace(
        self, run: RunFactory, scenario: str, version: str
    ) -> None:
        """Every dimension and unit price matches, and every sum is exact in Decimal."""
        split = _focus_rows(run(scenario, "hourly"), version)
        plain = _focus_rows(run(scenario, "hourly", split=False), version)
        assert any(row["AllocatedMethodId"] for row in split)
        assert _totals(split, _origin_key) == _totals(plain, _origin_key)

    def test_daily_rows_sum_to_the_charge_they_replace(
        self, run: RunFactory, scenario: str, version: str
    ) -> None:
        """A host's hours with no task are their own daily row, so compare per day."""

        def key(row: dict[str, Any]) -> tuple[Any, ...]:
            period = {"ChargePeriodStart": row["ChargePeriodStart"].date(), "ChargePeriodEnd": None}
            return _origin_key({**row, **period})

        split = _focus_rows(run(scenario, "daily"), version)
        plain = _focus_rows(run(scenario, "daily", split=False), version)
        assert any(row["AllocatedMethodId"] for row in split)
        assert _totals(split, key) == _totals(plain, key)

    @pytest.mark.parametrize("granularity", GRANULARITIES)
    def test_ratios_of_one_origin_charge_add_up_to_one(
        self, run: RunFactory, scenario: str, version: str, granularity: str
    ) -> None:
        ratios: dict[Any, Decimal] = defaultdict(Decimal)
        costs: dict[Any, Decimal] = defaultdict(Decimal)
        shares: list[tuple[Any, Decimal, Decimal]] = []
        for row in _focus_rows(run(scenario, granularity), version):
            if row["AllocatedMethodId"] is None:
                continue
            details = json.loads(row["AllocatedMethodDetails"], parse_float=Decimal)
            assert set(details) == {"Elements"}
            assert [e["UsageUnit"] for e in details["Elements"]] == ["vCPU-Hours", "GB-Hours"]
            assert all(0 <= e["AllocatedRatio"] <= 1 for e in details["Elements"])
            assert all(e["UsageQuantity"] >= 0 for e in details["Elements"])
            ratio = sum((e["AllocatedRatio"] for e in details["Elements"]), Decimal(0))
            key = _origin_key(row)
            ratios[key] += ratio
            costs[key] += row["ListCost"]
            shares.append((key, ratio, row["ListCost"]))
        assert ratios
        assert set(ratios.values()) == {Decimal(1)}
        for key, ratio, cost in shares:
            assert abs(costs[key] * ratio - cost) <= Decimal("1e-9")


@pytest.mark.parametrize("granularity", GRANULARITIES)
@pytest.mark.parametrize("scenario", SCENARIOS)
class TestAgreementWithCur:
    """A workload costs the same in both formats of one run."""

    def test_workload_and_unused_costs_match(
        self, run: RunFactory, scenario: str, granularity: str
    ) -> None:
        run_dir = run(scenario, granularity)

        def period(moment: datetime) -> Any:
            return moment.date() if granularity == "daily" else moment.replace(tzinfo=None)

        cur: dict[Any, list[float]] = defaultdict(lambda: [0.0, 0.0])
        prefix = "split_line_item_"
        for row in read_cur2_table(run_dir).to_pylist():
            host = row[f"{prefix}parent_resource_id"]
            if host is None:
                continue
            when = period(row["line_item_usage_start_date"])
            for target, figure in ((row["line_item_resource_id"], "split"), (None, "unused")):
                bucket = cur[(host, target, when)]
                net_value = row[f"{prefix}net_{figure}_cost"]
                if net_value is None:
                    # Without a declared discount the net split pair is null;
                    # FOCUS's effective cost falls back to the gross split.
                    net_value = row[f"{prefix}{figure}_cost"]
                bucket[0] += net_value
                bucket[1] += row[f"{prefix}public_on_demand_{figure}_cost"]

        focus: dict[Any, list[float]] = defaultdict(lambda: [0.0, 0.0])
        for row in _focus_rows(run_dir):
            if row["AllocatedMethodId"] is None:
                continue
            key = (row["ResourceId"], row["AllocatedResourceId"], period(row["ChargePeriodStart"]))
            focus[key][0] += float(row["EffectiveCost"])
            focus[key][1] += float(row["ListCost"])

        # A fully used host has no unused capacity, and so no row for it.
        full = [key for key, costs in cur.items() if key[1] is None and max(costs) < 1e-9]
        for key in full:
            del cur[key]
        assert cur
        assert sorted(map(str, focus)) == sorted(map(str, cur))
        for key, expected in cur.items():
            assert focus[key] == pytest.approx(expected, abs=1e-8), key


@pytest.mark.parametrize("granularity", GRANULARITIES)
@pytest.mark.parametrize("scenario", SCENARIOS)
class TestRowShape:
    """Which columns are filled, on which rows, in what order."""

    def test_allocated_columns_are_null_on_every_other_row(
        self, run: RunFactory, scenario: str, granularity: str
    ) -> None:
        rows = _focus_rows(run(scenario, granularity))
        others = [row for row in rows if row["AllocatedMethodId"] is None]
        assert others
        for row in others:
            assert all(row[name] is None for name in ALLOCATED_COLUMNS), row["ChargeDescription"]
        # An ECS host's first hour has no task on it yet, so the host keeps the charge.
        assert any(str(row["ResourceId"]).startswith("i-") for row in others)

    def test_allocated_rows_follow_the_nullability_rules(
        self, run: RunFactory, scenario: str, granularity: str
    ) -> None:
        rows = [row for row in _focus_rows(run(scenario, granularity)) if row["AllocatedMethodId"]]
        services = set()
        for row in rows:
            assert row["AllocatedMethodId"] == ALLOCATED_METHOD_ID
            assert row["ChargeCategory"] == "Usage"
            services.add(row["AllocatedServiceName"])
            target = row["AllocatedResourceId"]
            if target is None:
                assert row["AllocatedResourceName"] is None
                assert row["AllocatedTags"] is None
                continue
            assert target != row["ResourceId"]
            tags = json.loads(row["AllocatedTags"])
            assert not tags.keys() & json.loads(row["Tags"]).keys()
            if ":pod/" in target:
                assert ":nodegroup/" in row["ResourceId"]
                assert row["AllocatedResourceName"] == target.split("/")[-2]
                assert tags["aws:eks:cluster-name"] == "kelp"
            else:
                assert row["ResourceId"].startswith("i-")
                assert row["AllocatedResourceName"] == target
                assert tags["aws:ecs:serviceName"] == "web"
        assert services == {
            "Amazon Elastic Kubernetes Service",
            "Amazon Elastic Container Service",
        }
        assert any(row["AllocatedResourceId"] is None for row in rows)

    def test_order_and_invoice_detail_ids(
        self, run: RunFactory, scenario: str, granularity: str
    ) -> None:
        """IDs count up through each period, and a host charge's rows stay together."""
        for path in focus_parquet_files(run(scenario, granularity), "1.5"):
            rows = read_parquet_rows(path)
            assert [row["InvoiceDetailId"] for row in rows] == [
                f"{row['InvoiceId']}-{number:08d}" for number, row in enumerate(rows, 1)
            ]
            blocks: list[tuple[Any, list[str | None]]] = []
            for row in rows:
                if row["AllocatedMethodId"] is None:
                    blocks.append((None, []))
                elif blocks and blocks[-1][0] == _origin_key(row):
                    blocks[-1][1].append(row["AllocatedResourceId"])
                else:
                    blocks.append((_origin_key(row), [row["AllocatedResourceId"]]))
            keys = [key for key, _ in blocks if key is not None]
            assert keys
            assert len(keys) == len(set(keys))
            for _, targets in blocks:
                assert targets == sorted(targets, key=lambda name: (name is None, name or ""))

    def test_versions_carry_the_same_rows(
        self, run: RunFactory, scenario: str, granularity: str
    ) -> None:
        run_dir = run(scenario, granularity)
        older = read_focus_table(run_dir, version="1.4")
        assert "AllocatedServiceName" not in older.schema.names
        assert read_focus_table(run_dir, version="1.5").select(older.schema.names).equals(older)


def read_parquet_rows(path: Path) -> Rows:
    """Read one partition file alone, in file order."""
    return pq.ParquetFile(path).read().to_pylist()


def test_covered_hosts_are_split_and_unused_commitment_is_not(run: RunFactory) -> None:
    """A Reserved Instance and a Savings Plan both cover hosts, and both kinds split."""
    rows = _focus_rows(run("committed", "hourly"))
    covered = {
        row["CommitmentDiscountType"]
        for row in rows
        if row["AllocatedMethodId"] and row["CommitmentDiscountStatus"] == "Used"
    }
    assert covered == {"Reserved Instance", "Compute Savings Plan"}
    for row in rows:
        if row["AllocatedMethodId"] and row["CommitmentDiscountStatus"] == "Used":
            assert row["BilledCost"] == 0
            assert row["CommitmentDiscountQuantity"] is not None
        if row["ChargeCategory"] != "Usage" or row["CommitmentDiscountStatus"] == "Unused":
            assert row["AllocatedMethodId"] is None
    assert {"Purchase", "Credit", "Tax"} <= {row["ChargeCategory"] for row in rows}


def test_daily_shares_are_the_sum_of_the_hours(run: RunFactory) -> None:
    """Rolling up before splitting gives each workload what its hours add up to."""

    def per_workload(granularity: str) -> dict[Any, Decimal]:
        totals: dict[Any, Decimal] = defaultdict(Decimal)
        for row in _focus_rows(run("committed", granularity)):
            if row["AllocatedMethodId"]:
                day = row["ChargePeriodStart"].date()
                totals[(row["ResourceId"], row["AllocatedResourceId"], day)] += row["EffectiveCost"]
        return dict(totals)

    hourly, daily = per_workload("hourly"), per_workload("daily")
    assert set(hourly) == set(daily)
    for key, total in hourly.items():
        assert abs(daily[key] - total) <= Decimal("1e-8"), key


def test_a_scaled_node_group_weighs_each_hour_by_its_quantity(tmp_path: Path) -> None:
    """A node group that grows mid-day bills more in later hours, so they weigh more."""
    scenario = SCENARIOS["on_demand"].replace("2026-01-31", "2026-01-05") + (
        f"  - {{hour: 6, action: scale_eks_nodegroups, account_id: '{ACCOUNT_ID}',\n"
        "     selector: 'tag:service=nodes-general', desired_size: 4}\n"
    )
    totals: dict[str, dict[Any, Decimal]] = {}
    for granularity in GRANULARITIES:
        path = tmp_path / f"{granularity}.yaml"
        path.write_text(scenario + "output:\n  split_cost_allocation: true\n", encoding="utf-8")
        loaded = load_scenario(str(path))
        director = FluxDirector(scenario=loaded, output_dir=tmp_path / granularity)
        director.add_observer(
            FocusObserver(
                output_dir=tmp_path / granularity,
                world_state=director.world,
                pricing_loader=director.pricing_loader,
                interval_ledger=director.interval_ledger,
                scenario=loaded,
                granularity=granularity,
            )
        )
        director.run()
        bucket: dict[Any, Decimal] = defaultdict(Decimal)
        for row in _focus_rows(tmp_path / granularity):
            if row["AllocatedMethodId"] and ":nodegroup/" in row["ResourceId"]:
                day = row["ChargePeriodStart"].date()
                bucket[(row["AllocatedResourceId"], day)] += row["ListCost"]
        totals[granularity] = dict(bucket)
    assert set(totals["hourly"]) == set(totals["daily"])
    # Four nodes run more pods than two, so the scale really changed the hours merged.
    by_hour: dict[Any, set[str]] = defaultdict(set)
    for row in _focus_rows(tmp_path / "hourly"):
        if row["AllocatedResourceId"] and ":nodegroup/" in row["ResourceId"]:
            by_hour[row["ChargePeriodStart"]].add(row["AllocatedResourceId"])
    assert len(by_hour[min(by_hour)]) < len(by_hour[max(by_hour)])
    for key, total in totals["hourly"].items():
        assert abs(totals["daily"][key] - total) <= Decimal("1e-8"), key


def test_option_off_leaves_every_allocated_column_null(run: RunFactory) -> None:
    table = read_focus_table(run("on_demand", "hourly", split=False), version="1.5")
    for name in ALLOCATED_COLUMNS:
        assert table.column(name).null_count == table.num_rows, name


def test_readme_describes_the_split_only_when_there_is_one(run: RunFactory) -> None:
    split = (run("committed", "hourly") / "focus" / "README.md").read_text()
    plain = (run("committed", "hourly", split=False) / "focus" / "README.md").read_text()
    assert "## Split cost allocation" in split
    assert "and split cost allocation" not in split
    assert "## Split cost allocation" not in plain
    assert "and split cost allocation" in plain


@pytest.mark.parametrize(
    ("total", "weights", "expected"),
    [
        (10, [1, 1, 1], [4, 3, 3]),
        (-10, [1, 1, 1], [-4, -3, -3]),
        (0, [5, 0], [0, 0]),
        (7, [0, 3], [0, 7]),
        (1, [1, 10**12], [0, 1]),
        (10**20 + 1, [1, 1], [5 * 10**19 + 1, 5 * 10**19]),
    ],
)
def test_apportion_is_exact_and_deterministic(
    total: int, weights: list[int], expected: list[int]
) -> None:
    assert apportion(total, weights) == expected
    assert sum(expected) == total
