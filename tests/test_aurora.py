"""Aurora clusters: what the cluster bills, what its instances bill, and what changes both.

Every price here is made up. ``MADE_UP_AURORA_PRICES`` holds round numbers chosen so that
an hourly cost can be worked out by hand, not AWS rates, and the tests keep using it
whatever the bundled snapshot contains.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from curgen.director import FluxDirector
from curgen.models import AuroraClusterResource, AuroraInstanceResource, ResourceState
from curgen.pricing import PricingLoader
from curgen.product_attributes import product_attributes
from curgen.scenario import (
    BaselineResource,
    ReservedInstanceConfig,
    ScenarioConfig,
    ScriptedEvent,
    StochasticRDSCreateConfig,
    WastePattern,
)
from tests.priced_run_helpers import billed, monthly, resource_cost_by_hour
from tests.service_helpers import ACCOUNT, REGION, ServiceRun, make_director, run_events
from tests.test_ground_truth_reconciliation import _reconciliation_errors

MADE_UP_AURORA_PRICES: dict[str, Any] = {
    "instances": {
        "db.r6g.large": {
            "hourly_price": 1.0,
            "io_optimized_hourly_price": 1.5,
            "mysql_hourly_price": 0.9,
        },
        "db.r4.large": {"hourly_price": 2.0},
        "db.r8gd.large": {"io_optimized_hourly_price": 3.0},
    },
    "serverless_v2_per_acu_hour": 0.1,
    "serverless_v2_io_optimized_per_acu_hour": 0.2,
    "storage_per_gb_month": 0.73,
    "io_optimized_storage_per_gb_month": 1.46,
    "io_requests_per_million": 7.3,
    "backup_per_gb_month": 0.365,
}

CLUSTER = f"arn:aws:rds:{REGION}:{ACCOUNT}:cluster:orders"
WRITER = f"arn:aws:rds:{REGION}:{ACCOUNT}:db:orders-instance-1"
READER = f"arn:aws:rds:{REGION}:{ACCOUNT}:db:orders-instance-2"

#: 100 GB of storage, 100 million I/O requests and 20 GB of backup, at the made-up prices.
STORAGE, IO, BACKUP = 0.1, 1.0, 0.01
STORAGE_IO_OPTIMIZED = 0.2


@pytest.fixture(scope="module")
def made_up_prices(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A price file with the bundled RDS rates and the made-up Aurora ones."""
    bundled = PricingLoader().pricing_data["services"]["rds"]
    rds = {
        region: {**bundled[region], "aurora": MADE_UP_AURORA_PRICES}
        for region in (REGION, "us-west-2")
    }
    path = tmp_path_factory.mktemp("prices") / "made_up_aurora_prices.json"
    path.write_text(json.dumps({"version": "made-up", "services": {"rds": rds}}))
    return path


@pytest.fixture
def loader(made_up_prices: Path) -> PricingLoader:
    return PricingLoader(made_up_prices)


def create(**fields: Any) -> dict[str, Any]:
    """An event that creates the ``orders`` cluster at hour 0."""
    return {
        "hour": 0,
        "action": "create_aurora_clusters",
        "db_cluster_identifier": "orders",
        "storage_gb": 100,
        "monthly_io_requests": 100_000_000,
        "backup_storage_gb": 20,
        **fields,
    }


def step(hour: int, action: str, **fields: Any) -> dict[str, Any]:
    return {"hour": hour, "action": action, **fields}


def assert_views_agree(run: ServiceRun) -> None:
    """CUR 2.0, FOCUS and ground truth hold the same cost in every hour."""
    checkpoints = {hour: cost for hour, cost in run.checkpoints().items() if cost}
    assert run.cost_by_hour() == pytest.approx(checkpoints)
    assert run.focus_cost_by_hour() == pytest.approx(checkpoints)
    assert _reconciliation_errors(run.ground_truth) == []
    assert run.director.pricing_loader.fallbacks == []


def usage_types(run: ServiceRun, resource_id: str, hour: int) -> set[str]:
    return {
        row["line_item_usage_type"]
        for row in run.cur_rows
        if row["line_item_resource_id"] == resource_id
        and row["line_item_usage_start_date"].hour == hour
    }


