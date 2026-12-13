"""CUR 2.0 split cost allocation rows (``output.split_cost_allocation``).

The feature is opt-in and additive: with it off every ``split_line_item_*``
column stays null and the output is exactly what CURGen produced before it
existed; with it on, every EKS node-group hour and every ECS-on-EC2 host hour
gains one zero-cost ``AmazonEKS`` / ``AmazonECS`` row per synthesized pod or
task per vCPU and GB hour, and the host's cost is apportioned across them.

The scenario below has one EKS node group, one ECS cluster running an EC2-launch
service, and two EC2 instances tagged ``ecs-cluster`` to host its tasks, so both
paths are exercised by the same run. Every assertion is made against one real
``FluxDirector`` run, read back from Parquet.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pyarrow as pa
import pytest

from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.observers.cur2 import CUR2Observer
from curgen.scenario import load_scenario

ACCOUNT_ID = "111122223333"
CLUSTER = "kelp-ecs"
#: Every cost this module reconciles: the unblended pair plus the net and public
#: on-demand pairs, which the split rows carry separately.
COST_PAIRS = (
    ("split_line_item_split_cost", "split_line_item_unused_cost", "line_item_unblended_cost"),
    (
        "split_line_item_net_split_cost",
        "split_line_item_net_unused_cost",
        "line_item_net_unblended_cost",
    ),
    (
        "split_line_item_public_on_demand_split_cost",
        "split_line_item_public_on_demand_unused_cost",
        "pricing_public_on_demand_cost",
    ),
)

SCENARIO = f"""
scenario_name: "Split cost test"
version: "1.0"
company: "Split Co"
seed: 7

simulation:
  start_date: "2026-01-05T00:00:00"
  duration_hours: 4
  accounts:
    - {{id: '{ACCOUNT_ID}', name: split, regions: [us-east-1]}}

baseline:
  resources:
    - {{service: ec2, account_id: '{ACCOUNT_ID}', count: 2, instance_type: m5.xlarge,
       age_days: 30, tags: {{team: platform, ecs-cluster: {CLUSTER}}}}}

scripted_events:
  - {{hour: 0, action: create_eks_clusters, account_id: '{ACCOUNT_ID}', count: 1,
     cluster_name: kelp, kubernetes_version: '1.31', tags: {{team: platform}}}}
  - {{hour: 0, action: create_eks_nodegroups, account_id: '{ACCOUNT_ID}', count: 1,
     cluster_name: kelp, nodegroup_name: general, instance_types: [m5.large],
     desired_size: 2, min_size: 1, max_size: 4, disk_size: 20,
     tags: {{team: platform, service: nodes-general}}}}
  - {{hour: 0, action: create_ecs_clusters, account_id: '{ACCOUNT_ID}', count: 1,
     cluster_name: {CLUSTER}, tags: {{team: platform}}}}
  - {{hour: 0, action: create_ecs_services, account_id: '{ACCOUNT_ID}', count: 1,
     cluster_name: {CLUSTER}, service_name: web, launch_type: EC2, desired_size: 4,
     cpu: '512', memory: '1024', tags: {{team: platform}}}}
