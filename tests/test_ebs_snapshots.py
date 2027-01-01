"""EBS snapshots: what they store, what each tier bills, and what outlives a volume.

Costs are worked by hand from ``MADE_UP_RATES``, which are not AWS's prices. The
bundled snapshot is used only where a test says so.
"""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from curgen.billing_interval import extract_billing_key, is_billable
from curgen.director import FluxDirector
from curgen.focus_files import read_focus_table
from curgen.models import EBSSnapshotResource, EBSSnapshotTier, ResourceState
from curgen.pricing import PricingLoader
from curgen.scenario import ScenarioConfig, load_scenario
from tests.bill_run_helpers import (
    TEACHING,
    BillRun,
    assert_deltas_add_up,
    assert_outputs_agree,
    run_bill,
)
from tests.priced_run_helpers import billed, monthly, synthetic_pricing
from tests.service_helpers import ACCOUNT, REGION, SECONDS_PER_HOUR, make_director

#: Invented, far from AWS's prices so nobody reads them as real.
MADE_UP_RATES: dict[str, Any] = {
    "gp3": {
        "gb_month_price": 1.0,
        "baseline_iops": 3000,
        "iops_price_per_month": 0.0,
        "baseline_throughput_mbps": 125,
        "throughput_price_per_mbps_month": 0.0,
    },
    "snapshot": {
        "standard": {"gb_month_price": 7.3},
        "archive": {
            "gb_month_price": 0.73,
            "retrieval_price_per_gb": 2.0,
            "early_delete_gb_month_price": 0.72,
        },
    },
}
#: The same rates for one GB and one hour: 7.3 / 730 and 0.73 / 730.
STANDARD = 0.01
ARCHIVE = 0.001
RETRIEVAL = 2.0
#: 0.72 / 720, the price of one unserved GB-hour.
EARLY_DELETE = 0.001