def instances(director: FluxDirector) -> dict[str, AuroraInstanceResource]:
    return {
        r.db_instance_identifier: r
        for r in director.world.resources.values()
        if isinstance(r, AuroraInstanceResource)
    }


def cluster(director: FluxDirector) -> AuroraClusterResource:
    (found,) = (
        r for r in director.world.resources.values() if isinstance(r, AuroraClusterResource)
    )
    return found


# ------------------------------------------------------------------------------- prices


@pytest.mark.parametrize(
    ("io_optimized", "serving", "expected"),
    [
        (
            False,
            True,
            [
                ("Aurora:StorageUsage", "GB-Mo", monthly(100), Decimal("0.73")),
                ("Aurora:StorageIOUsage", "IOs", monthly(5_000_000), Decimal("0.0000073")),
                ("Aurora:BackupUsage", "GB-Mo", monthly(20), Decimal("0.365")),
            ],
        ),
        (
            True,
            True,
            [
                ("Aurora:IO-OptimizedStorageUsage", "GB-Mo", monthly(100), Decimal("1.46")),
                ("Aurora:BackupUsage", "GB-Mo", monthly(20), Decimal("0.365")),
            ],
        ),
        (
            False,
            False,
            [
                ("Aurora:StorageUsage", "GB-Mo", monthly(100), Decimal("0.73")),
                ("Aurora:BackupUsage", "GB-Mo", monthly(20), Decimal("0.365")),
            ],
        ),
    ],
    ids=["standard", "io-optimized", "standard-stopped"],
)
def test_cluster_line_items(
    loader: PricingLoader, io_optimized: bool, serving: bool, expected: list[Any]
) -> None:
    items = loader.price_aurora_cluster(
        "aurora-mysql", 100, 5_000_000, 20, io_optimized=io_optimized, serving=serving
    )
    assert billed(items) == expected
    assert loader.fallbacks == []


@pytest.mark.parametrize(
    ("engine", "db_class", "acu", "io_optimized", "expected"),
    [
        ("aurora-postgresql", "db.r6g.large", None, False, ("InstanceUsage:db.r6g.large", "1.0")),
        ("aurora-mysql", "db.r6g.large", None, False, ("InstanceUsage:db.r6g.large", "0.9")),
        # No separate Aurora MySQL rate: both engines cost the same.
        (
            "aurora-mysql",
            "db.r6g.large",
            None,
            True,
            ("InstanceUsageIOOptimized:db.r6g.large", "1.5"),
        ),
        ("aurora-mysql", "db.serverless", 2.5, False, ("Aurora:ServerlessV2Usage", "0.1")),
        (
            "aurora-postgresql",
            "db.serverless",
            2.5,
            True,
            ("Aurora:ServerlessV2IOOptimizedUsage", "0.2"),
        ),
    ],
)
def test_instance_line_item(
    loader: PricingLoader,
    engine: str,
    db_class: str,
    acu: float | None,
    io_optimized: bool,
    expected: tuple[str, str],
) -> None:
    (item,) = loader.price_aurora_instance(engine, db_class, acu, io_optimized)
    assert (item.usage_type, item.rate) == (expected[0], Decimal(expected[1]))
    assert (item.unit, item.quantity) == (
        ("Hrs", Decimal(1)) if acu is None else ("ACU-Hr", Decimal("2.5"))
    )
    code = {"aurora-mysql": "0016", "aurora-postgresql": "0021"}[engine]
    assert item.operation == f"CreateDBInstance:{code}"
    assert loader.fallbacks == []


def test_usage_types_carry_the_region_prefix(loader: PricingLoader) -> None:
    items = [
        *loader.price_aurora_cluster("aurora-mysql", 1, 1, 1, region="us-west-2"),
        *loader.price_aurora_instance("aurora-mysql", "db.r6g.large", region="us-west-2"),
        *loader.price_aurora_instance("aurora-mysql", "db.serverless", 1, region="us-west-2"),
    ]
    assert [item.usage_type for item in items] == [
        "USW2-Aurora:StorageUsage",
        "USW2-Aurora:StorageIOUsage",
        "USW2-Aurora:BackupUsage",
        "USW2-InstanceUsage:db.r6g.large",
        "USW2-Aurora:ServerlessV2Usage",
    ]