"""


def _write_scenario(tmp_path: Path, *, split: bool, scenario: str = SCENARIO) -> Path:
    """Write the test scenario with split cost allocation on or off."""
    output = "output:\n  split_cost_allocation: true\n"
    tmp_path.mkdir(parents=True, exist_ok=True)
    path = tmp_path / f"split_{'on' if split else 'off'}.yaml"
    path.write_text(scenario + (output if split else ""), encoding="utf-8")
    return path


def _run(tmp_path: Path, *, split: bool, scenario: str = SCENARIO) -> Path:
    """Run a scenario through a real director and return its run directory."""
    scenario_path = _write_scenario(tmp_path, split=split, scenario=scenario)
    output_dir = tmp_path / f"run_{'on' if split else 'off'}"
    loaded = load_scenario(str(scenario_path))
    director = FluxDirector(scenario=loaded, output_dir=output_dir)
    director.add_observer(
        CUR2Observer(
            output_dir=output_dir,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
            interval_ledger=director.interval_ledger,
            scenario=loaded,
            commitment_ledger=director.commitment_ledger,
        )
    )
    director.run()
    return output_dir


@pytest.fixture(scope="module")
def split_run(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """One run with split cost allocation on."""
    return _run(tmp_path_factory.mktemp("split_on"), split=True)


@pytest.fixture(scope="module")
def plain_run(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """One run of the same scenario with split cost allocation off."""
    return _run(tmp_path_factory.mktemp("split_off"), split=False)


def _floats(table: pa.Table, name: str) -> list[float | None]:
    """Return a float column as Python values."""
    return list(table.column(name).to_pylist())


def _strings(table: pa.Table, name: str) -> list[str | None]:
    """Return a string column as Python values."""
    return list(table.column(name).to_pylist())


class TestSplitRowsExist:
    """The opt-in run emits both host kinds, and the default run emits neither."""

    def test_both_platforms_render(self, split_run: Path) -> None:
        table = read_cur2_table(
            split_run, columns=["line_item_product_code", "split_line_item_parent_resource_id"]
        )
        products = _strings(table, "line_item_product_code")
        parents = _strings(table, "split_line_item_parent_resource_id")
        split_products = {
            product for product, parent in zip(products, parents, strict=True) if parent
        }
        assert split_products == {"AmazonEKS", "AmazonECS"}

    def test_usage_types_follow_the_region_prefix(self, split_run: Path) -> None:
        """us-east-1 is unprefixed; both dimensions and both platforms appear."""
        table = read_cur2_table(
            split_run, columns=["line_item_usage_type", "split_line_item_parent_resource_id"]
        )
        usage_types = {
            usage_type
            for usage_type, parent in zip(
                _strings(table, "line_item_usage_type"),
                _strings(table, "split_line_item_parent_resource_id"),
                strict=True,
            )
            if parent
        }
        assert usage_types == {
            "EKS-EC2-vCPU-Hours",
            "EKS-EC2-GB-Hours",
            "ECS-EC2-vCPU-Hours",
            "ECS-EC2-GB-Hours",
        }

    def test_split_rows_cost_nothing(self, split_run: Path) -> None:
        """Every cost and rate column is zero, so no invoice total moves."""
        table = read_cur2_table(split_run)
        parents = _strings(table, "split_line_item_parent_resource_id")
        for name in (
            "line_item_unblended_cost",
            "line_item_net_unblended_cost",
            "line_item_blended_cost",
            "pricing_public_on_demand_cost",
        ):
            for value, parent in zip(_floats(table, name), parents, strict=True):
                if parent:
                    assert value == 0.0, f"{name} on a split row of {parent}"
        # The rate columns are rendered as fixed-point strings.
        for name in ("line_item_unblended_rate", "pricing_public_on_demand_rate"):
            for value, parent in zip(_strings(table, name), parents, strict=True):
                if parent:
                    assert value == "0.0000000000", f"{name} on a split row of {parent}"

    def test_split_rows_are_usage_rows(self, split_run: Path) -> None:
        table = read_cur2_table(
            split_run,
            columns=[
                "line_item_line_item_type",
                "pricing_term",
                "line_item_line_item_description",
                "split_line_item_parent_resource_id",
            ],
        )
        parents = _strings(table, "split_line_item_parent_resource_id")
        for kind, term, description, parent in zip(
            _strings(table, "line_item_line_item_type"),
            _strings(table, "pricing_term"),
            _strings(table, "line_item_line_item_description"),
            parents,
            strict=True,
        ):
            if not parent:
                continue
            assert kind == "Usage"
            assert term == "On-Demand"
            assert description is not None and description.startswith("$0.00 per ")
            assert "split" in description

    def test_parent_rows_keep_null_split_columns(self, split_run: Path) -> None:
        """The host's own line items carry no split columns of their own."""
        table = read_cur2_table(split_run)
        products = _strings(table, "line_item_product_code")
        parents = _strings(table, "split_line_item_parent_resource_id")
        for product, parent in zip(products, parents, strict=True):
            if product in ("AmazonEKS", "AmazonECS"):
                continue
            assert parent is None

    def test_off_run_leaves_every_split_column_null(self, plain_run: Path) -> None:
        table = read_cur2_table(plain_run)
        split_columns = [name for name in table.schema.names if name.startswith("split_line_item_")]
        assert len(split_columns) == 11
        for name in split_columns:
            assert table.column(name).null_count == table.num_rows, name


