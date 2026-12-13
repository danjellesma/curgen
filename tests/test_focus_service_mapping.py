"""FOCUS service identity follows the AWS product code CUR 2.0 emits.

AWS's own FOCUS export names a service after the product the usage bills
under, so every row CUR 2.0 marks ``AmazonEC2`` is ``Amazon Elastic Compute
Cloud`` in FOCUS -- including EBS volumes, NAT Gateways and EKS node groups,
which the resource-type-keyed table used to name differently. This module runs
one scenario with all three plus a Reserved Instance and checks every FOCUS
row against the product code of the CUR rows for the same resource.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path

import pytest

from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.focus_files import read_focus_table
from curgen.focus_metadata import focus_service_info
from curgen.observers.cur2 import CUR2Observer
from curgen.observers.focus import FocusObserver
from curgen.scenario import load_scenario

REGION = "us-east-1"

_SCENARIO_YAML = """\
scenario_name: focus-service-mapping
company: Test Corp
seed: 42
simulation:
  start_date: "2024-01-01T00:00:00"
  duration_hours: 8
  accounts:
    - id: "123456789012"
      name: Production
      regions: [us-east-1]
commitments:
  - type: reserved_instance
    name: mapping-ri
    region: us-east-1
    instance_type: m5.large
    count: 1
    payment_option: No Upfront
    term: 1yr
    discount_rate: "0.4"
scripted_events:
  - hour: 0
    action: launch_instances
    count: 1
    instance_type: m5.large
  - hour: 0
    action: create_volumes
    count: 2
    volume_type: gp3
    size_gb: 100
  - hour: 0
    action: create_nat_gateways
    count: 1
  - hour: 0
    action: create_eks_clusters
    count: 1
    cluster_name: mapping-cluster
  - hour: 0
    action: create_eks_nodegroups
    count: 1
    cluster_name: mapping-cluster
    instance_types: [t3.medium]
    desired_size: 1
"""

#: Usage types that identify one resource of each product sharing AmazonEC2.
_EBS_USAGE_PREFIX = "EBS:VolumeUsage"
_NAT_USAGE_TYPE = "NatGateway-Hours"
_NODE_USAGE_TYPE = "BoxUsage:t3.medium"


def _run(tmp_path: Path) -> tuple[Path, list[dict], list[dict]]:
    """Run the scenario with CUR 2.0 and FOCUS observers; return both row sets."""
    scenario_path = tmp_path / "scenario.yaml"
    scenario_path.write_text(_SCENARIO_YAML, encoding="utf-8")
    scenario = load_scenario(str(scenario_path))
    output = tmp_path / "run"
    output.mkdir()
    director = FluxDirector(scenario=scenario, output_dir=output, scenario_path=str(scenario_path))
    director.add_observer(
        CUR2Observer(
            output,
            director.world,
            director.pricing_loader,
            director.interval_ledger,
            scenario,
            commitment_ledger=director.commitment_ledger,
        )
    )
    director.add_observer(
        FocusObserver(
            output,
            director.world,
            director.pricing_loader,
            director.interval_ledger,
            scenario,
            commitment_ledger=director.commitment_ledger,
        )
    )
    director.run()
    return (
        output,
        read_cur2_table(output).to_pylist(),
        read_focus_table(output).to_pylist(),
    )


def _product_code_by_resource(cur_rows: list[dict]) -> dict[str, str]:
    """Map every CUR resource ID to the single product code it bills under."""
    codes: dict[str, set[str]] = defaultdict(set)
    for row in cur_rows:
        resource_id = row["line_item_resource_id"]
        if resource_id:
            codes[resource_id].add(row["line_item_product_code"])
    return {
        resource_id: next(iter(found)) for resource_id, found in codes.items() if len(found) == 1
    }


def _resource_by_usage_type(cur_rows: list[dict], predicate: Callable[[str], bool]) -> str:
    """Return the resource ID of the first CUR row whose usage type matches."""
    for row in cur_rows:
        if predicate(row["line_item_usage_type"]):
            return str(row["line_item_resource_id"])
    raise AssertionError("expected usage type not found in CUR output")


@pytest.fixture(scope="module")
def run(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, list[dict], list[dict]]:
    """Run the scenario once with CUR 2.0 and FOCUS observers attached."""
    return _run(tmp_path_factory.mktemp("focus-service-mapping"))


class TestServiceNameFollowsProductCode:
    """Every FOCUS row names the service its CUR product code maps to."""

    def test_every_focus_row_matches_its_cur_product_code(
        self, run: tuple[Path, list[dict], list[dict]]
    ) -> None:
        _, cur_rows, focus_rows = run
        codes = _product_code_by_resource(cur_rows)
        assert codes, "expected CUR rows with resource IDs"

        mismatches = [
            (
                row["ResourceId"],
                row["ServiceName"],
                focus_service_info(codes[row["ResourceId"]]).name,
            )
            for row in focus_rows
            if row["ResourceId"] in codes
            and row["ServiceName"] != focus_service_info(codes[row["ResourceId"]]).name
        ]
        assert not mismatches
        assert sum(1 for row in focus_rows if row["ResourceId"] in codes) > 0

    def test_commitment_rows_use_the_reserved_products_service_name(
        self, run: tuple[Path, list[dict], list[dict]]
    ) -> None:
        _, cur_rows, focus_rows = run
        codes = _product_code_by_resource(cur_rows)
        commitment_rows = [row for row in focus_rows if row["ResourceId"] not in codes]
        assert commitment_rows, "expected the reservation's purchase rows"
        assert {row["ServiceName"] for row in commitment_rows} == {
            focus_service_info("AmazonEC2").name
        }

    def test_ebs_nat_and_eks_nodes_all_name_ec2(
        self, run: tuple[Path, list[dict], list[dict]]
    ) -> None:
        _, cur_rows, focus_rows = run
        ids = {
            "ebs": _resource_by_usage_type(
                cur_rows, lambda usage_type: usage_type.startswith(_EBS_USAGE_PREFIX)
            ),
            "nat": _resource_by_usage_type(
                cur_rows, lambda usage_type: usage_type == _NAT_USAGE_TYPE
            ),
            "node": _resource_by_usage_type(
                cur_rows, lambda usage_type: usage_type == _NODE_USAGE_TYPE
            ),
        }
        expected = focus_service_info("AmazonEC2").name
        for kind, resource_id in ids.items():
            names = {row["ServiceName"] for row in focus_rows if row["ResourceId"] == resource_id}
            assert names == {expected}, kind

    def test_service_name_and_sku_agree_across_committed_and_uncommitted_rows(
        self, run: tuple[Path, list[dict], list[dict]]
    ) -> None:
        _, _, focus_rows = run
        seen: dict[tuple[str, str], set[tuple[str, str]]] = defaultdict(set)
        for row in focus_rows:
            if row["ResourceId"] is not None:
                seen[(row["ResourceId"], row["SkuMeter"])].add((row["ServiceName"], row["SkuId"]))
        conflicting = {key: values for key, values in seen.items() if len(values) > 1}
        assert not conflicting
        assert any(row["CommitmentDiscountStatus"] is not None for row in focus_rows)

    def test_sku_price_id_has_one_list_unit_price(
        self, run: tuple[Path, list[dict], list[dict]]
    ) -> None:
        _, _, focus_rows = run
        prices: dict[str, set[Decimal]] = defaultdict(set)
        for row in focus_rows:
            if row["SkuPriceId"] is not None:
                prices[row["SkuPriceId"]].add(row["ListUnitPrice"])
        conflicting = {key: values for key, values in prices.items() if len(values) > 1}
        assert not conflicting