@pytest.mark.parametrize(
    ("db_class", "io_optimized", "missing"),
    [
        ("db.r4.large", True, "io_optimized_hourly_price"),
        ("db.r8gd.large", False, "hourly_price"),
        ("db.r99.large", False, "hourly_price"),
    ],
)
def test_a_configuration_without_a_price_is_reported_not_guessed(
    loader: PricingLoader, db_class: str, io_optimized: bool, missing: str
) -> None:
    """The other configuration has a rate in two of these cases, and it must not be used."""
    for engine in ("aurora-mysql", "aurora-postgresql"):
        (item,) = loader.price_aurora_instance(engine, db_class, io_optimized=io_optimized)
        assert item.rate == 0
    assert loader.fallbacks == [("rds", REGION, f"aurora.instances.{db_class}.{missing}")]


def test_a_region_without_aurora_prices_is_reported(tmp_path: Path) -> None:
    path = tmp_path / "prices.json"
    path.write_text(json.dumps({"version": "made-up", "services": {"rds": {REGION: {}}}}))
    loader = PricingLoader(path)
    loader.price_aurora_cluster("aurora-mysql", 1, 1, 1)
    loader.price_aurora_cluster("aurora-mysql", 1, 1, 1, io_optimized=True)
    loader.price_aurora_instance("aurora-mysql", "db.serverless", 1)
    loader.price_aurora_instance("aurora-mysql", "db.serverless", 1, io_optimized=True)
    assert {key for _, _, key in loader.fallbacks} == {
        f"aurora.{key}" for key in MADE_UP_AURORA_PRICES if key != "instances"
    }


# ------------------------------------------------------------------- the switch and readers


@pytest.fixture(scope="module")
def switch_run(tmp_path_factory: pytest.TempPathFactory, made_up_prices: Path) -> ServiceRun:
    """A reader added at 3 and removed at 6, and I/O-Optimized from hour 10 to 14."""
    return run_events(
        tmp_path_factory.mktemp("switch"),
        [
            create(db_instance_class="db.r6g.large"),
            step(3, "add_aurora_readers", tags={"Role": "reader"}),
            step(6, "remove_aurora_readers"),
            step(10, "update_aurora_clusters", storage_type="aurora-iopt1"),
            step(14, "update_aurora_clusters", storage_type="aurora"),
            step(18, "update_aurora_clusters", storage_type="aurora-iopt1"),
            step(20, "delete_aurora_clusters"),
        ],
        hours=24,
        pricing_file=made_up_prices,
    )


def test_cluster_charges_and_instance_charges_are_on_their_own_arns(
    switch_run: ServiceRun,
) -> None:
    standard = {"Aurora:StorageUsage", "Aurora:StorageIOUsage", "Aurora:BackupUsage"}
    assert usage_types(switch_run, CLUSTER, 5) == standard
    assert usage_types(switch_run, WRITER, 5) == {"InstanceUsage:db.r6g.large"}
    assert {row["line_item_product_code"] for row in switch_run.cur_rows} == {"AmazonRDS"}
    assert {row["line_item_resource_id"] for row in switch_run.cur_rows} == {
        CLUSTER,
        WRITER,
        READER,
    }


def test_switch_reprices_the_cluster_and_its_instances_at_the_same_hour(
    switch_run: ServiceRun,
) -> None:
    """The switch runs at the hour tick, and the hour it lands in bills the new rate."""
    optimized = {"Aurora:IO-OptimizedStorageUsage", "Aurora:BackupUsage"}
    assert usage_types(switch_run, CLUSTER, 9) != optimized
    assert usage_types(switch_run, CLUSTER, 11) == optimized
    assert usage_types(switch_run, WRITER, 11) == {"InstanceUsageIOOptimized:db.r6g.large"}
    cluster_cost = resource_cost_by_hour(switch_run, CLUSTER)
    writer_cost = resource_cost_by_hour(switch_run, WRITER)
    for hour in range(1, 20):
        io_optimized = 10 <= hour < 14
        assert writer_cost[hour] == pytest.approx(1.5 if io_optimized else 0.9)
        assert cluster_cost[hour] == pytest.approx(
            STORAGE_IO_OPTIMIZED + BACKUP if io_optimized else STORAGE + IO + BACKUP
        )