class TestSplitRowsReconcile:
    """A host hour still bills what it billed, and the split sums to it."""

    @pytest.mark.parametrize(("split_column", "unused_column", "host_column"), COST_PAIRS)
    def test_split_plus_unused_equals_host_cost(
        self, split_run: Path, split_column: str, unused_column: str, host_column: str
    ) -> None:
        columns = [
            "line_item_resource_id",
            "line_item_usage_start_date",
            "split_line_item_parent_resource_id",
            split_column,
            unused_column,
            host_column,
        ]
        table = read_cur2_table(split_run, columns=columns)
        parents = _strings(table, "split_line_item_parent_resource_id")
        resource_ids = _strings(table, "line_item_resource_id")
        starts = list(table.column("line_item_usage_start_date").to_pylist())
        allocated = _floats(table, split_column)
        unused = _floats(table, unused_column)
        host_costs = _floats(table, host_column)

        split_totals: dict[tuple[str, datetime], float] = {}
        host_totals: dict[tuple[str, datetime], float] = {}
        for resource_id, start, parent, allocated_value, unused_value, cost in zip(
            resource_ids, starts, parents, allocated, unused, host_costs, strict=True
        ):
            assert start is not None
            if parent:
                key = (parent, start)
                split_totals[key] = (
                    split_totals.get(key, 0.0) + (allocated_value or 0.0) + (unused_value or 0.0)
                )
            else:
                key = (resource_id or "", start)
                host_totals[key] = host_totals.get(key, 0.0) + (cost or 0.0)

        matched = 0
        for key, total in split_totals.items():
            assert key in host_totals, f"split rows for {key} have no host row"
            assert abs(total - host_totals[key]) <= 1e-6, f"{key}: {total} != {host_totals[key]}"
            matched += 1
        assert matched

    def test_hosts_are_real_rows_in_the_same_output(self, split_run: Path) -> None:
        """Every parent ID is an EC2 resource ID this run actually billed."""
        table = read_cur2_table(
            split_run,
            columns=[
                "line_item_resource_id",
                "line_item_product_code",
                "split_line_item_parent_resource_id",
            ],
        )
        resource_ids = set(_strings(table, "line_item_resource_id"))
        parents = {
            parent for parent in _strings(table, "split_line_item_parent_resource_id") if parent
        }
        assert parents
        assert parents <= resource_ids

    def test_eks_parents_are_node_group_arns(self, split_run: Path) -> None:
        table = read_cur2_table(
            split_run,
            columns=["line_item_product_code", "split_line_item_parent_resource_id"],
        )
        parents = {
            parent
            for product, parent in zip(
                _strings(table, "line_item_product_code"),
                _strings(table, "split_line_item_parent_resource_id"),
                strict=True,
            )
            if product == "AmazonEKS" and parent
        }
        assert parents
        for parent in parents:
            assert parent.startswith("arn:aws:eks:"), parent
            assert ":nodegroup/" in parent

    def test_ecs_parents_are_tagged_instances(self, split_run: Path) -> None:
        table = read_cur2_table(
            split_run,
            columns=[
                "line_item_product_code",
                "split_line_item_parent_resource_id",
                "resource_tags",
            ],
        )
        parents = {}
        for product, parent, tags in zip(
            _strings(table, "line_item_product_code"),
            _strings(table, "split_line_item_parent_resource_id"),
            table.column("resource_tags").to_pylist(),
            strict=True,
        ):
            if product == "AmazonECS" and parent:
                parents[parent] = dict(tags or [])
        assert parents
        for parent, tags in parents.items():
            assert parent.startswith("i-"), parent
            assert tags["user_ecs-cluster"] == CLUSTER
            # The task's own labels ride along with the host's customer tags.
            assert tags["aws_ecs_cluster_name"] == CLUSTER
            assert "aws_ecs_service_name" in tags

    def test_split_rows_inherit_the_host_availability_zone(self, split_run: Path) -> None:
        table = read_cur2_table(
            split_run,
            columns=[
                "line_item_resource_id",
                "line_item_availability_zone",
                "split_line_item_parent_resource_id",
            ],
        )
        zones = {
            resource_id: zone
            for resource_id, zone, parent in zip(
                _strings(table, "line_item_resource_id"),
                _strings(table, "line_item_availability_zone"),
                _strings(table, "split_line_item_parent_resource_id"),
                strict=True,
            )
            if not parent
        }
        split_zones = [
            (parent, zone)
            for zone, parent in zip(
                _strings(table, "line_item_availability_zone"),
                _strings(table, "split_line_item_parent_resource_id"),
                strict=True,
            )
            if parent
        ]
        assert split_zones
        for parent, zone in split_zones:
            assert zone is not None
            if parent in zones:
                assert zone == zones[parent]

    def test_split_ratios_and_usage_are_consistent(self, split_run: Path) -> None:
        table = read_cur2_table(
            split_run,
            columns=[
                "line_item_usage_amount",
                "split_line_item_split_usage",
                "split_line_item_reserved_usage",
                "split_line_item_actual_usage",
                "split_line_item_split_usage_ratio",
                "split_line_item_parent_resource_id",
            ],
        )
        for amount, split_usage, ratio, parent in zip(
            _floats(table, "line_item_usage_amount"),
            _floats(table, "split_line_item_split_usage"),
            _floats(table, "split_line_item_split_usage_ratio"),
            _strings(table, "split_line_item_parent_resource_id"),
            strict=True,
        ):
            if not parent:
                continue
            assert amount == pytest.approx(split_usage)
            assert ratio is not None and 0.0 < ratio <= 1.0