@pytest.fixture
def made_up_prices(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> PricingLoader:
    """Price every director built in the test with ``MADE_UP_RATES``."""
    directory = tmp_path / "prices"
    directory.mkdir()
    loader = synthetic_pricing(directory, "ebs", MADE_UP_RATES)
    monkeypatch.setattr("curgen.director.core.PricingLoader", lambda *_a, **_k: loader)
    return loader


def volume(name: str = "db", size_gb: int = 100, **fields: Any) -> dict[str, Any]:
    return {
        "service": "ebs",
        "volume_type": "gp3",
        "size_gb": size_gb,
        "tags": {"Name": name},
        **fields,
    }


def event(hour: int, action: str, **fields: Any) -> dict[str, Any]:
    return {"hour": hour, "action": action, **fields}


def snap(hour: int, **fields: Any) -> dict[str, Any]:
    return event(hour, "create_snapshots", tags={"kind": "snap"}, **fields)


def scenario(
    events: list[dict[str, Any]],
    hours: int = 8,
    baseline: list[dict[str, Any]] | None = None,
    waste: list[dict[str, Any]] | None = None,
    **sections: Any,
) -> dict[str, Any]:
    return {
        "scenario_name": "snapshots",
        "seed": 42,
        "company": "Test Corp",
        "simulation": {
            "start_date": "2024-01-15T00:00:00",
            "duration_hours": hours,
            "accounts": [{"id": ACCOUNT, "name": "a", "regions": [REGION]}],
        },
        "demand": {"enabled": False},
        "baseline": {
            "resources": [volume()] if baseline is None else baseline,
            "waste": waste or [],
        },
        "scripted_events": events,
        **sections,
    }


def snapshots(run: BillRun | FluxDirector) -> list[EBSSnapshotResource]:
    """Every snapshot of a run, in creation order."""
    director = run.director if isinstance(run, BillRun) else run
    return [r for r in director.world.resources.values() if isinstance(r, EBSSnapshotResource)]


def charges(run: BillRun) -> dict[str, dict[int, float]]:
    """Unblended snapshot cost by usage type and simulation hour."""
    totals: dict[str, dict[int, float]] = defaultdict(dict)
    for row in run.cur:
        usage_type = row["line_item_usage_type"]
        if "Snapshot" in usage_type:
            hour = run.hour(row["line_item_usage_start_date"])
            by_hour = totals[usage_type.removeprefix("EBS:Snapshot")]
            by_hour[hour] = by_hour.get(hour, 0.0) + row["line_item_unblended_cost"]
    return dict(totals)


def steady(cost: float, first: int, end: int) -> dict[int, Any]:
    return {hour: pytest.approx(cost) for hour in range(first, end)}


# --- Price assembly ---


def test_each_charge_has_its_own_line_item(tmp_path: Path) -> None:
    prices = synthetic_pricing(tmp_path, "ebs", MADE_UP_RATES)
    assert billed(prices.price_ebs_snapshot(40, 100, 100, 7200)) == [
        ("EBS:SnapshotUsage", "GB-Mo", monthly(40), Decimal("7.3")),
        ("EBS:SnapshotArchiveStorage", "GB-Mo", monthly(100), Decimal("0.73")),
        ("EBS:SnapshotArchiveRetrieval", "GB", Decimal(100), Decimal("2.0")),
        ("EBS:SnapshotArchiveEarlyDelete", "GB-Mo", Decimal(10), Decimal("0.72")),
    ]
    assert prices.price_ebs_snapshot(0) == []


def test_usage_types_carry_the_region_prefix(tmp_path: Path) -> None:
    prices = synthetic_pricing(tmp_path, "ebs", MADE_UP_RATES)
    (item,) = prices.price_ebs_snapshot(1, region="us-west-2")
    assert item.usage_type == "USW2-EBS:SnapshotUsage"


def test_a_missing_price_is_zero_and_reported(tmp_path: Path) -> None:
    """A gap in the pricing data must show, not be covered by a built-in rate."""
    prices = synthetic_pricing(tmp_path, "ebs", {"gp3": MADE_UP_RATES["gp3"]})
    assert [item.rate for item in prices.price_ebs_snapshot(1, 1, 1, 1)] == [0, 0, 0, 0]
    assert {path for _, _, path in prices.fallbacks} == {
        "snapshot.standard.gb_month_price",
        "snapshot.archive.gb_month_price",
        "snapshot.archive.retrieval_price_per_gb",
        "snapshot.archive.early_delete_gb_month_price",
    }


# --- What a snapshot stores ---


@pytest.mark.usefixtures("made_up_prices")
def test_the_first_snapshot_is_full_and_later_ones_store_changes(tmp_path: Path) -> None:
    run = run_bill(
        scenario(
            [snap(1, changed_percent=5), snap(2, changed_percent=5), snap(3, stored_size_gb=8)]
        ),
        tmp_path,
    )
    assert [(s.stored_size_gb, s.full_size_gb) for s in snapshots(run)] == [
        (100, 100),
        (5, 100),
        (8, 100),
    ]
    assert charges(run) == {
        "Usage": {
            1: pytest.approx(100 * STANDARD),
            2: pytest.approx(105 * STANDARD),
            **steady(113 * STANDARD, 3, 8),
        }
    }
    assert_outputs_agree(run)
    assert_deltas_add_up(run)


@pytest.mark.parametrize(
    ("first", "second", "expected"),
    [
        ({"stored_size_gb": 40}, {"changed_percent": 5}, [(40, 40), (5, 40)]),
        ({"full_size_gb": 40}, {"stored_size_gb": 60}, [(40, 40), (60, 60)]),
        ({"full_size_gb": 40}, {"stored_size_gb": 6, "full_size_gb": 46}, [(40, 40), (6, 46)]),
    ],
)
def test_full_size_follows_what_was_written(
    first: dict[str, Any], second: dict[str, Any], expected: list[tuple[int, int]], tmp_path: Path
) -> None:
    director = make_director(tmp_path)
    volume_id = _ready_volume(director)
    director.create_snapshot(volume_id, **first)
    director.create_snapshot(volume_id, **second)
    assert [(s.stored_size_gb, s.full_size_gb) for s in snapshots(director)] == expected


def _ready_volume(director: FluxDirector, size_gb: int = 100) -> str:
    volume_id = director.create_volume("gp3", size_gb, ACCOUNT, REGION, tags={"Name": "db"})
    director.env.run(until=director.env.now + SECONDS_PER_HOUR)
    return volume_id


def test_a_snapshot_after_every_earlier_one_is_gone_is_full_again(tmp_path: Path) -> None:
    director = make_director(tmp_path)
    volume_id = _ready_volume(director)
    first = director.create_snapshot(volume_id)
    assert first is not None
    assert director.archive_snapshot(first)
    director.create_snapshot(volume_id, changed_percent=5)
    assert [s.stored_size_gb for s in snapshots(director)] == [100, 100]


def test_snapshots_that_cannot_be_taken_are_refused(tmp_path: Path) -> None:
    director = make_director(tmp_path)
    creating = director.create_volume("gp3", 100, ACCOUNT, REGION)
    assert director.create_snapshot(creating) is None
    director.env.run(until=SECONDS_PER_HOUR)
    assert director.create_snapshot("vol-missing") is None
    assert director.create_snapshot(creating, stored_size_gb=101) is None
    assert director.create_snapshot(creating) is not None
    assert director.create_snapshot(creating) is None, "a later snapshot needs a size"
    assert len(snapshots(director)) == 1


def test_an_event_without_a_size_is_reported(tmp_path: Path) -> None:
    run = run_bill(scenario([snap(1), snap(2)]), tmp_path)
    assert [(r["hour"], r["action"]) for r in run.director.refused_actions] == [
        (2, "create_snapshots")
    ]


# --- The archive tier ---


@pytest.mark.usefixtures("made_up_prices")
def test_archiving_an_incremental_snapshot_stores_a_full_copy(tmp_path: Path) -> None:
    run = run_bill(
        scenario(
            [
                snap(0),
                snap(1, changed_percent=10),
                event(3, "archive_snapshots", selector="tag:kind=snap", min_age_days=0, count=2),
            ]
        ),
        tmp_path,
    )
    assert charges(run) == {
        "Usage": {
            0: pytest.approx(100 * STANDARD),
            1: pytest.approx(110 * STANDARD),
            2: pytest.approx(110 * STANDARD),
        },
        "ArchiveStorage": steady(200 * ARCHIVE, 3, 8),
    }
    assert_outputs_agree(run)
    assert_deltas_add_up(run)


@pytest.mark.usefixtures("made_up_prices")
def test_a_permanent_restore_bills_retrieval_and_the_unserved_minimum_once(tmp_path: Path) -> None:
    run = run_bill(
        scenario(
            [
                snap(0),
                event(1, "archive_snapshots", selector="tag:kind=snap"),
                event(4, "restore_snapshots", selector="tag:kind=snap"),
            ]
        ),
        tmp_path,
    )
    assert charges(run) == {
        "Usage": {0: pytest.approx(100 * STANDARD), **steady(100 * STANDARD, 4, 8)},
        "ArchiveStorage": steady(100 * ARCHIVE, 1, 4),
        "ArchiveRetrieval": {4: pytest.approx(100 * RETRIEVAL)},
        "ArchiveEarlyDelete": {4: pytest.approx(100 * (90 * 24 - 3) * EARLY_DELETE)},
    }
    assert_outputs_agree(run)
    assert_deltas_add_up(run)


@pytest.mark.usefixtures("made_up_prices")
def test_a_temporary_restore_bills_both_tiers_until_it_ends(tmp_path: Path) -> None:
    run = run_bill(
        scenario(
            [
                snap(0),
                event(1, "archive_snapshots", selector="tag:kind=snap"),
                event(2, "restore_snapshots", selector="tag:kind=snap", restore_days=1),
                event(3, "restore_snapshots", selector="tag:kind=snap"),
            ],
            hours=30,
        ),
        tmp_path,
    )
    assert charges(run) == {
        "Usage": {0: pytest.approx(100 * STANDARD), **steady(100 * STANDARD, 2, 26)},
        "ArchiveStorage": steady(100 * ARCHIVE, 1, 30),
        "ArchiveRetrieval": {2: pytest.approx(100 * RETRIEVAL)},
    }
    assert [r["hour"] for r in run.director.refused_actions] == [3]
    assert_outputs_agree(run)
    assert_deltas_add_up(run)


@pytest.mark.usefixtures("made_up_prices")
@pytest.mark.parametrize(("age_days", "unserved_days"), [(0, 90), (60, 30), (90, 0), (200, 0)])
def test_deleting_an_archived_snapshot_bills_the_days_left(
    age_days: int, unserved_days: int, tmp_path: Path
) -> None:
    """The charge lands in the hour of the deletion, when the snapshot stores nothing."""
    archived = {"service": "ebs_snapshot", "storage_tier": "archive", "age_days": age_days}
    run = run_bill(
        scenario([event(0, "delete_snapshots")], hours=3, baseline=[volume(), archived]), tmp_path
    )
    (snapshot,) = snapshots(run)
    assert snapshot.state is ResourceState.TERMINATED
    expected = {0: pytest.approx(100 * unserved_days * 24 * EARLY_DELETE)}
    assert charges(run) == ({"ArchiveEarlyDelete": expected} if unserved_days else {})
    assert_outputs_agree(run)
    assert_deltas_add_up(run)


@pytest.mark.usefixtures("made_up_prices")
def test_charges_of_one_hour_add_up(tmp_path: Path) -> None:
    """Restored, archived again and deleted within one hour: every charge still bills once."""
    chosen = "tag:kind=snap"
    run = run_bill(
        scenario(
            [
                snap(0),
                event(1, "archive_snapshots", selector=chosen),
                event(2, "restore_snapshots", selector=chosen),
                event(2, "archive_snapshots", selector=chosen),
                event(2, "delete_snapshots", selector=chosen),
            ]
        ),
        tmp_path,
    )
    assert charges(run) == {
        "Usage": {0: pytest.approx(100 * STANDARD)},
        "ArchiveStorage": {1: pytest.approx(100 * ARCHIVE)},
        "ArchiveRetrieval": {2: pytest.approx(100 * RETRIEVAL)},
        "ArchiveEarlyDelete": {2: pytest.approx(100 * (2159 + 2160) * EARLY_DELETE)},
    }
    assert_outputs_agree(run)
    assert_deltas_add_up(run)


def test_a_charge_between_hours_waits_for_the_next_full_hour(tmp_path: Path) -> None:
    """A direct call at 01:30 first bills at 02:00, so it is cleared at 03:00, not 02:00."""
    director = make_director(tmp_path)
    snapshot_id = director.create_snapshot(_ready_volume(director))
    assert snapshot_id is not None
    director.env.run(until=1.5 * SECONDS_PER_HOUR)
    assert director.archive_snapshot(snapshot_id)
    assert director.restore_snapshot(snapshot_id)
    (snapshot,) = snapshots(director)
    pending = []
    for hour in (2, 3):
        director.env.run(until=hour * SECONDS_PER_HOUR)
        director.settle_snapshots(director._get_simulation_time())
        pending.append(snapshot.pending_retrieval_gb)
    assert pending == [100, 0]


def test_wrong_tier_and_deleted_snapshots_are_refused(tmp_path: Path) -> None:
    director = make_director(tmp_path)
    volume_id = _ready_volume(director)
    snapshot_id = director.create_snapshot(volume_id)
    assert snapshot_id is not None
    assert not director.restore_snapshot(snapshot_id)
    assert director.archive_snapshot(snapshot_id)
    assert not director.archive_snapshot(snapshot_id)
    assert director.delete_snapshot(snapshot_id)
    for action in (director.archive_snapshot, director.restore_snapshot, director.delete_snapshot):
        assert not action(snapshot_id)
        assert not action(volume_id)
        assert not action("missing")


def test_a_billing_key_answers_like_its_snapshot() -> None:
    """A deleted snapshot bills only while a one-time charge is pending."""
    fields: dict[str, Any] = {
        "id": "s",
        "account_id": ACCOUNT,
        "region": REGION,
        "created_at": "2024-01-15T00:00:00",
        "snapshot_id": "snap-1",
        "source_volume_id": "vol-1",
        "stored_size_gb": 1,
        "full_size_gb": 1,
    }
    for state, pending, expected in (
        (ResourceState.ACTIVE, 0, True),
        (ResourceState.TERMINATED, 0, False),
        (ResourceState.TERMINATED, 5, True),
    ):
        snapshot = EBSSnapshotResource(
            **fields,
            state=state,
            storage_tier=EBSSnapshotTier.ARCHIVE,
            pending_early_delete_gb_hours=pending,
        )
        assert is_billable(resource=snapshot) is expected
        assert is_billable(key=extract_billing_key(snapshot)) is expected


# --- Source volumes, selection and labels ---


@pytest.mark.usefixtures("made_up_prices")
def test_a_snapshot_outlives_its_volume(tmp_path: Path) -> None:
    run = run_bill(
        scenario(
            [
                snap(1),
                event(2, "delete_volumes", selector="tag:Name=db"),
                event(5, "delete_snapshots", selector="source_volume_deleted=true"),
            ]
        ),
        tmp_path,
    )
    (snapshot,) = snapshots(run)
    source = run.director.world.get_resource(snapshot.source_volume_id)
    assert source is not None and source.state is ResourceState.TERMINATED
    assert charges(run) == {"Usage": steady(100 * STANDARD, 1, 5)}
    deleted = [c for c in run.changes() if c["new_state"] == "terminated"][-1]
    assert deleted["resource_type"] == "ebs_snapshot"
    assert deleted["source_volume_id"] == source.id
    assert deleted["source_volume_deleted"] is True


def test_selectors_pick_snapshots_by_source_and_age(tmp_path: Path) -> None:
    old = {"service": "ebs_snapshot", "source_volume_name": "a", "age_days": 40}
    new = {"service": "ebs_snapshot", "source_volume_name": "a", "changed_percent": 1}
    other = {"service": "ebs_snapshot", "source_volume_name": "b", "age_days": 40}
    run = run_bill(
        scenario(
            [event(1, "delete_snapshots", selector="source_volume_name=a", min_age_days=30)],
            baseline=[volume("a"), volume("b"), old, {**new, "age_days": 2}, other],
        ),
        tmp_path,
    )
    assert [s.state is ResourceState.TERMINATED for s in snapshots(run)] == [True, False, False]


def test_age_narrows_the_candidates_before_count(tmp_path: Path) -> None:
    """``count: 1`` must find the one old snapshot, whichever ID sorts first."""
    aged = [
        {"service": "ebs_snapshot", "changed_percent": 1, "age_days": days} for days in (2, 2, 40)
    ]
    run = run_bill(
        scenario(
            [event(1, "archive_snapshots", count=1, min_age_days=30)], baseline=[volume(), *aged]
        ),
        tmp_path,
    )
    assert [s.storage_tier.value for s in snapshots(run)] == ["standard", "standard", "archive"]


def test_baseline_snapshots_spread_over_the_volumes(tmp_path: Path) -> None:
    run = run_bill(
        scenario([], baseline=[volume("a"), volume("b"), {"service": "ebs_snapshot", "count": 2}]),
        tmp_path,
    )
    assert [s.source_volume_name for s in snapshots(run)] == ["a", "b"]


@pytest.mark.parametrize(
    ("baseline", "message"),
    [
        ([{"service": "ebs_snapshot"}], "no baseline EBS volume in us-east-1"),
        ([{"service": "ebs_snapshot"}, volume()], "no baseline EBS volume"),
        (
            [volume(), {"service": "ebs_snapshot", "source_volume_name": "x"}],
            "no baseline EBS volume named 'x'",
        ),
        ([volume(), {"service": "ebs_snapshot", "count": 2}], "each later one needs"),
        ([volume(), {"service": "ebs_snapshot", "stored_size_gb": 101}], "more than the volume"),
    ],
)
def test_impossible_baseline_snapshots_stop_the_run(
    baseline: list[dict[str, Any]], message: str, tmp_path: Path
) -> None:
    with pytest.raises(ValueError, match=message):
        run_bill(scenario([], baseline=baseline), tmp_path)


@pytest.mark.parametrize(
    "sizes",
    [{"stored_size_gb": 1, "changed_percent": 1}, {"stored_size_gb": 2, "full_size_gb": 1}],
)
def test_contradicting_sizes_are_rejected_at_load(sizes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError, match="stored_size_gb"):
        ScenarioConfig.model_validate(scenario([snap(1, **sizes)]))
    with pytest.raises(ValidationError, match="stored_size_gb"):
        ScenarioConfig.model_validate(
            scenario([], baseline=[volume(), {"service": "ebs_snapshot", **sizes}])
        )


@pytest.mark.usefixtures("made_up_prices")
def test_orphaned_snapshots_are_waste_without_a_volume(tmp_path: Path) -> None:
    waste = [{"type": "orphaned_snapshots", "count": 2, "size_gb": 50, "age_days": 400}]
    run = run_bill(scenario([], baseline=[], waste=waste), tmp_path)
    assert all(s.source_volume_deleted for s in snapshots(run))
    assert charges(run) == {"Usage": steady(100 * STANDARD, 0, 8)}


# --- Rows ---


@pytest.mark.usefixtures("made_up_prices")
def test_rows_name_the_snapshot_and_no_zone(tmp_path: Path) -> None:
    """A zone named by the event places other resources; a snapshot is regional."""
    run = run_bill(
        scenario(
            [
                snap(1, availability_zone="us-east-1b"),
                event(2, "archive_snapshots", selector="tag:kind=snap"),
                event(3, "restore_snapshots", selector="tag:kind=snap"),
            ]
        ),
        tmp_path,
    )
    (snapshot,) = snapshots(run)
    assert snapshot.id == f"arn:aws:ec2:{REGION}::snapshot/{snapshot.snapshot_id}"
    rows = [r for r in run.cur if r["line_item_resource_id"] == snapshot.id]
    assert {r["line_item_usage_type"] for r in rows} == {
        "EBS:SnapshotUsage",
        "EBS:SnapshotArchiveStorage",
        "EBS:SnapshotArchiveRetrieval",
        "EBS:SnapshotArchiveEarlyDelete",
    }
    assert {r["line_item_product_code"] for r in rows} == {"AmazonEC2"}
    assert {r["line_item_availability_zone"] for r in rows} == {None}
    assert {r["product_product_family"] for r in rows} == {"Storage Snapshot"}
    assert {r["line_item_usage_type"]: r["line_item_line_item_description"] for r in rows} == {
        "EBS:SnapshotUsage": "$7.30 per GB-Month of snapshot data stored",
        "EBS:SnapshotArchiveStorage": "$0.73 per GB-Month of snapshot archive data stored",
        "EBS:SnapshotArchiveRetrieval": "$2.00 per GB of snapshot archive data retrieved",
        "EBS:SnapshotArchiveEarlyDelete": (
            "$0.72 per GB-Month of snapshot archive data deleted earlier than 90 days"
        ),
    }
    focus = [r for r in run.focus if r["ResourceId"] == snapshot.id]
    assert {r["AvailabilityZone"] for r in focus} == {None}
    assert {r["ServiceCategory"] for r in focus} == {
        r["ServiceCategory"] for r in run.focus if r["ResourceId"].startswith("vol-")
    }
    assert len({r["SkuMeter"] for r in focus}) == 4


@pytest.mark.usefixtures("made_up_prices")
def test_a_blank_operation_keeps_every_identifier(tmp_path: Path) -> None:
    """The archive charges have no operation, but still need their own SKU and rate code."""
    config = scenario(
        [
            snap(1),
            event(2, "archive_snapshots", selector="tag:kind=snap"),
            event(3, "restore_snapshots", selector="tag:kind=snap"),
        ],
        output={"focus_versions": ["1.2", "1.4", "1.5"]},
    )
    run = run_bill(config, tmp_path)
    (snapshot,) = snapshots(run)
    rows = [r for r in run.cur if r["line_item_resource_id"] == snapshot.id]
    assert {r["line_item_usage_type"]: r["line_item_operation"] or "" for r in rows} == {
        "EBS:SnapshotUsage": "CreateSnapshot",
        "EBS:SnapshotArchiveStorage": "",
        "EBS:SnapshotArchiveRetrieval": "",
        "EBS:SnapshotArchiveEarlyDelete": "",
    }
    for column in ("product_sku", "pricing_rate_code", "pricing_rate_id"):
        assert len({r[column] for r in rows}) == 4
        assert all(r[column] for r in rows)
    for version in ("1.2", "1.4", "1.5"):
        focus = [
            r
            for r in read_focus_table(tmp_path, version=version).to_pylist()
            if r["ResourceId"] == snapshot.id
        ]
        assert all(r["SkuId"] for r in focus)
        assert len({r["SkuPriceId"] for r in focus} - {None}) == 4
        if version == "1.2":
            assert {r["x_Operation"] for r in focus} == {"CreateSnapshot", None}


@pytest.mark.usefixtures("made_up_prices")
def test_an_ebs_discount_applies_to_snapshots(tmp_path: Path) -> None:
    config = scenario([snap(0)], discount={"percent": 0, "services": {"ebs": 50}})
    run = run_bill(config, tmp_path)
    (snapshot,) = snapshots(run)
    rows = [r for r in run.cur if r["line_item_resource_id"] == snapshot.id]
    net = sum(r["line_item_net_unblended_cost"] or 0 for r in rows if r["line_item_usage_type"])
    gross = sum(
        r["line_item_unblended_cost"] for r in rows if r["line_item_line_item_type"] == "Usage"
    )
    assert gross == pytest.approx(8 * 100 * STANDARD)
    assert net == pytest.approx(gross / 2)


@pytest.mark.usefixtures("made_up_prices")
def test_daily_rows_sum_the_hourly_ones(tmp_path: Path) -> None:
    config = scenario([snap(1), event(2, "archive_snapshots", selector="tag:kind=snap")])
    hourly = run_bill(config, tmp_path / "hourly")
    daily = run_bill({**config, "output": {"cur": {"granularity": "daily"}}}, tmp_path / "daily")
    assert {k: sum(v.values()) for k, v in charges(daily).items()} == pytest.approx(
        {k: sum(v.values()) for k, v in charges(hourly).items()}
    )


# --- The teaching scenario ---


@pytest.mark.usefixtures("made_up_prices")
def test_teaching_scenario_follows_its_story(tmp_path: Path) -> None:
    """The quantities and hours the scenario's header describes, at made-up prices."""
    config = load_scenario(str(TEACHING / "ebs_snapshots.yaml"))
    run = run_bill(config, tmp_path)
    bills = charges(run)
    assert bills["Usage"] == {
        **steady(720 * STANDARD, 0, 24),
        **steady(745 * STANDARD, 24, 30),
        **steady(945 * STANDARD, 30, 48),
        **steady(545 * STANDARD, 48, 60),
        **steady(945 * STANDARD, 60, 84),
        **steady(545 * STANDARD, 84, 120),
    }
    assert bills["ArchiveStorage"] == steady(400 * ARCHIVE, 48, 96)
    assert bills["ArchiveRetrieval"] == {60: pytest.approx(400 * RETRIEVAL)}
    assert bills["ArchiveEarlyDelete"] == {96: pytest.approx(400 * 88 * 24 * EARLY_DELETE)}
    assert run.director.refused_actions == []
    assert run.director.zero_match_events == []
    assert_outputs_agree(run)
    assert_deltas_add_up(run)


def test_teaching_scenario_annotates_the_real_cost(tmp_path: Path) -> None:
    """At the bundled AWS prices the anomaly moves what its annotation says."""
    config = load_scenario(str(TEACHING / "ebs_snapshots.yaml"))
    run = run_bill(config, tmp_path)
    (final,) = [s for s in snapshots(run) if s.tags.get("Name") == "old-reports-final"]
    (created,) = [c for c in run.changes() if c["resource_id"] == final.id]
    (anomaly,) = config.anomalies
    assert anomaly.expected_detection is not None
    annotated = anomaly.expected_detection.cost_delta_per_hour
    assert created["cost_delta"] == pytest.approx(annotated, abs=5e-5)