def test_ground_truth_records_the_switch_per_resource(switch_run: ServiceRun) -> None:
    records = [
        r
        for r in switch_run.ground_truth
        if r["event_type"] == "state_change" and r["timestamp"].startswith("2024-01-15T10:00")
    ]
    assert [(r["resource_id"], r["storage_type"]) for r in records] == [
        (CLUSTER, "aurora-iopt1"),
        (WRITER, "aurora-iopt1"),
    ]
    assert [r["cost_delta"] for r in records] == pytest.approx(
        [STORAGE_IO_OPTIMIZED - STORAGE - IO, 1.5 - 0.9]
    )


def test_a_second_switch_to_io_optimized_within_30_days_is_refused(switch_run: ServiceRun) -> None:
    """AWS allows one a month. Going back to Standard at hour 14 was fine."""
    (refusal,) = switch_run.director.refused_actions
    assert (refusal["hour"], refusal["action"]) == (18, "update_aurora_clusters")
    assert cluster(switch_run.director).storage_type == "aurora"


def test_a_switch_is_allowed_again_after_30_days(tmp_path: Path) -> None:
    director = make_director(tmp_path)
    cluster_id = director.create_aurora_cluster("orders", ACCOUNT, REGION)
    day = 24 * 3600
    director.env.run(until=day)
    assert director.update_aurora_cluster(cluster_id, storage_type="aurora-iopt1")
    assert director.update_aurora_cluster(cluster_id, storage_type="aurora")
    director.env.run(until=31 * day - 1)
    assert not director.update_aurora_cluster(cluster_id, storage_type="aurora-iopt1")
    director.env.run(until=31 * day)
    assert director.update_aurora_cluster(cluster_id, storage_type="aurora-iopt1")


def test_a_refused_switch_changes_nothing_else(tmp_path: Path) -> None:
    director = make_director(tmp_path)
    cluster_id = director.create_aurora_cluster("orders", ACCOUNT, REGION, storage_gb=50)
    director.env.run(until=3600)
    assert director.update_aurora_cluster(cluster_id, storage_type="aurora-iopt1")
    assert director.update_aurora_cluster(cluster_id, storage_type="aurora")
    assert not director.update_aurora_cluster(
        cluster_id, storage_type="aurora-iopt1", storage_gb=99
    )
    assert cluster(director).storage_gb == 50


def test_added_reader_bills_until_it_is_removed(switch_run: ServiceRun) -> None:
    reader_cost = resource_cost_by_hour(switch_run, READER)
    assert reader_cost == pytest.approx(dict.fromkeys((4, 5), 0.9))
    reader = instances(switch_run.director)["orders-instance-2"]
    assert reader.instance_role == "reader"
    assert reader.db_instance_class == "db.r6g.large"
    assert reader.tags == {"Role": "reader"}


def test_deleting_a_cluster_deletes_its_instances(switch_run: ServiceRun) -> None:
    assert {r.state for r in switch_run.director.world.resources.values()} == {
        ResourceState.TERMINATED
    }
    assert max(resource_cost_by_hour(switch_run, CLUSTER)) == 19


def test_switch_run_views_agree(switch_run: ServiceRun) -> None:
    assert_views_agree(switch_run)


# ------------------------------------------------------------- stop, start and Serverless v2


@pytest.fixture(scope="module")
def serverless_run(tmp_path_factory: pytest.TempPathFactory, made_up_prices: Path) -> ServiceRun:
    """A Serverless v2 cluster that scales at 4 and is stopped from 8 to 12."""
    return run_events(
        tmp_path_factory.mktemp("serverless"),
        [
            create(engine="aurora-postgresql", average_acu=2, extended_support=True),
            step(4, "update_aurora_instances", average_acu=6, selector="instance_role=writer"),
            step(8, "stop_aurora_clusters"),
            step(10, "update_aurora_clusters", storage_gb=500),
            step(10, "add_aurora_readers"),
            step(10, "delete_aurora_clusters"),
            step(12, "start_aurora_clusters"),
        ],
        hours=16,
        pricing_file=made_up_prices,
    )