class TestSplitRowsDoNotChangeTheBill:
    """Invoice totals and every non-split row are identical to the opt-in-off run."""

    def test_invoice_totals_match_the_off_run(self, split_run: Path, plain_run: Path) -> None:
        def total(run_dir: Path) -> float:
            table = read_cur2_table(
                run_dir,
                columns=["line_item_unblended_cost", "pricing_public_on_demand_cost"],
            )
            return sum(value or 0.0 for value in _floats(table, "line_item_unblended_cost"))

        assert total(split_run) == pytest.approx(total(plain_run), abs=1e-9)

    def test_non_split_rows_are_unchanged(self, split_run: Path, plain_run: Path) -> None:
        """Every column but the row ID matches the opt-in-off run row for row."""
        table = read_cur2_table(split_run)
        split_parents = _strings(table, "split_line_item_parent_resource_id")
        columns = [
            name
            for name in table.schema.names
            if name != "identity_line_item_id"
            and (name.startswith("split_line_item_") is False)
            and name != "resource_tags"
            and name != "tags"
        ]
        host_rows = table.filter(pa.array([parent is None for parent in split_parents])).select(
            columns
        )
        plain_rows = read_cur2_table(plain_run, columns=columns)
        assert host_rows.num_rows == plain_rows.num_rows
        assert host_rows.to_pylist() == plain_rows.to_pylist()


class TestSplitRowsAreDeterministic:
    """Two runs of the same scenario produce byte-identical Parquet."""

    def test_two_runs_match(self, tmp_path: Path) -> None:
        first = _run(tmp_path / "first", split=True)
        second = _run(tmp_path / "second", split=True)
        first_files = sorted((first / "cur2").rglob("*.parquet"))
        second_files = sorted((second / "cur2").rglob("*.parquet"))
        assert [path.name for path in first_files] == [path.name for path in second_files]
        for first_file, second_file in zip(first_files, second_files, strict=True):
            assert first_file.read_bytes() == second_file.read_bytes(), first_file.name

    def test_split_rows_are_ordered_by_usage_start(self, split_run: Path) -> None:
        table = read_cur2_table(split_run, columns=["line_item_usage_start_date"])
        starts = list(table.column("line_item_usage_start_date").to_pylist())
        assert starts == sorted(starts)


class TestManifestRecordsTheFlag:
    """The manifest's output block reports the effective switch."""

    def test_manifest_records_on(self, split_run: Path) -> None:
        manifest: dict[str, Any] = json.loads((split_run / "manifest.json").read_text())
        assert manifest["output"]["split_cost_allocation"] is True

    def test_manifest_records_off(self, plain_run: Path) -> None:
        manifest: dict[str, Any] = json.loads((plain_run / "manifest.json").read_text())
        assert manifest["output"]["split_cost_allocation"] is False


def test_fargate_services_get_no_split_rows(tmp_path: Path) -> None:
    """AWS splits only EC2-hosted capacity; a Fargate service bills its own rows."""
    scenario = SCENARIO.replace("launch_type: EC2", "launch_type: FARGATE").replace(
        f"tags: {{team: platform, ecs-cluster: {CLUSTER}}}", "tags: {team: platform}"
    )
    scenario_path = tmp_path / "fargate.yaml"
    scenario_path.write_text(
        scenario + "output:\n  split_cost_allocation: true\n", encoding="utf-8"
    )
    output_dir = tmp_path / "fargate"
    loaded = load_scenario(str(scenario_path))
    director = FluxDirector(scenario=loaded, output_dir=output_dir)
    director.add_observer(
        CUR2Observer(
            output_dir=output_dir,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
            interval_ledger=director.interval_ledger,
            scenario=loaded,
        )
    )
    director.run()

    table = read_cur2_table(
        output_dir, columns=["line_item_product_code", "split_line_item_parent_resource_id"]
    )
    split_products = {
        product
        for product, parent in zip(
            _strings(table, "line_item_product_code"),
            _strings(table, "split_line_item_parent_resource_id"),
            strict=True,
        )
        if parent
    }
    # The EKS node group still splits; the Fargate service adds no ECS rows.
    assert split_products == {"AmazonEKS"}


