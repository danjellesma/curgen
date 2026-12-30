"""EBS: line item prices per volume type, and attaching and detaching volumes.

The bill and ground truth over a lifecycle are in test_service_billing.py; refusals
shared by every service and attribute bounds are in test_service_guards.py.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from curgen.director import FluxDirector
from curgen.line_item_descriptions import describe_usage
from curgen.models import EBSResource, EBSState, ResourceState
from curgen.pricing import PricingLoader
from tests.service_helpers import (
    ACCOUNT,
    REGION,
    SECONDS_PER_HOUR,
    assert_line_items,
    make_director,
    rates,
    run_events,
)

HOURS_PER_MONTH = 730


@pytest.mark.parametrize(
    ("iops", "throughput", "billed_iops", "billed_mbps"),
    [
        (3000, 125, 0, 0),
        (3001, 126, 1, 1),
        (6000, 325, 3000, 200),
    ],
)
def test_gp3_bills_only_performance_above_the_free_baseline(
    iops: int, throughput: int, billed_iops: int, billed_mbps: int
) -> None:
    """3,000 IOPS and 125 MB/s are included in the gp3 storage price."""
    loader = PricingLoader()
    rate = rates(loader, "ebs")["gp3"]
    assert_line_items(
        loader.price_ebs("gp3", 730, iops, throughput),
        [
            ("EBS:VolumeUsage.gp3", "GB-Mo", 1, rate["gb_month_price"]),
            (
                "EBS:VolumeP-IOPS.gp3",
                "IOPS-Mo",
                billed_iops / HOURS_PER_MONTH,
                rate["iops_price_per_month"],
            ),
            (
                "EBS:VolumeP-Throughput.gp3",
                "GiBps-mo",
                billed_mbps / 1024 / HOURS_PER_MONTH,
                rate["throughput_price_per_mbps_month"] * 1024,
            ),
        ],
    )


def test_gp3_throughput_is_billed_in_gibps_month_at_the_exact_converted_rate() -> None:
    """75 MiB/s above baseline for one hour is 75/1024 GiBps-mo at 1024x the per-MiBps rate."""
    loader = PricingLoader()
    items = loader.price_ebs("gp3", 730, iops=3000, throughput=200, region="us-east-1")
    throughput = items[2]
    assert throughput.usage_type == "EBS:VolumeP-Throughput.gp3"
    assert throughput.unit == "GiBps-mo"
    assert throughput.quantity == Decimal("75") / Decimal("1024") / Decimal(HOURS_PER_MONTH)
    assert throughput.rate == Decimal("40.96")
    assert float(throughput.cost) == pytest.approx(75 / HOURS_PER_MONTH * 0.04)
    assert loader.get_ebs_hourly_price(
        "gp3", 730, iops=3000, throughput=200, region="us-east-1"
    ) == pytest.approx(0.08 + 75 / HOURS_PER_MONTH * 0.04)
    assert (
        describe_usage(
            product_code="AmazonEC2",
            usage_type=throughput.usage_type,
            operation=throughput.operation,
            pricing_unit=throughput.unit,
            rate=float(throughput.rate),
            region="us-east-1",
        )
        == "$0.04 per provisioned MiBps-month of gp3 - US East (N. Virginia)"
    )


def test_gp3_without_stated_performance_costs_only_its_storage() -> None:
    """Leaving IOPS and throughput unset means the free baseline."""
    loader = PricingLoader()
    assert loader.get_ebs_hourly_price("gp3", 730) == pytest.approx(
        rates(loader, "ebs")["gp3"]["gb_month_price"]
    )


@pytest.mark.parametrize(("volume_type", "suffix"), [("io1", "piops"), ("io2", "io2")])
def test_provisioned_iops_volumes_bill_every_iops(volume_type: str, suffix: str) -> None:
    """io1 and io2 have no free baseline; io1 keeps its legacy "piops" usage type."""
    loader = PricingLoader()
    rate = rates(loader, "ebs")[volume_type]
    assert_line_items(
        loader.price_ebs(volume_type, 730, iops=7300),
        [
            (f"EBS:VolumeUsage.{suffix}", "GB-Mo", 1, rate["gb_month_price"]),
            (f"EBS:VolumeP-IOPS.{suffix}", "IOPS-Mo", 10, rate["iops_price_per_month"]),
        ],
    )


@pytest.mark.parametrize("volume_type", ["gp2", "st1", "sc1"])
def test_other_volumes_bill_storage_only(volume_type: str) -> None:
    """IOPS and throughput are not separately priced for these types."""
    loader = PricingLoader()
    assert_line_items(
        loader.price_ebs(volume_type, 1460, iops=6000, throughput=500),
        [
            (
                f"EBS:VolumeUsage.{volume_type}",
                "GB-Mo",
                2,
                rates(loader, "ebs")[volume_type]["gb_month_price"],
            )
        ],
    )


def test_storage_product_family(tmp_path: Path) -> None:
    """EBS rows sit in the Storage family of AmazonEC2, not Compute Instance."""
    run = run_events(
        tmp_path,
        [{"hour": 0, "action": "create_volumes", "volume_type": "gp3", "size_gb": 100}],
        hours=2,
    )
    assert run.cur_rows
    for row in run.cur_rows:
        product = dict(row["product"])
        assert row["product_servicecode"] == "AmazonEC2"
        assert row["product_product_family"] == "Storage"
        assert product["product_name"] == "Amazon Elastic Compute Cloud"
        assert product["region"] == REGION
        assert product["volume_type"] == "General Purpose"
        assert product["volume_api_name"] == "gp3"
        assert product["storage_media"] == "SSD-backed"


@pytest.fixture
def attachable(tmp_path: Path) -> tuple[FluxDirector, EBSResource, str]:
    """An available volume and a running instance."""
    director = make_director(tmp_path)
    volume_id = director.create_volume("gp3", 100, ACCOUNT, REGION)
    instance_id = director.launch_instance("t3.micro", ACCOUNT, REGION)
    director.env.run(until=SECONDS_PER_HOUR)
    volume = director.world.get_resource(volume_id)
    assert isinstance(volume, EBSResource)
    return director, volume, instance_id


def test_attach_and_detach(attachable: tuple[FluxDirector, EBSResource, str]) -> None:
    """An attached volume cannot be attached again or deleted until it is detached."""
    director, volume, instance_id = attachable

    assert director.detach_volume(volume.id) is False
    assert director.attach_volume(volume.id, instance_id)
    assert (volume.ebs_state, volume.attached_instance_id) == (EBSState.IN_USE, instance_id)
    assert director.attach_volume(volume.id, instance_id) is False
    assert director.delete_volume(volume.id) is False
    assert volume.ebs_state is EBSState.IN_USE

    assert director.detach_volume(volume.id)
    assert (volume.ebs_state, volume.attached_instance_id) == (EBSState.AVAILABLE, None)
    assert director.delete_volume(volume.id)


def test_attach_needs_an_ec2_instance(attachable: tuple[FluxDirector, EBSResource, str]) -> None:
    """A missing instance id, or the id of something else, leaves the volume available."""
    director, volume, _ = attachable
    for target in ("i-missing", volume.id):
        assert director.attach_volume(volume.id, target) is False
        assert (volume.ebs_state, volume.attached_instance_id) == (EBSState.AVAILABLE, None)


@pytest.mark.parametrize("stop_first", [False, True])
def test_termination_detaches_volumes(
    attachable: tuple[FluxDirector, EBSResource, str], stop_first: bool
) -> None:
    """Volumes outlive their instance, unattached; stopping it keeps them attached."""
    director, volume, instance_id = attachable
    other_id = director.create_volume("gp3", 100, ACCOUNT, REGION)
    director.env.run(until=2 * SECONDS_PER_HOUR)
    other = director.world.get_resource(other_id)
    assert isinstance(other, EBSResource)
    for volume_id in (volume.id, other_id):
        assert director.attach_volume(volume_id, instance_id)
    if stop_first:
        assert director.stop_instance(instance_id)
        director.env.run(until=3 * SECONDS_PER_HOUR)
        assert volume.attached_instance_id == instance_id

    assert director.terminate_instance(instance_id)
    director.env.run(until=4 * SECONDS_PER_HOUR)
    for detached in (volume, other):
        assert detached.state is ResourceState.RUNNING
        assert (detached.ebs_state, detached.attached_instance_id) == (EBSState.AVAILABLE, None)
    assert director.attach_volume(volume.id, instance_id) is False
    assert volume.ebs_state is EBSState.AVAILABLE
    assert director.delete_volume(volume.id)


def test_volume_bills_after_termination_until_it_is_deleted(tmp_path: Path) -> None:
    """The volume costs the same without its instance, and can then be deleted."""
    run = run_events(
        tmp_path,
        [
            {"hour": 0, "action": "create_volumes", "count": 1, "volume_type": "gp3"},
            {"hour": 0, "action": "launch_instances", "count": 1},
            {"hour": 1, "action": "attach_volumes", "count": 1, "selector": "volume_type=gp3"},
            {
                "hour": 3,
                "action": "terminate_instances",
                "count": 1,
                "selector": "resource_type=ec2",
            },
            {"hour": 5, "action": "delete_volumes", "count": 1, "selector": "volume_type=gp3"},
        ],
        hours=8,
    )
    assert run.director.refused_actions == []
    volume_costs = {
        row["line_item_usage_start_date"].hour: float(row["line_item_unblended_cost"])
        for row in run.cur_rows
        if "VolumeUsage" in row["line_item_usage_type"]
    }
    assert volume_costs[4] == volume_costs[2] > 0
    assert not {6, 7} & volume_costs.keys()


def test_modify_changes_only_what_is_given(
    attachable: tuple[FluxDirector, EBSResource, str],
) -> None:
    """An attached volume can be resized in place without touching its performance."""
    director, volume, instance_id = attachable
    assert director.modify_volume(volume.id, new_iops=4000, new_throughput=300)
    assert director.attach_volume(volume.id, instance_id)
    assert director.modify_volume(volume.id, new_size_gb=500)
    assert (volume.size_gb, volume.iops, volume.throughput) == (500, 4000, 300)


@pytest.mark.parametrize(("instances", "attached"), [(0, 0), (2, 3)])
def test_scripted_attach_spreads_volumes_over_running_instances(
    instances: int, attached: int, tmp_path: Path
) -> None:
    """Three volumes go round-robin; with no instance running each one is refused."""
    events = [{"hour": 0, "action": "create_volumes", "count": 3, "volume_type": "gp3"}]
    if instances:
        events.append({"hour": 0, "action": "launch_instances", "count": instances})
    events.append(
        {"hour": 1, "action": "attach_volumes", "count": 3, "selector": "volume_type=gp3"}
    )
    director = make_director(tmp_path, events, hours=2)
    director.run()

    volumes = [r for r in director.world.resources.values() if isinstance(r, EBSResource)]
    hosts = [v.attached_instance_id for v in volumes if v.attached_instance_id]
    assert len(hosts) == attached
    assert len(set(hosts)) == instances
    assert len(director.refused_actions) == 3 - attached