def test_serverless_bills_average_capacity(serverless_run: ServiceRun) -> None:
    cost = resource_cost_by_hour(serverless_run, WRITER)
    assert cost[2] == pytest.approx(2 * 0.1)
    assert cost[5] == pytest.approx(6 * 0.1)
    row = next(r for r in serverless_run.cur_rows if "Serverless" in r["line_item_usage_type"])
    assert row["pricing_unit"] == "ACU-Hr"
    assert row["line_item_normalization_factor"] in (None, 0)


def test_a_stopped_cluster_bills_only_storage_and_backup(serverless_run: ServiceRun) -> None:
    assert usage_types(serverless_run, CLUSTER, 10) == {
        "Aurora:StorageUsage",
        "Aurora:BackupUsage",
    }
    assert usage_types(serverless_run, WRITER, 10) == set()
    assert resource_cost_by_hour(serverless_run, CLUSTER)[10] == pytest.approx(STORAGE + BACKUP)
    assert resource_cost_by_hour(serverless_run, CLUSTER)[14] == pytest.approx(
        STORAGE + IO + BACKUP
    )
    assert resource_cost_by_hour(serverless_run, WRITER)[14] == pytest.approx(0.6)


def test_a_stopped_cluster_refuses_changes(serverless_run: ServiceRun) -> None:
    """AWS: start the cluster before modifying it, changing its instances or deleting it."""
    assert [(r["hour"], r["action"]) for r in serverless_run.director.refused_actions] == [
        (10, "update_aurora_clusters"),
        (10, "add_aurora_readers"),
        (10, "delete_aurora_clusters"),
    ]


def test_extended_support_is_reported_as_ignored(serverless_run: ServiceRun) -> None:
    ignored = json.dumps(serverless_run.director.ignored_fields)
    assert "create_aurora_clusters" in ignored
    assert "extended_support" in ignored


def test_serverless_run_views_agree(serverless_run: ServiceRun) -> None:
    assert_views_agree(serverless_run)


def test_aws_restarts_a_cluster_after_seven_days(tmp_path: Path, made_up_prices: Path) -> None:
    week = 7 * 24
    run = run_events(
        tmp_path,
        [create(), step(2, "stop_aurora_clusters")],
        hours=week + 6,
        pricing_file=made_up_prices,
    )
    assert set(resource_cost_by_hour(run, WRITER)) == {1, *range(week + 3, week + 6)}
    restarts = [r for r in run.ground_truth if r.get("cause") == "automatic_restart"]
    assert {r["resource_id"] for r in restarts} == {CLUSTER, WRITER}
    assert _reconciliation_errors(run.ground_truth) == []


def test_a_manual_start_cancels_the_automatic_one(tmp_path: Path) -> None:
    """A later stop gets seven days of its own."""
    director = make_director(tmp_path)
    cluster_id = director.create_aurora_cluster("orders", ACCOUNT, REGION)
    day = 24 * 3600
    director.env.run(until=3600)
    assert director.stop_aurora_cluster(cluster_id)
    director.env.run(until=3 * day)
    assert director.start_aurora_cluster(cluster_id)
    director.env.run(until=4 * day)
    assert director.stop_aurora_cluster(cluster_id)
    director.env.run(until=10 * day)
    assert cluster(director).state is ResourceState.STOPPED
    director.env.run(until=12 * day)
    assert cluster(director).state is ResourceState.ACTIVE


# ---------------------------------------------------------------------------- instances


def _running_cluster(tmp_path: Path, **fields: Any) -> tuple[FluxDirector, str]:
    director = make_director(tmp_path)
    cluster_id = director.create_aurora_cluster("orders", ACCOUNT, REGION, **fields)
    director.env.run(until=3600)
    return director, cluster_id


def test_readers_are_limited_and_the_writer_stays(tmp_path: Path) -> None:
    director, cluster_id = _running_cluster(tmp_path, reader_count=14)
    assert not director.add_aurora_readers(cluster_id, reader_count=2)
    assert not director.add_aurora_readers(cluster_id, reader_count=0)
    assert director.add_aurora_readers(cluster_id)
    director.env.run(until=7200)
    assert not director.remove_aurora_readers(cluster_id, reader_count=16)
    assert director.remove_aurora_readers(cluster_id, reader_count=15)
    director.env.run(until=10800)
    live = [i for i in instances(director).values() if i.state is ResourceState.ACTIVE]
    assert [i.instance_role for i in live] == ["writer"]