def test_split_cost_requires_a_container_host(tmp_path: Path) -> None:
    """A workload with neither an EKS node group nor a tagged instance emits none."""
    scenario = """
scenario_name: "No hosts"
version: "1.0"
company: "Split Co"
seed: 3
simulation:
  start_date: "2026-01-05T00:00:00"
  duration_hours: 3
  accounts:
    - {id: '111122223333', name: split, regions: [us-east-1]}
scripted_events:
  - {hour: 0, action: launch_instances, account_id: '111122223333', count: 2,
     instance_type: m5.large, tags: {team: platform}}
"""
    scenario_path = tmp_path / "no_hosts.yaml"
    scenario_path.write_text(scenario + "output:\n  split_cost_allocation: true\n")
    output_dir = tmp_path / "no_hosts"
    loaded = load_scenario(str(scenario_path))
    director = FluxDirector(scenario=loaded, output_dir=output_dir)
    director.add_observer(
        CUR2Observer(
            output_dir=output_dir,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
            interval_ledger=director.interval_ledger,
            scenario=loaded,
        )
    )
    director.run()

    table = read_cur2_table(output_dir, columns=["split_line_item_parent_resource_id"])
    assert table.column("split_line_item_parent_resource_id").null_count == table.num_rows
    assert table.num_rows > 0


def test_split_rows_stay_hourly_under_aggregation(tmp_path: Path) -> None:
    """Daily host rows still total the day's hourly split rows."""
    scenario = (
        SCENARIO.replace("duration_hours: 4", "duration_hours: 72")
        + "output:\n"
        + "  split_cost_allocation: true\n"
        + "  cur:\n"
        + "    aggregation_enabled: true\n"
        + "    hourly_window_days: 1\n"
    )
    scenario_path = tmp_path / "aggregated.yaml"
    scenario_path.write_text(scenario, encoding="utf-8")
    output_dir = tmp_path / "aggregated"
    loaded = load_scenario(str(scenario_path))
    director = FluxDirector(scenario=loaded, output_dir=output_dir)
    director.add_observer(
        CUR2Observer(
            output_dir=output_dir,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
            interval_ledger=director.interval_ledger,
            scenario=loaded,
        )
    )
    director.run()

    columns = [
        "line_item_resource_id",
        "line_item_usage_start_date",
        "line_item_usage_end_date",
        "line_item_unblended_cost",
        "split_line_item_parent_resource_id",
        "split_line_item_split_cost",
        "split_line_item_unused_cost",
    ]
    table = read_cur2_table(output_dir, columns=columns)
    starts = list(table.column("line_item_usage_start_date").to_pylist())
    ends = list(table.column("line_item_usage_end_date").to_pylist())
    parents = _strings(table, "split_line_item_parent_resource_id")
    resource_ids = _strings(table, "line_item_resource_id")
    costs = _floats(table, "line_item_unblended_cost")
    allocated = _floats(table, "split_line_item_split_cost")
    unused = _floats(table, "split_line_item_unused_cost")

    split_by_day: dict[tuple[str, object], float] = {}
    host_by_day: dict[tuple[str, object], float] = {}
    daily_host_rows = 0
    for resource_id, start, end, parent, cost, allocated_value, unused_value in zip(
        resource_ids, starts, ends, parents, costs, allocated, unused, strict=True
    ):
        assert start is not None and end is not None
        if parent:
            # Split rows never roll up, even before the aggregation cutoff.
            assert end - start == timedelta(hours=1)
            key = (parent, start.date())
            split_by_day[key] = (
                split_by_day.get(key, 0.0) + (allocated_value or 0.0) + (unused_value or 0.0)
            )
        else:
            if end - start > timedelta(hours=1):
                daily_host_rows += 1
            key = (resource_id or "", start.date())
            host_by_day[key] = host_by_day.get(key, 0.0) + (cost or 0.0)
    assert daily_host_rows, "the run should have rolled some host rows up to a day"
    assert split_by_day
    assert set(split_by_day) <= set(host_by_day)
    for key, total in split_by_day.items():
        parent, _ = key
        if parent.startswith("arn:aws:eks:"):
            # A node group's pods exist for every hour it bills, so the day's
            # hourly split rows must total its daily row exactly.
            assert abs(total - host_by_day[key]) <= 1e-6, f"{key}: {total} != {host_by_day[key]}"
        else:
            # An ECS cluster's first hour can have hosts but no tasks yet;
            # that hour stays on the host row and is simply unattributed.
            assert total <= host_by_day[key] + 1e-6, f"{key}: {total} > {host_by_day[key]}"


