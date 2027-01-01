"""What S3 bills beyond a flat price per stored GB.

Volume tiers on storage, retrieval, early deletion, Intelligent-Tiering and lifecycle
transitions. ``scenarios/teaching/s3_storage_classes.yaml`` uses all of them together.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from curgen.director import FluxDirector
from curgen.models import S3StorageClass
from curgen.observers.ground_truth import GroundTruthObserver
from curgen.pricing import PricingLoader
from curgen.s3_storage import (
    LIFECYCLE_TRANSITIONS,
    S3Charge,
    YoungData,
    access_tiers_error,
    can_transition,
)
from curgen.scenario import ScenarioConfig, load_scenario
from tests.bill_run_helpers import TEACHING, BillRun, assert_outputs_agree, run_bill
from tests.priced_run_helpers import billed, monthly, synthetic_pricing
from tests.service_helpers import ACCOUNT, REGION, make_director

GB = 1024**3
START = datetime(2024, 1, 15, tzinfo=UTC)
RATES: dict[str, Any] = {
    "storage": {
        "STANDARD": {"per_gb_month": 0.5, "per_gb_month_above": {"100": 0.4}},
        "INTELLIGENT_TIERING": {"per_gb_month": 0.6, "per_gb_month_above": {"200": 0.3}},
        "STANDARD_IA": {"per_gb_month": 0.2},
        "GLACIER": {"per_gb_month": 0.1},
    },
    "retrieval": {"STANDARD_IA": {"per_gb": 0.7}, "GLACIER": {"standard_per_gb": 0.8}},
    "early_delete": {"STANDARD_IA": 0.21, "GLACIER": 0.11},
    "intelligent_tiering": {
        "infrequent_access_per_gb_month": 0.05,
        "archive_instant_access_per_gb_month": 0.04,
        "archive_access_per_gb_month": 0.03,
        "deep_archive_access_per_gb_month": 0.02,
        "monitoring_per_1000_objects": 0.9,
    },
    "lifecycle_transition": {"GLACIER": 3.0, "DEEP_ARCHIVE": 5.0},
}


@pytest.fixture
def pricing(tmp_path: Path) -> PricingLoader:
    return synthetic_pricing(tmp_path, "s3", RATES)


def bucket(name: str = "b", **fields: Any) -> dict[str, Any]:
    return {"service": "s3", "bucket_name": name, "tags": {"Name": name}, **fields}


def run_buckets(
    output_dir: Path,
    *,
    baseline: list[dict[str, Any]] | None = None,
    events: list[dict[str, Any]] | None = None,
    hours: int = 24,
    **sections: Any,
) -> BillRun:
    """Run buckets in one account, and check that all three outputs report the same money."""
    config = {
        "company": "test-company",
        "seed": 42,
        "simulation": {
            "start_date": "2024-01-15T00:00:00Z",
            "duration_hours": hours,
            "accounts": [{"id": ACCOUNT, "name": "data", "regions": [REGION]}],
        },
        "demand": {"enabled": False},
        "baseline": {"resources": baseline or []},
        "scripted_events": events or [],
        **sections,
    }
    run = run_bill(config, output_dir)
    assert_outputs_agree(run)
    return run


def usage(run: BillRun, usage_type: str) -> dict[int, float]:
    """Billed quantity of one usage type, by simulation hour."""
    totals: dict[int, float] = {}
    for row in run.cur:
        if row["line_item_usage_type"] == usage_type:
            hour = run.hour(row["line_item_usage_start_date"])
            totals[hour] = totals.get(hour, 0.0) + row["line_item_usage_amount"]
    return totals


def one_time(run: BillRun) -> list[dict[str, Any]]:
    return [record for record in run.truth if record["event_type"] == "one_time_charge"]


class TestPrices:
    def test_intelligent_tiering_divides_storage_between_access_tiers(
        self, pricing: PricingLoader
    ) -> None:
        items = pricing.price_s3(
            "INTELLIGENT_TIERING",
            1000,
            access_tiers=(
                ("frequent", 0.4),
                ("infrequent", 0.3),
                ("archive_instant", 0.15),
                ("archive", 0.1),
                ("deep_archive", 0.05),
            ),
            monitored_objects=5000,
        )
        assert billed(items) == [
            ("TimedStorage-INT-FA-ByteHrs", "GB-Mo", monthly(400), Decimal("0.6")),
            ("TimedStorage-INT-IA-ByteHrs", "GB-Mo", monthly(300), Decimal("0.05")),
            ("TimedStorage-INT-AIA-ByteHrs", "GB-Mo", monthly(150), Decimal("0.04")),
            ("TimedStorage-INT-AA-ByteHrs", "GB-Mo", monthly(100), Decimal("0.03")),
            ("TimedStorage-INT-DAA-ByteHrs", "GB-Mo", monthly(50), Decimal("0.02")),
            ("Monitoring-Automation-INT", "Objects", monthly(5000), Decimal("0.0009")),
        ]
        assert [bool(item.tiers) for item in items] == [True, False, False, False, False, False]
        assert pricing.fallbacks == []

    def test_a_tier_with_no_data_has_no_line(self, pricing: PricingLoader) -> None:
        items = pricing.price_s3("INTELLIGENT_TIERING", 1000, access_tiers=(("infrequent", 1.0),))
        assert [item.usage_type for item in items] == ["TimedStorage-INT-IA-ByteHrs"]

    def test_undivided_bucket_is_all_frequent_access(self, pricing: PricingLoader) -> None:
        assert billed(pricing.price_s3("INTELLIGENT_TIERING", 1000)) == [
            ("TimedStorage-INT-FA-ByteHrs", "GB-Mo", monthly(1000), Decimal("0.6"))
        ]

    @pytest.mark.parametrize(
        ("storage_class", "speed", "expected"),
        [
            ("STANDARD_IA", "standard", ("Retrieval-SIA", "GB", monthly(73), Decimal("0.7"))),
            (
                "GLACIER",
                "standard",
                ("Standard-Retrieval-Bytes", "GB", monthly(73), Decimal("0.8")),
            ),
            ("GLACIER", "bulk", ("Bulk-Retrieval-Bytes", "GB", monthly(73), Decimal(0))),
        ],
    )
    def test_retrieval(
        self, pricing: PricingLoader, storage_class: str, speed: str, expected: tuple[Any, ...]
    ) -> None:
        items = pricing.price_s3(storage_class, 10, retrieval_gb=73, retrieval_speed=speed)
        assert billed(items)[1:] == [expected]
        assert pricing.fallbacks == []

    def test_one_time_charges(self, pricing: PricingLoader) -> None:
        items = pricing.price_s3_charges(
            [
                S3Charge("early_delete", "GLACIER", Decimal(12)),
                S3Charge("lifecycle_transition", "DEEP_ARCHIVE", Decimal(4000)),
            ]
        )
        assert billed(items) == [
            ("EarlyDelete-ByteHrs", "GB-Mo", Decimal(12), Decimal("0.11")),
            ("Requests-Tier3", "Requests", Decimal(4000), Decimal("0.005")),
        ]
        assert items[1].operation == "S3-GDATransition"

    def test_usage_types_carry_the_region(self, pricing: PricingLoader) -> None:
        charge = S3Charge("lifecycle_transition", "GLACIER", Decimal(1))
        assert (
            pricing.price_s3_charges([charge], "us-west-2")[0].usage_type == "USW2-Requests-Tier3"
        )

    def test_missing_prices_are_reported(self, tmp_path: Path) -> None:
        loader = synthetic_pricing(tmp_path, "s3", {"storage": RATES["storage"]})
        loader.price_s3("STANDARD_IA", 1, retrieval_gb=1)
        loader.price_s3_charges([S3Charge("early_delete", "GLACIER", Decimal(1))])
        assert [path for _, _, path in loader.fallbacks] == [
            "retrieval.STANDARD_IA.per_gb",
            "early_delete.GLACIER",
        ]


class TestYoungData:
    def test_billed_and_unmet_hours_make_up_the_minimum(self) -> None:
        young = YoungData()
        young.grow("STANDARD_IA", 730 * GB, START)
        charge = young.shrink("STANDARD_IA", 730 * GB, 0, START + timedelta(hours=100))
        assert charge == S3Charge("early_delete", "STANDARD_IA", Decimal(30 * 24 - 100))

    @pytest.mark.parametrize(
        ("storage_class", "days"),
        [("STANDARD_IA", 30), ("ONEZONE_IA", 30), ("GLACIER_IR", 90), ("GLACIER", 90)],
    )
    def test_the_charge_stops_at_the_minimum(self, storage_class: str, days: int) -> None:
        for short, expected in ((1, Decimal(1)), (0, None)):
            young = YoungData()
            young.grow(storage_class, 730 * GB, START)
            hour = START + timedelta(days=days, hours=-short)
            charge = young.shrink(storage_class, 730 * GB, 0, hour)
            assert (charge and charge.quantity) == expected

    def test_oldest_data_leaves_first(self) -> None:
        young = YoungData(100 * GB)
        young.grow("GLACIER", 830 * GB, START)
        hour = START + timedelta(hours=60)
        assert young.shrink("GLACIER", 830 * GB, 730 * GB, hour) is None
        charge = young.shrink("GLACIER", 730 * GB, 365 * GB, hour)
        assert charge is not None
        assert charge.quantity == Decimal(90 * 24 - 60) / 2

    def test_a_class_without_a_minimum_is_free_to_leave(self) -> None:
        young = YoungData()
        young.grow("STANDARD", 730 * GB, START)
        assert young.shrink("STANDARD", 730 * GB, 0, START) is None

    def test_demand_noise_is_not_a_deletion(self) -> None:
        young = YoungData()
        for stored in (700, 690, 710, 705, 730):
            young.grow("STANDARD_IA", stored * GB, START)
        charge = young.shrink("STANDARD_IA", 730 * GB, 0, START)
        assert charge is not None
        assert charge.quantity == 720


class TestTransitionRules:
    def test_objects_only_move_to_colder_classes(self) -> None:
        classes = {storage_class.value for storage_class in S3StorageClass}
        assert set(LIFECYCLE_TRANSITIONS) == classes
        for source, targets in LIFECYCLE_TRANSITIONS.items():
            assert targets < classes
            assert not any(source in LIFECYCLE_TRANSITIONS[target] for target in targets)

    def test_archived_intelligent_tiering_data_cannot_move_to_a_warmer_class(self) -> None:
        archived = (("frequent", 0.5), ("archive", 0.5))
        assert not can_transition("INTELLIGENT_TIERING", archived, "GLACIER_IR")
        assert can_transition("INTELLIGENT_TIERING", archived, "GLACIER")
        assert can_transition("INTELLIGENT_TIERING", (), "GLACIER_IR")


class TestScenarioFields:
    @pytest.mark.parametrize(
        ("shares", "problem"),
        [
            ({"frequent": 0.5, "infrequent": 0.4}, "add up to 1"),
            ({"frequent": 1.5, "infrequent": -0.5}, "between 0 and 1"),
            ({"hot": 1.0}, "unknown access tier"),
            ({}, "add up to 1"),
        ],
    )
    def test_impossible_shares(self, shares: dict[str, float], problem: str) -> None:
        assert problem in str(access_tiers_error(shares))

    def test_shares_are_added_up_as_written(self) -> None:
        assert access_tiers_error({"frequent": 0.7, "infrequent": 0.2, "archive": 0.1}) is None

    @pytest.mark.parametrize(
        ("fields", "problem"),
        [
            ({"retrieval_gb": 5}, "no retrieval fee"),
            ({"storage_class": "INTELLIGENT_TIERING", "retrieval_gb": 5}, "no retrieval fee"),
            ({"storage_class": "DEEP_ARCHIVE", "retrieval_gb": 5}, "no retrieval price"),
            ({"storage_class": "STANDARD_IA", "retrieval_speed": "bulk"}, "GLACIER only"),
            ({"access_tiers": {"frequent": 1}}, "INTELLIGENT_TIERING only"),
            (
                {"storage_class": "INTELLIGENT_TIERING", "access_tiers": {"frequent": 0.5}},
                "add up to 1",
            ),
        ],
    )
    def test_settings_the_class_does_not_have_are_rejected(
        self, tmp_path: Path, fields: dict[str, Any], problem: str
    ) -> None:
        event = {"hour": 0, "action": "create_s3_buckets", **fields}
        with pytest.raises(ValidationError, match=problem):
            make_director(tmp_path, [event])
        with pytest.raises(ValidationError, match=problem):
            make_director(tmp_path, baseline=[{"service": "s3", **fields}])
        director = make_director(tmp_path)
        with pytest.raises(ValueError, match=problem):
            director.create_s3_bucket("b", ACCOUNT, REGION, **fields)

    @pytest.mark.parametrize("target", [None, "STANDARD", "GLACIAL"])
    def test_a_transition_names_a_class_to_move_into(
        self, tmp_path: Path, target: str | None
    ) -> None:
        event = {"hour": 0, "action": "transition_s3_buckets", "storage_class": target}
        with pytest.raises(ValidationError, match="class to move objects into"):
            make_director(tmp_path, [event])


class TestVolumeTiers:
    def test_storage_below_the_first_tier_bills_one_rate(self, tmp_path: Path) -> None:
        run = run_buckets(tmp_path, baseline=[bucket(storage_gb=1000)])
        assert {row["line_item_unblended_rate"] for row in run.cur} == {"0.0230000000"}
        assert run.changes(cause="usage_tier") == []

    def test_buckets_share_the_tier_and_the_month_resets_it(self, tmp_path: Path) -> None:
        # 2 x 1,022,000 GB is 2,800 GB-months an hour: 51,200 after 18.3 hours.
        buckets = [bucket(name, storage_gb=1_022_000) for name in ("one", "two")]
        run = run_buckets(
            tmp_path,
            baseline=buckets,
            hours=48,
            simulation={
                "start_date": "2024-01-31T00:00:00Z",
                "duration_hours": 48,
                "accounts": [{"id": ACCOUNT, "name": "data", "regions": [REGION]}],
            },
        )
        rates: dict[int, set[str]] = {}
        for row in run.cur:
            hour = run.hour(row["line_item_usage_start_date"])
            rates.setdefault(hour, set()).add(row["line_item_unblended_rate"][:5])
        assert rates[17] == {"0.023"}
        assert rates[18] == {"0.023", "0.022"}
        assert rates[23] == {"0.022"}
        assert rates[24] == {"0.023"}
        changed = {record["resource_id"] for record in run.changes(cause="usage_tier")}
        assert changed == {"one", "two"}

    def test_standard_and_intelligent_tiering_have_separate_tiers(self, tmp_path: Path) -> None:
        run = run_buckets(
            tmp_path,
            baseline=[
                bucket("standard", storage_gb=3_000_000),
                bucket("tiering", storage_gb=3_000_000, storage_class="INTELLIGENT_TIERING"),
            ],
        )
        for usage_type in ("TimedStorage-ByteHrs", "TimedStorage-INT-FA-ByteHrs"):
            first = sum(
                row["line_item_usage_amount"]
                for row in run.cur
                if row["line_item_usage_type"] == usage_type
                and row["line_item_unblended_rate"].startswith("0.023")
            )
            assert first == pytest.approx(51_200)


class TestEarlyDelete:
    def created(self, **fields: Any) -> dict[str, Any]:
        return {
            "hour": 0,
            "action": "create_s3_buckets",
            "bucket_name": "b",
            "storage_class": "STANDARD_IA",
            "storage_gb": 730,
            "tags": {"Name": "b"},
            **fields,
        }

    def test_deleting_a_bucket(self, tmp_path: Path) -> None:
        run = run_buckets(
            tmp_path, events=[self.created(), {"hour": 11, "action": "delete_s3_buckets"}]
        )
        stored = usage(run, "TimedStorage-SIA-ByteHrs")
        assert list(stored) == list(range(1, 11))
        assert usage(run, "EarlyDelete-SIA") == {11: 710.0}
        (charge,) = one_time(run)
        assert charge["charge_type"] == "early_delete"
        assert charge["amount"] == pytest.approx(710 * 0.0125)
        assert run.checkpoints()[11]["one_time_cost"] == pytest.approx(charge["amount"])
        assert "one_time_cost" not in run.checkpoints()[12]

    def test_shrinking_bills_only_what_left(self, tmp_path: Path) -> None:
        shrink = {"action": "update_s3_bucket_storage", "storage_gb": 365}
        run = run_buckets(tmp_path, events=[self.created(), {"hour": 11, **shrink}])
        assert usage(run, "EarlyDelete-SIA") == {11: 355.0}

    def test_moving_to_another_class_restarts_the_minimum(self, tmp_path: Path) -> None:
        move = {"action": "update_s3_bucket_storage", "storage_gb": 730}
        run = run_buckets(
            tmp_path,
            events=[
                self.created(),
                {"hour": 11, "storage_class": "GLACIER_IR", **move},
                {"hour": 21, "action": "delete_s3_buckets"},
            ],
        )
        assert usage(run, "EarlyDelete-SIA") == {11: 710.0}
        assert usage(run, "EarlyDelete-GIR") == {21: 90 * 24 - 10.0}
        # A rewrite into another class is not a lifecycle transition.
        assert usage(run, "Requests-Tier4") == {}

    def test_two_deletions_in_one_hour_are_one_row(self, tmp_path: Path) -> None:
        shrink = {"hour": 11, "action": "update_s3_bucket_storage"}
        run = run_buckets(
            tmp_path,
            events=[
                self.created(),
                {**shrink, "storage_gb": 365},
                {**shrink, "storage_gb": 73},
            ],
        )
        rows = [row for row in run.cur if row["line_item_usage_type"] == "EarlyDelete-SIA"]
        assert [row["line_item_usage_amount"] for row in rows] == [pytest.approx(639)]

    def test_data_from_before_the_run_is_past_the_minimum(self, tmp_path: Path) -> None:
        run = run_buckets(
            tmp_path,
            baseline=[bucket(storage_class="GLACIER", storage_gb=730)],
            events=[{"hour": 5, "action": "delete_s3_buckets"}],
        )
        assert one_time(run) == []

    def test_bucket_that_demand_grows(self, tmp_path: Path) -> None:
        run = run_buckets(
            tmp_path,
            events=[self.created(), {"hour": 40, "action": "delete_s3_buckets"}],
            hours=48,
            demand={"enabled": True},
        )
        (hour,) = usage(run, "EarlyDelete-SIA")
        assert hour == 40


class TestTransitions:
    def test_one_request_per_object_once(self, tmp_path: Path) -> None:
        run = run_buckets(
            tmp_path,
            baseline=[bucket(storage_gb=730, object_count=25_000)],
            events=[
                {"hour": 6, "action": "transition_s3_buckets", "storage_class": "GLACIER"},
            ],
        )
        assert usage(run, "Requests-Tier3") == {6: 25_000.0}
        assert list(usage(run, "TimedStorage-ByteHrs")) == list(range(6))
        assert list(usage(run, "TimedStorage-GlacierByteHrs")) == list(range(6, 24))
        (row,) = [row for row in run.cur if row["line_item_usage_type"] == "Requests-Tier3"]
        assert row["line_item_operation"] == "S3-GlacierTransition"
        assert row["line_item_unblended_cost"] == pytest.approx(0.75)
        assert run.warnings() == []

    def test_impossible_transition_is_refused(self, tmp_path: Path) -> None:
        run = run_buckets(
            tmp_path,
            baseline=[bucket(storage_class="GLACIER", storage_gb=10, object_count=5)],
            events=[{"hour": 6, "action": "transition_s3_buckets", "storage_class": "STANDARD_IA"}],
        )
        assert len(run.director.refused_actions) == 1
        assert one_time(run) == []

    def test_unknown_object_count_is_reported(self, tmp_path: Path) -> None:
        run = run_buckets(
            tmp_path,
            baseline=[bucket(storage_gb=10)],
            events=[{"hour": 6, "action": "transition_s3_buckets", "storage_class": "GLACIER"}],
        )
        assert "no object_count" in run.warnings()[0]

    def test_monitoring_starts_with_intelligent_tiering(self, tmp_path: Path) -> None:
        run = run_buckets(
            tmp_path,
            baseline=[bucket(storage_gb=730, object_count=7300)],
            events=[
                {
                    "hour": 6,
                    "action": "transition_s3_buckets",
                    "storage_class": "INTELLIGENT_TIERING",
                },
                {
                    "hour": 12,
                    "action": "update_s3_bucket_storage",
                    "storage_gb": 730,
                    "object_count": 14600,
                },
            ],
        )
        assert usage(run, "Monitoring-Automation-INT") == pytest.approx(
            {hour: 10.0 if hour < 12 else 20.0 for hour in range(6, 24)}
        )

    def test_a_charge_after_the_last_hour_is_dropped(self, tmp_path: Path) -> None:
        director = make_director(tmp_path, hours=2)
        director.run()
        rid = director.create_s3_bucket("b", ACCOUNT, REGION, storage_gb=1, object_count=5)
        director.env.run(until=director.env.now + 60)
        assert director.transition_s3_bucket(rid, "GLACIER")
        end = START + timedelta(hours=2)
        assert all(piece.end_time <= end for piece in director.interval_ledger.close_all(end))

    def test_charges_reach_the_bill_beside_a_commitment(self, tmp_path: Path) -> None:
        run = run_buckets(
            tmp_path,
            baseline=[bucket(storage_gb=730, object_count=1000)],
            events=[{"hour": 6, "action": "transition_s3_buckets", "storage_class": "GLACIER"}],
            commitments=[
                {
                    "type": "savings_plan",
                    "name": "compute",
                    "offering_type": "ComputeSavingsPlans",
                    "term": "1yr",
                    "owner_account_id": ACCOUNT,
                    "hourly_commitment": "0.1",
                    "payment_option": "No Upfront",
                }
            ],
        )
        assert usage(run, "Requests-Tier3") == {6: 1000.0}


class TestAccess:
    def test_retrieval_changes_and_bulk_is_free(self, tmp_path: Path) -> None:
        access = {"action": "update_s3_bucket_access"}
        run = run_buckets(
            tmp_path,
            baseline=[bucket(storage_class="GLACIER", storage_gb=730)],
            events=[
                {"hour": 4, "retrieval_gb": 7300, **access},
                {"hour": 8, "retrieval_speed": "bulk", **access},
                {"hour": 12, "retrieval_gb": 0, **access},
            ],
        )
        standard = [r for r in run.cur if r["line_item_usage_type"] == "Standard-Retrieval-Bytes"]
        bulk = [r for r in run.cur if r["line_item_usage_type"] == "Bulk-Retrieval-Bytes"]
        assert [row["line_item_unblended_cost"] for row in standard] == pytest.approx([0.1] * 4)
        assert [row["line_item_usage_amount"] for row in bulk] == pytest.approx([10.0] * 4)
        assert {row["line_item_unblended_cost"] for row in bulk} == {0.0}
        assert {row["product_fee_code"] for row in standard} == {"S3-Standard-Retrieval"}
        assert "storage_class" not in dict(standard[0]["product"])

    def test_settings_the_class_does_not_have_are_refused(self, tmp_path: Path) -> None:
        run = run_buckets(
            tmp_path,
            baseline=[bucket(storage_gb=730)],
            events=[
                {"hour": 1, "action": "update_s3_bucket_access", "retrieval_gb": 10},
                {
                    "hour": 2,
                    "action": "update_s3_bucket_access",
                    "access_tiers": {"frequent": 0.5, "infrequent": 0.5},
                },
            ],
        )
        assert len(run.director.refused_actions) == 2
        assert {row["line_item_usage_type"] for row in run.cur} == {"TimedStorage-ByteHrs"}

    def test_leaving_a_class_drops_its_settings(self, tmp_path: Path) -> None:
        run = run_buckets(
            tmp_path,
            baseline=[
                bucket(
                    storage_gb=730,
                    storage_class="INTELLIGENT_TIERING",
                    object_count=10,
                    access_tiers={"frequent": 0.5, "infrequent": 0.5},
                )
            ],
            events=[{"hour": 3, "action": "transition_s3_buckets", "storage_class": "GLACIER"}],
        )
        assert set(usage(run, "TimedStorage-INT-IA-ByteHrs")) == {0, 1, 2}
        assert set(usage(run, "Monitoring-Automation-INT")) == {0, 1, 2}


class TestAnomalies:
    def run_file(self, path: Path, output_dir: Path) -> list[dict[str, Any]]:
        scenario: ScenarioConfig = load_scenario(path)
        director = FluxDirector(scenario=scenario, output_dir=output_dir)
        observer = GroundTruthObserver(
            output_dir=output_dir,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
        )
        observer.set_anomaly_definitions(scenario.anomalies)
        director.add_observer(observer)
        director.run()
        assert director.pricing_loader.fallbacks == []
        answer: list[dict[str, Any]] = json.loads(
            (output_dir / "ground_truth" / "anomalies.json").read_text()
        )
        return answer

    def test_retrieval_spike_matches_its_label(self, tmp_path: Path) -> None:
        (anomaly,) = self.run_file(TEACHING / "s3_storage_classes.yaml", tmp_path)
        observed = anomaly["observed"]
        assert observed["status"] == "fired"
        assert observed["cost_delta_per_hour"] == pytest.approx(
            anomaly["expected_detection"]["cost_delta_per_hour"]
        )
        assert observed["first_change_at"] == "2026-03-07T06:00:00Z"
        assert observed["ended_at"] == "2026-03-08T06:00:00Z"
        assert "one_time_cost" not in observed

    def test_an_anomaly_owns_the_one_time_charge_it_causes(self, tmp_path: Path) -> None:
        path = tmp_path / "scenario.yaml"
        path.write_text(
            json.dumps(
                {
                    "company": "test-company",
                    "seed": 42,
                    "simulation": {
                        "start_date": "2024-01-15T00:00:00Z",
                        "duration_hours": 24,
                        "accounts": [{"id": ACCOUNT, "name": "data", "regions": [REGION]}],
                    },
                    "demand": {"enabled": False},
                    "baseline": {"resources": [bucket(storage_gb=730, object_count=1_000_000)]},
                    "anomalies": [
                        {
                            "name": "small_objects_archived",
                            "day": 0,
                            "hour": 5,
                            "description": "A lifecycle rule archived a million small objects",
                            "severity": "low",
                            "events": [
                                {"action": "transition_s3_buckets", "storage_class": "GLACIER"}
                            ],
                        }
                    ],
                }
            )
        )
        (anomaly,) = self.run_file(path, tmp_path / "out")
        assert anomaly["observed"]["status"] == "fired"
        assert anomaly["observed"]["one_time_cost"] == pytest.approx(30.0)
        assert anomaly["observed"]["resource_ids"] == ["b"]