def test_the_newest_reader_goes_first_and_names_are_not_reused(tmp_path: Path) -> None:
    director, cluster_id = _running_cluster(tmp_path, reader_count=2)
    assert director.remove_aurora_readers(cluster_id)
    director.env.run(until=7200)
    assert director.add_aurora_readers(cluster_id)
    states = {name: i.state for name, i in instances(director).items()}
    assert states == {
        "orders-instance-1": ResourceState.ACTIVE,
        "orders-instance-2": ResourceState.ACTIVE,
        "orders-instance-3": ResourceState.TERMINATED,
        "orders-instance-4": ResourceState.CREATING,
    }


def test_a_cluster_can_mix_provisioned_and_serverless(tmp_path: Path) -> None:
    director, cluster_id = _running_cluster(tmp_path, db_instance_class="db.r6g.large")
    assert director.add_aurora_readers(cluster_id, average_acu=1.5)
    assert director.add_aurora_readers(cluster_id, db_instance_class="db.r4.large")
    assert [(i.db_instance_class, i.average_acu) for i in instances(director).values()] == [
        ("db.r6g.large", None),
        ("db.serverless", 1.5),
        ("db.r4.large", None),
    ]


def test_a_reader_created_during_a_switch_bills_the_new_configuration(tmp_path: Path) -> None:
    director, cluster_id = _running_cluster(tmp_path)
    assert director.add_aurora_readers(cluster_id)
    assert director.update_aurora_cluster(cluster_id, storage_type="aurora-iopt1")
    director.env.run(until=7200)
    assert {i.storage_type for i in instances(director).values()} == {"aurora-iopt1"}


def test_a_cluster_with_a_reader_still_being_created_cannot_stop(tmp_path: Path) -> None:
    director, cluster_id = _running_cluster(tmp_path)
    assert director.add_aurora_readers(cluster_id)
    assert not director.stop_aurora_cluster(cluster_id)
    # Deleting it takes the half-created reader along.
    assert director.delete_aurora_cluster(cluster_id)
    director.env.run(until=7200)
    assert {r.state for r in director.world.resources.values()} == {ResourceState.TERMINATED}


def test_capacity_of_a_provisioned_instance_cannot_change(tmp_path: Path) -> None:
    director, _ = _running_cluster(tmp_path)
    (writer,) = instances(director).values()
    assert not director.update_aurora_instance(writer.id, average_acu=4)


def test_a_deleted_clusters_name_can_be_used_again(tmp_path: Path, made_up_prices: Path) -> None:
    run = run_events(
        tmp_path,
        [create(), step(4, "delete_aurora_clusters"), {**create(), "hour": 8}],
        hours=12,
        pricing_file=made_up_prices,
    )
    assert set(resource_cost_by_hour(run, WRITER)) == {1, 2, 3, 9, 10, 11}
    assert set(resource_cost_by_hour(run, CLUSTER)) == {1, 2, 3, 9, 10, 11}
    assert_views_agree(run)


def test_reusing_a_live_clusters_name_fails_at_load(tmp_path: Path) -> None:
    from curgen.name_collisions import find_create_name_collisions

    events = [create(), {**create(), "hour": 8}]
    (error,) = find_create_name_collisions(make_director(tmp_path, events).scenario)
    assert "db_cluster_identifier 'orders'" in error
    assert "delete_aurora_clusters" in error


# ------------------------------------------------------------------------ rendered columns


@pytest.fixture(scope="module")
def pinned_run(tmp_path_factory: pytest.TempPathFactory, made_up_prices: Path) -> ServiceRun:
    """One I/O-Optimized cluster whose event names an Availability Zone."""
    return run_events(
        tmp_path_factory.mktemp("pinned"),
        [
            create(
                db_instance_class="db.r6g.large",
                storage_type="aurora-iopt1",
                availability_zone="us-east-1c",
            )
        ],
        hours=3,
        pricing_file=made_up_prices,
        discount={"percent": 0, "services": {"rds": 50}},
    )