COMMITTED_SCENARIO = f"""
scenario_name: "Split cost with commitments"
version: "1.0"
company: "Split Co"
seed: 7

simulation:
  start_date: "2026-01-05T00:00:00"
  # Two calendar days, so the adjustment scenarios built on this one can carry a
  # credit (its window is whole days).
  duration_hours: 30
  accounts:
    - {{id: '{ACCOUNT_ID}', name: split, regions: [us-east-1]}}

baseline:
  resources:
    - {{service: ec2, account_id: '{ACCOUNT_ID}', count: 2, instance_type: m5.xlarge,
       age_days: 30, tags: {{team: platform, ecs-cluster: {CLUSTER}}}}}

# A regional RI covers the node group's two m5.large nodes exactly; the Compute
# Savings Plan then covers the first slice of the ECS hosts' on-demand spend.
# The EDP agreement nets every `*_net_*` column of 10%, so a host hour's net
# effective cost differs from its gross one and the split's `net_` pair has
# something to prove: it must follow the net columns, not the gross ones. EC2 and
# EKS node groups both bill as `ec2`, so the hosts themselves are discounted.
discount:
  type: edp
  percent: 10
  services:
    ec2: 12

commitments:
  - type: reserved_instance
    name: ri-m5-large
    region: us-east-1
    instance_type: m5.large
    count: 2
    scope: Region
    payment_option: No Upfront
    term: 1yr
    owner_account_id: '{ACCOUNT_ID}'
    sharing_enabled: true
    discount_rate: "0.40"
  - type: savings_plan
    name: sp-compute
    offering_type: ComputeSavingsPlans
    hourly_commitment: "0.05"
    term: 1yr
    payment_option: No Upfront
    owner_account_id: '{ACCOUNT_ID}'
    sharing_enabled: true

scripted_events:
  - {{hour: 0, action: create_eks_clusters, account_id: '{ACCOUNT_ID}', count: 1,
     cluster_name: kelp, kubernetes_version: '1.31', tags: {{team: platform}}}}
  - {{hour: 0, action: create_eks_nodegroups, account_id: '{ACCOUNT_ID}', count: 1,
     cluster_name: kelp, nodegroup_name: general, instance_types: [m5.large],
     desired_size: 2, min_size: 1, max_size: 4, disk_size: 20,
     tags: {{team: platform, service: nodes-general}}}}
  - {{hour: 0, action: create_ecs_clusters, account_id: '{ACCOUNT_ID}', count: 1,
     cluster_name: {CLUSTER}, tags: {{team: platform}}}}
  - {{hour: 0, action: create_ecs_services, account_id: '{ACCOUNT_ID}', count: 1,
     cluster_name: {CLUSTER}, service_name: web, launch_type: EC2, desired_size: 4,
     cpu: '512', memory: '1024', tags: {{team: platform}}}}
"""

#: Line item types a host's own charges are made of, and so the only rows the
#: split may be read from. A discount line item copies its charge's identity --
#: resource ID included -- while billing the rate it removes, and an adjustment
#: bills an account-and-product amount, so neither is part of what a host hour's
#: rows bill; the split pass excludes both by type for the same reason.
CHARGE_LINE_ITEM_TYPES = frozenset(
    {"Usage", "DiscountedUsage", "SavingsPlanCoveredUsage", "SavingsPlanNegation"}
)

#: Columns a host hour's amortized cost is assembled from, by line item type,
#: exactly as the output spec documents it.
EFFECTIVE_COLUMNS = {
    "DiscountedUsage": "reservation_effective_cost",
    "SavingsPlanCoveredUsage": "savings_plan_savings_plan_effective_cost",
    "SavingsPlanNegation": "savings_plan_savings_plan_effective_cost",
}
NET_COLUMNS = {
    "DiscountedUsage": "reservation_net_effective_cost",
    "SavingsPlanCoveredUsage": "savings_plan_net_savings_plan_effective_cost",
    "SavingsPlanNegation": "savings_plan_net_savings_plan_effective_cost",
}


def _row_value(row: dict[str, Any], name: str) -> float:
    """Return a money column's value, treating null as zero."""
    return float(row[name] or 0.0)


def _row_effective(row: dict[str, Any]) -> float:
    """Return one row's amortized (effective) cost."""
    column = EFFECTIVE_COLUMNS.get(row["line_item_line_item_type"], "line_item_unblended_cost")
    value = row[column]
    return float(value if value is not None else _row_value(row, "line_item_unblended_cost"))


def _row_net(row: dict[str, Any]) -> float:
    """Return one row's net effective cost, falling back to its gross figure."""
    column = NET_COLUMNS.get(row["line_item_line_item_type"], "line_item_net_unblended_cost")
    value = row[column]
    return float(value) if value is not None else _row_effective(row)


class TestCommitmentCoveredHosts:
    """A covered host hour is split at its amortized cost, not its list price."""

    @pytest.fixture(scope="class")
    @classmethod
    def committed_run(cls, tmp_path_factory: pytest.TempPathFactory) -> Path:
        return _run(
            tmp_path_factory.mktemp("split_committed"), split=True, scenario=COMMITTED_SCENARIO
        )

    def _rows(self, run_dir: Path) -> list[dict[str, Any]]:
        columns = [
            "line_item_resource_id",
            "line_item_usage_start_date",
            "line_item_line_item_type",
            "line_item_unblended_cost",
            "line_item_net_unblended_cost",
            "reservation_effective_cost",
            "reservation_net_effective_cost",
            "savings_plan_savings_plan_effective_cost",
            "savings_plan_net_savings_plan_effective_cost",
            "pricing_public_on_demand_cost",
            "split_line_item_parent_resource_id",
            "split_line_item_split_cost",
            "split_line_item_unused_cost",
            "split_line_item_net_split_cost",
            "split_line_item_net_unused_cost",
        ]
        return read_cur2_table(run_dir, columns=columns).to_pylist()

    def test_a_reservation_and_a_plan_cover_the_hosts(self, committed_run: Path) -> None:
        """The fixture only proves anything if both commitments actually cover usage."""
        host_types = {
            row["line_item_line_item_type"]
            for row in self._rows(committed_run)
            if row["split_line_item_parent_resource_id"] is None
            and row["line_item_resource_id"] in _host_ids(committed_run)
        }
        assert "DiscountedUsage" in host_types
        assert "SavingsPlanCoveredUsage" in host_types

    def test_split_reconciles_to_the_amortized_cost(self, committed_run: Path) -> None:
        split_totals: dict[tuple[str, Any], float] = {}
        net_totals: dict[tuple[str, Any], float] = {}
        effective_totals: dict[tuple[str, Any], float] = {}
        net_effective_totals: dict[tuple[str, Any], float] = {}
        gross_totals: dict[tuple[str, Any], float] = {}
        for row in self._rows(committed_run):
            key = (
                row["split_line_item_parent_resource_id"] or row["line_item_resource_id"],
                row["line_item_usage_start_date"],
            )
            if row["split_line_item_parent_resource_id"]:
                split_totals[key] = (
                    split_totals.get(key, 0.0)
                    + _row_value(row, "split_line_item_split_cost")
                    + _row_value(row, "split_line_item_unused_cost")
                )
                net_totals[key] = (
                    net_totals.get(key, 0.0)
                    + _row_value(row, "split_line_item_net_split_cost")
                    + _row_value(row, "split_line_item_net_unused_cost")
                )
            else:
                if row["line_item_line_item_type"] not in CHARGE_LINE_ITEM_TYPES:
                    # A discount or adjustment row is not the host's own charge,
                    # even when it carries the host's resource ID.
                    continue
                effective_totals[key] = effective_totals.get(key, 0.0) + _row_effective(row)
                net_effective_totals[key] = net_effective_totals.get(key, 0.0) + _row_net(row)
                gross_totals[key] = gross_totals.get(key, 0.0) + _row_value(
                    row, "line_item_unblended_cost"
                )

        assert split_totals
        covered = 0
        discounted = 0
        for key, total in split_totals.items():
            assert key in effective_totals, f"split rows for {key} have no host row"
            assert abs(total - effective_totals[key]) <= 1e-6, (
                f"{key}: split {total} != effective {effective_totals[key]}"
            )
            assert abs(net_totals[key] - net_effective_totals[key]) <= 1e-6, (
                f"{key}: net split {net_totals[key]} != net effective {net_effective_totals[key]}"
            )
            if abs(effective_totals[key] - gross_totals[key]) > 1e-6:
                covered += 1
            if abs(net_effective_totals[key] - effective_totals[key]) > 1e-6:
                discounted += 1
        assert covered, "no host hour had a commitment discount to prove the basis against"
        assert discounted, (
            "every host hour's net cost equalled its gross one: the scenario declares an EDP "
            "discount, so the net basis has nothing to prove"
        )

    def test_invoice_totals_are_unchanged_by_the_split(self, committed_run: Path) -> None:
        plain = _run(
            Path(committed_run.parent) / "committed_plain",
            split=False,
            scenario=COMMITTED_SCENARIO,
        )

        def total(run_dir: Path) -> float:
            table = read_cur2_table(run_dir, columns=["line_item_unblended_cost"])
            return sum(value or 0.0 for value in _floats(table, "line_item_unblended_cost"))

        assert total(committed_run) == pytest.approx(total(plain), abs=1e-9)