def test_only_instances_have_an_availability_zone(pinned_run: ServiceRun) -> None:
    """The cluster volume spans three zones."""
    zones = {
        (row["line_item_resource_id"], row["line_item_availability_zone"])
        for row in pinned_run.cur_rows
    }
    assert zones == {(CLUSTER, None), (WRITER, "us-east-1c")}
    focus = {(row["ResourceId"], row["AvailabilityZone"]) for row in pinned_run.focus_rows}
    assert focus == zones


def test_io_optimized_instances_use_30_percent_more_normalized_units(
    pinned_run: ServiceRun,
) -> None:
    row = next(r for r in pinned_run.cur_rows if r["line_item_resource_id"] == WRITER)
    assert row["line_item_normalization_factor"] == pytest.approx(5.2)


def test_rds_discount_applies_to_aurora(pinned_run: ServiceRun) -> None:
    """Both resource types are RDS usage to a service discount."""
    hour = [r for r in pinned_run.focus_rows if r["ChargePeriodStart"].hour == 1]
    assert float(sum(r["ListCost"] for r in hour)) == pytest.approx(
        2 * float(sum(r["EffectiveCost"] for r in hour))
    )


def test_focus_names_meters_and_units(switch_run: ServiceRun, serverless_run: ServiceRun) -> None:
    meters = {
        (row["ResourceName"], row["SkuMeter"], row["PricingUnit"])
        for row in [*switch_run.focus_rows, *serverless_run.focus_rows]
    }
    assert meters == {
        ("orders", "Storage", "GB-Months"),
        ("orders", "I/O Requests", "IOs"),
        ("orders", "Backup Storage", "GB-Months"),
        ("orders-instance-1", "Compute Usage", "Hours"),
        ("orders-instance-2", "Compute Usage", "Hours"),
        ("orders-instance-1", "Compute Usage", "ACU-Hours"),
    }


@pytest.mark.parametrize(
    ("usage_type", "operation", "family", "expected"),
    [
        (
            "Aurora:StorageUsage",
            "CreateDBInstance",
            "Database Storage",
            {"database_engine": "Any", "volume_type": "General Purpose-Aurora"},
        ),
        (
            "USW2-Aurora:IO-OptimizedStorageUsage",
            "CreateDBInstance:0016",
            "Database Storage",
            {"database_engine": "Aurora MySQL", "volume_type": "IO Optimized-Aurora"},
        ),
        (
            "Aurora:StorageIOUsage",
            "CreateDBInstance",
            "System Operation",
            {"group": "Aurora I/O Operation"},
        ),
        ("Aurora:BackupUsage", "CreateDBInstance:0021", "Storage Snapshot", {"engine_code": "21"}),
        ("Aurora:ServerlessV2Usage", "CreateDBInstance:0021", "ServerlessV2", {}),
        (
            "InstanceUsageIOOptimized:db.r6g.large",
            "CreateDBInstance:0016",
            "Database Instance",
            {"database_engine": "Aurora MySQL", "deployment_option": "Single-AZ", "vcpu": "2"},
        ),
    ],
)
def test_product_attributes(
    usage_type: str, operation: str, family: str, expected: dict[str, str]
) -> None:
    product = product_attributes(
        product_code="AmazonRDS", usage_type=usage_type, operation=operation, region=REGION
    )
    assert product.product_family == family
    assert expected.items() <= dict(product.attributes).items()


def test_every_row_has_a_description(switch_run: ServiceRun, serverless_run: ServiceRun) -> None:
    descriptions = {
        row["line_item_usage_type"]: row["line_item_line_item_description"]
        for row in [*switch_run.cur_rows, *serverless_run.cur_rows]
    }
    assert descriptions["Aurora:StorageIOUsage"] == "$7.30 per 1 million I/O requests (Aurora)"
    assert descriptions["Aurora:StorageUsage"] == "$0.73 per GB-month of consumed storage (Aurora)"
    # The generic fallback names the usage type; no Aurora row may reach it.
    assert not [text for usage, text in descriptions.items() if f"for {usage}" in text]


# ---------------------------------------------------------------------------- commitments


def _reservation(**fields: Any) -> dict[str, Any]:
    return {
        "type": "reserved_instance",
        "service": "rds",
        "region": REGION,
        "instance_type": "db.r6g.large",
        "deployment_option": "Single-AZ",
        "discount_rate": "0.4",
        **fields,
    }