#: The committed scenario plus the two billing adjustments that carry an
#: account-level amount: a credit drawn down against eligible charges and a tax
#: rate on the period's net charges. Neither may move a single split figure.
ADJUSTED_SCENARIO = (
    COMMITTED_SCENARIO
    + f"""
credits:
  - name: support-credit
    amount: "4.00"
    account_ids: ['{ACCOUNT_ID}']

tax:
  - tax_type: USSalesTax
    rate: "0.08"
"""
)

#: Every split figure a host's cost basis decides, so two runs can be compared
#: row for row.
SPLIT_COLUMNS = (
    "line_item_resource_id",
    "line_item_usage_start_date",
    "line_item_usage_type",
    "split_line_item_parent_resource_id",
    "split_line_item_reserved_usage",
    "split_line_item_actual_usage",
    "split_line_item_split_usage",
    "split_line_item_split_usage_ratio",
    "split_line_item_split_cost",
    "split_line_item_unused_cost",
    "split_line_item_net_split_cost",
    "split_line_item_net_unused_cost",
    "split_line_item_public_on_demand_split_cost",
    "split_line_item_public_on_demand_unused_cost",
)


def _split_row_tuples(run_dir: Path) -> list[tuple[Any, ...]]:
    """Return every split cost row of a run, as comparable tuples, in file order."""
    table = read_cur2_table(run_dir, columns=list(SPLIT_COLUMNS))
    rows = table.to_pylist()
    return [
        tuple(row[name] for name in SPLIT_COLUMNS)
        for row in rows
        if row["split_line_item_parent_resource_id"]
    ]


class TestAdjustmentsLeaveSplitsAlone:
    """A credit or tax row never enters a host's cost basis.

    Both render after the period's charges and bill an account-and-product
    amount, but a refund may name the resource it reverses, so the split pass has
    to exclude them by line item type rather than trust that no host ID appears.
    """

    @pytest.fixture(scope="class")
    @classmethod
    def runs(cls, tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
        root = tmp_path_factory.mktemp("split_adjusted")
        return (
            _run(root / "plain", split=True, scenario=COMMITTED_SCENARIO),
            _run(root / "adjusted", split=True, scenario=ADJUSTED_SCENARIO),
        )

    def test_the_adjusted_run_carries_credit_and_tax_rows(self, runs: tuple[Path, Path]) -> None:
        """The fixture only proves anything if the adjustments actually rendered."""
        _, adjusted = runs
        table = read_cur2_table(adjusted, columns=["line_item_line_item_type"])
        assert {"Credit", "Tax"} <= set(_strings(table, "line_item_line_item_type"))

    def test_split_rows_are_unchanged(self, runs: tuple[Path, Path]) -> None:
        plain, adjusted = runs
        assert _split_row_tuples(plain)
        assert _split_row_tuples(adjusted) == _split_row_tuples(plain)


def _host_ids(run_dir: Path) -> set[str]:
    """Return every split row's parent, i.e. the run's container hosts."""
    table = read_cur2_table(run_dir, columns=["split_line_item_parent_resource_id"])
    return {parent for parent in _strings(table, "split_line_item_parent_resource_id") if parent}