@pytest.mark.parametrize("aurora", ["aurora-mysql", "aurora-postgresql"])
@pytest.mark.parametrize("storage_type", ["aurora", "aurora-iopt1"])
def test_no_commitment_covers_aurora(
    tmp_path: Path, made_up_prices: Path, aurora: str, storage_type: str
) -> None:
    """Neither another engine's reservation nor a Savings Plan may pay for Aurora usage."""
    run = run_events(
        tmp_path,
        [create(engine=aurora, db_instance_class="db.r6g.large", storage_type=storage_type)],
        hours=4,
        pricing_file=made_up_prices,
        commitments=[
            _reservation(engine="mysql"),
            _reservation(engine="postgres"),
            {
                "type": "savings_plan",
                "offering_type": "ComputeSavingsPlans",
                "hourly_commitment": "5",
                "discount_rate": "0.3",
            },
        ],
    )
    aurora_rows = [r for r in run.cur_rows if r["line_item_resource_id"] in (CLUSTER, WRITER)]
    assert aurora_rows
    assert {r["line_item_line_item_type"] for r in aurora_rows} == {"Usage"}


def test_aurora_reservations_are_rejected() -> None:
    with pytest.raises(ValidationError, match="not modelled"):
        ReservedInstanceConfig.model_validate(_reservation(engine="aurora-mysql"))
    with pytest.raises(ValidationError, match="not modelled"):
        ScriptedEvent(
            hour=0,
            action="purchase_reserved_instance",
            service="rds",
            instance_type="db.r6g.large",
            engine="Aurora-PostgreSQL",
        )


# ----------------------------------------------------------------------------- validation


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"engine": "mysql"}, "engine must be one of"),
        ({"storage_type": "gp3"}, "storage_type must be one of"),
        ({"db_instance_class": "db.serverless"}, "requires average_acu"),
        ({"db_instance_class": "db.r6g.large", "average_acu": 2}, "only valid for db.serverless"),
        ({"reader_count": 16}, "reader_count"),
        ({"average_acu": 257}, "average_acu"),
    ],
)
def test_invalid_cluster_settings_fail_at_load(fields: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        ScriptedEvent.model_validate(create(**fields))


def test_plain_rds_inputs_point_to_the_aurora_actions() -> None:
    attempts: Sequence[tuple[type[Any], dict[str, Any]]] = [
        (ScriptedEvent, {"hour": 0, "action": "create_rds_instances", "engine": "aurora-mysql"}),
        (BaselineResource, {"service": "rds", "engine": "aurora-postgresql"}),
        (WastePattern, {"type": "idle_rds", "engine": "aurora-mysql"}),
        (StochasticRDSCreateConfig, {"rate_per_day": (1, 1), "engines": ["mysql", "aurora-mysql"]}),
    ]
    for model, values in attempts:
        with pytest.raises(ValidationError, match="create_aurora_clusters"):
            model.model_validate(values)
    with pytest.raises(ValidationError, match="not yet supported as a baseline"):
        BaselineResource.model_validate({"service": "aurora"})


def test_an_unnamed_cluster_gets_a_generated_name(tmp_path: Path) -> None:
    def names(directory: Path) -> list[str]:
        director = make_director(
            directory, [{"hour": 0, "action": "create_aurora_clusters", "count": 2}], hours=2
        )
        director.run()
        return [
            r.db_cluster_identifier
            for r in director.world.resources.values()
            if isinstance(r, AuroraClusterResource)
        ]

    first = names(tmp_path / "a")
    assert len(set(first)) == 2
    assert first == names(tmp_path / "b")


def test_teaching_scenario_loads_and_every_event_applies(
    tmp_path: Path, made_up_prices: Path
) -> None:
    """The scenario's events all take effect, whatever the prices."""
    from curgen.scenario import load_scenario

    path = Path(__file__).parent.parent / "scenarios" / "teaching" / "aurora_clusters.yaml"
    scenario: ScenarioConfig = load_scenario(str(path))
    director = FluxDirector(scenario=scenario, output_dir=tmp_path, pricing_file=made_up_prices)
    director.run()
    assert director.refused_actions == []
    assert director.zero_match_events == []
    assert director.ignored_fields == []
    assert director.event_warnings == []
