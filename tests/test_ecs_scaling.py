"""ECS service scale-up lifecycle, billing and demand-rebase regressions.

A scripted ``update_ecs_services`` that raises ``desired_count`` used to add
pending tasks that no process ever promoted, so the service kept billing its
old ``running_count`` forever.  These tests pin the delayed promotion, the
billed task quantities before and after it, the ground-truth delta, the
normal timer races, and the demand-profile baseline rebase.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.models import ECSServiceResource, Resource, ResourceState
from curgen.observers.base import Observer
from curgen.observers.cur2 import CUR2Observer
from curgen.observers.ground_truth import GroundTruthObserver
from curgen.scenario import ScenarioConfig
from curgen.world import WorldState
from tests.test_ground_truth_reconciliation import _reconciliation_errors

ACCOUNT_ID = "123456789012"
REGION = "us-east-1"
CLUSTER_NAME = "cluster"
SERVICE_NAME = "service"
CPU = "512"
MEMORY = "1024"
START = datetime(2024, 1, 1, tzinfo=UTC)
TASK_PRICE = 0.5 * 0.04048 + 1.0 * 0.004445


def _make_director(
    tmp_path: Path,
    *,
    seed: int = 42,
    duration_hours: int = 24,
    demand: dict[str, Any] | None = None,
) -> FluxDirector:
    data: dict[str, Any] = {
        "seed": seed,
        "company": "test-company",
        "simulation": {
            "start_date": START.isoformat(),
            "duration_hours": duration_hours,
            "accounts": [{"id": ACCOUNT_ID, "name": "test-account", "regions": [REGION]}],
        },
    }
    if demand is not None:
        data["demand"] = demand
    return FluxDirector(scenario=ScenarioConfig.model_validate(data), output_dir=tmp_path)


def _create_service(director: FluxDirector, desired_count: int = 2) -> str:
    director.create_ecs_cluster(
        cluster_name=CLUSTER_NAME,
        account_id=ACCOUNT_ID,
        region=REGION,
    )
    return director.create_ecs_service(
        cluster_name=CLUSTER_NAME,
        service_name=SERVICE_NAME,
        task_definition="task:1",
        desired_count=desired_count,
        launch_type="FARGATE",
        cpu=CPU,
        memory=MEMORY,
        account_id=ACCOUNT_ID,
        region=REGION,
    )


def _service(director: FluxDirector, service_arn: str) -> ECSServiceResource:
    resource = director.world.get_resource(service_arn)
    assert isinstance(resource, ECSServiceResource)
    return resource


def _counts(resource: ECSServiceResource) -> tuple[int, int, int]:
    return resource.desired_count, resource.running_count, resource.pending_count


class _Recorder(Observer):
    """Records state-change and demand-rebase notifications in memory."""

    def __init__(self, output_dir: Path, world_state: WorldState) -> None:
        super().__init__(output_dir, world_state)
        self.state_changes: list[tuple[str, datetime]] = []
        self.demand_rebases: list[tuple[str, tuple[str, ...]]] = []

    def on_state_change(
        self,
        resource: Resource,
        old_state: ResourceState,  # noqa: ARG002
        new_state: ResourceState,  # noqa: ARG002
        timestamp: datetime,
    ) -> None:
        self.state_changes.append((resource.id, timestamp))

    def on_hour_boundary(self, hour: int, timestamp: datetime) -> None:
        pass

    def on_tag_change(
        self,
        resource: Resource,
        old_tags: dict[str, str],
        new_tags: dict[str, str],
        timestamp: datetime,
    ) -> None:
        pass

    def on_demand_rebase(self, resource: Resource, attribute_names: Any) -> None:
        self.demand_rebases.append((resource.id, tuple(attribute_names)))

    def finalize(self) -> None:
        pass


def _service_notifications(recorder: _Recorder, service_arn: str) -> list[datetime]:
    return [timestamp for rid, timestamp in recorder.state_changes if rid == service_arn]


def _read_ground_truth(output_dir: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for path in sorted((output_dir / "ground_truth").glob("*.jsonl")):
        for line in path.read_text().splitlines():
            if line.strip():
                records.append(json.loads(line))
    return records


def _service_state_changes(records: list[dict[str, Any]], service_arn: str) -> list[dict[str, Any]]:
    return [
        record
        for record in records
        if record.get("event_type") == "state_change" and record.get("resource_id") == service_arn
    ]


class TestScaleUpPromotion:
    """The extra tasks start after a fixed delay and bill at the new size."""

    def test_scale_up_promotes_pending_tasks_after_fixed_delay(self, tmp_path: Path) -> None:
        director = _make_director(tmp_path)
        recorder = _Recorder(tmp_path, director.world)
        director.add_observer(recorder)
        service_arn = _create_service(director, desired_count=2)

        director.env.run(until=100)
        service = _service(director, service_arn)
        assert _counts(service) == (2, 2, 0)

        recorder.state_changes.clear()
        recorder.demand_rebases.clear()
        random_state = director.world.random.getstate()

        assert director.update_ecs_service(service_arn, desired_count=5) is True
        assert _counts(service) == (5, 2, 3)
        assert director.world.random.getstate() == random_state
        assert recorder.demand_rebases == [(service_arn, ("desired_count",))]
        assert len(_service_notifications(recorder, service_arn)) == 1

        director.env.run(until=119)
        assert _counts(service) == (5, 2, 3)
        assert len(_service_notifications(recorder, service_arn)) == 1

        director.env.run(until=121)
        assert _counts(service) == (5, 5, 0)
        notifications = _service_notifications(recorder, service_arn)
        assert len(notifications) == 2
        assert notifications[1] - notifications[0] == timedelta(seconds=20)
        assert recorder.demand_rebases == [
            (service_arn, ("desired_count",)),
            (service_arn, ("running_count",)),
        ]

    def test_scale_up_bills_exact_quantities_and_records_ground_truth_delta(
        self, tmp_path: Path
    ) -> None:
        scenario = ScenarioConfig.model_validate(
            {
                "seed": 42,
                "company": "test-company",
                "simulation": {
                    "start_date": START.isoformat(),
                    "duration_hours": 6,
                    "accounts": [{"id": ACCOUNT_ID, "name": "test-account", "regions": [REGION]}],
                },
                "demand": {"enabled": False},
                "scripted_events": [
                    {
                        "hour": 0,
                        "action": "create_ecs_clusters",
                        "count": 1,
                        "cluster_name": CLUSTER_NAME,
                    },
                    {
                        "hour": 0,
                        "action": "create_ecs_services",
                        "count": 1,
                        "cluster_name": CLUSTER_NAME,
                        "service_name": SERVICE_NAME,
                        "task_definition": "task:1",
                        "desired_size": 2,
                        "launch_type": "FARGATE",
                        "cpu": CPU,
                        "memory": MEMORY,
                    },
                    {
                        "hour": 3,
                        "action": "update_ecs_services",
                        "selector": "resource_type=ecs_service",
                        "desired_size": 5,
                    },
                ],
            }
        )
        director = FluxDirector(scenario=scenario, output_dir=tmp_path)
        director.add_observer(
            CUR2Observer(
                output_dir=tmp_path,
                world_state=director.world,
                pricing_loader=director.pricing_loader,
                interval_ledger=director.interval_ledger,
                scenario=scenario,
                commitment_ledger=director.commitment_ledger,
            )
        )
        director.add_observer(
            GroundTruthObserver(
                output_dir=tmp_path,
                world_state=director.world,
                pricing_loader=director.pricing_loader,
            )
        )
        director.run()

        service = next(
            resource
            for resource in director.world.resources.values()
            if isinstance(resource, ECSServiceResource)
        )
        assert _counts(service) == (5, 5, 0)

        rows = [
            row
            for row in read_cur2_table(tmp_path).to_pylist()
            if row["line_item_product_code"] == "AmazonECS"
        ]
        by_hour: dict[int, dict[str, float]] = {}
        for row in rows:
            hour = row["line_item_usage_start_date"].hour
            by_hour.setdefault(hour, {})[row["line_item_usage_type"]] = float(
                row["line_item_usage_amount"]
            )
        for hour in (1, 2, 3):
            assert by_hour[hour] == {
                "USE1-Fargate-vCPU-Hours:perCPU": 1.0,
                "USE1-Fargate-GB-Hours": 2.0,
            }
        for hour in (4, 5):
            assert by_hour[hour] == {
                "USE1-Fargate-vCPU-Hours:perCPU": 2.5,
                "USE1-Fargate-GB-Hours": 5.0,
            }

        records = _read_ground_truth(tmp_path)
        assert _reconciliation_errors(records) == []
        changes = _service_state_changes(records, service.id)
        post_update = [
            record
            for record in changes
            if datetime.fromisoformat(record["timestamp"]) >= START + timedelta(hours=3)
        ]
        assert len(post_update) == 2
        assert datetime.fromisoformat(post_update[0]["timestamp"]) == START + timedelta(hours=3)
        assert float(post_update[0]["cost_delta"]) == 0.0
        assert datetime.fromisoformat(post_update[1]["timestamp"]) == START + timedelta(
            hours=3, seconds=20
        )
        assert float(post_update[1]["cost_delta"]) == pytest.approx(3 * TASK_PRICE)


class TestScaleUpRaces:
    """Overlapping timers, scale-downs, deletes and scale-to-zero."""

    def test_update_while_create_timer_pending_promotes_once(self, tmp_path: Path) -> None:
        director = _make_director(tmp_path)
        recorder = _Recorder(tmp_path, director.world)
        director.add_observer(recorder)
        service_arn = _create_service(director, desired_count=2)
        service = _service(director, service_arn)
        assert _counts(service) == (2, 0, 2)

        recorder.state_changes.clear()
        assert director.update_ecs_service(service_arn, desired_count=5) is True
        assert _counts(service) == (5, 0, 5)

        director.env.run(until=9)
        assert _counts(service) == (5, 0, 5)

        director.env.run(until=35)
        assert _counts(service) == (5, 5, 0)
        timestamps = _service_notifications(recorder, service_arn)
        assert len(timestamps) == 2
        assert timestamps[0] == START
        assert timedelta(seconds=9) < timestamps[1] - START <= timedelta(seconds=30)

    def test_two_quick_scale_ups_promote_once_to_latest_desired(self, tmp_path: Path) -> None:
        director = _make_director(tmp_path)
        recorder = _Recorder(tmp_path, director.world)
        director.add_observer(recorder)
        service_arn = _create_service(director, desired_count=2)
        director.env.run(until=100)
        service = _service(director, service_arn)
        assert _counts(service) == (2, 2, 0)

        recorder.state_changes.clear()
        assert director.update_ecs_service(service_arn, desired_count=5) is True
        director.env.run(until=105)
        assert director.update_ecs_service(service_arn, desired_count=8) is True
        assert _counts(service) == (8, 2, 6)

        director.env.run(until=119)
        assert _counts(service) == (8, 2, 6)
        director.env.run(until=121)
        assert _counts(service) == (8, 8, 0)
        timestamps = _service_notifications(recorder, service_arn)
        assert len(timestamps) == 3
        assert timestamps[-1] == START + timedelta(seconds=120)

        director.env.run(until=130)
        assert _counts(service) == (8, 8, 0)
        assert len(_service_notifications(recorder, service_arn)) == 3

    def test_scale_up_then_down_before_promotion_promotes_nothing(self, tmp_path: Path) -> None:
        director = _make_director(tmp_path)
        recorder = _Recorder(tmp_path, director.world)
        director.add_observer(recorder)
        service_arn = _create_service(director, desired_count=2)
        director.env.run(until=100)
        service = _service(director, service_arn)
        assert _counts(service) == (2, 2, 0)

        recorder.state_changes.clear()
        assert director.update_ecs_service(service_arn, desired_count=5) is True
        director.env.run(until=105)
        assert director.update_ecs_service(service_arn, desired_count=1) is True
        assert _counts(service) == (1, 1, 0)
        assert len(_service_notifications(recorder, service_arn)) == 2

        director.env.run(until=119)
        director.env.run(until=121)
        assert _counts(service) == (1, 1, 0)
        assert len(_service_notifications(recorder, service_arn)) == 2

    def test_scale_down_while_scale_up_is_pending_keeps_pending_consistent(
        self, tmp_path: Path
    ) -> None:
        director = _make_director(tmp_path)
        service_arn = _create_service(director, desired_count=2)
        director.env.run(until=100)
        service = _service(director, service_arn)

        assert director.update_ecs_service(service_arn, desired_count=5) is True
        director.env.run(until=105)
        assert director.update_ecs_service(service_arn, desired_count=3) is True
        assert _counts(service) == (3, 2, 1)

        director.env.run(until=121)
        assert _counts(service) == (3, 3, 0)

    def test_delete_before_promotion_does_not_bill_or_warn(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        director = _make_director(tmp_path)
        recorder = _Recorder(tmp_path, director.world)
        director.add_observer(recorder)
        service_arn = _create_service(director, desired_count=2)
        director.env.run(until=100)

        recorder.state_changes.clear()
        assert director.update_ecs_service(service_arn, desired_count=5) is True
        director.env.run(until=115)
        assert director.delete_ecs_service(service_arn) is True
        service = _service(director, service_arn)
        assert service.pending_count == 3
        assert len(_service_notifications(recorder, service_arn)) == 2

        with caplog.at_level(logging.WARNING, logger="curgen.director.services.ecs"):
            director.env.run(until=121)

        assert _counts(service) == (5, 2, 3)
        assert len(_service_notifications(recorder, service_arn)) == 2
        assert [record for record in caplog.records if record.name.endswith("ecs")] == []

    def test_scale_to_zero_and_back_up_ignores_stale_timer(self, tmp_path: Path) -> None:
        director = _make_director(tmp_path)
        recorder = _Recorder(tmp_path, director.world)
        director.add_observer(recorder)
        service_arn = _create_service(director, desired_count=2)
        director.env.run(until=100)
        service = _service(director, service_arn)

        recorder.state_changes.clear()
        assert director.update_ecs_service(service_arn, desired_count=0) is True
        assert _counts(service) == (0, 0, 0)

        director.env.run(until=130)
        assert _counts(service) == (0, 0, 0)
        assert director.update_ecs_service(service_arn, desired_count=5) is True
        assert _counts(service) == (5, 0, 5)
        director.env.run(until=145)
        assert director.update_ecs_service(service_arn, desired_count=0) is True
        assert _counts(service) == (0, 0, 0)
        director.env.run(until=155)
        assert _counts(service) == (0, 0, 0)
        assert len(_service_notifications(recorder, service_arn)) == 3

        assert director.update_ecs_service(service_arn, desired_count=4) is True
        assert _counts(service) == (4, 0, 4)
        director.env.run(until=174)
        assert _counts(service) == (4, 0, 4)
        director.env.run(until=176)
        assert _counts(service) == (4, 4, 0)
        timestamps = _service_notifications(recorder, service_arn)
        assert len(timestamps) == 5
        assert timestamps[-1] == START + timedelta(seconds=175)

    def test_stale_timer_after_immediate_scale_down_records_no_extra_delta(
        self, tmp_path: Path
    ) -> None:
        scenario = ScenarioConfig.model_validate(
            {
                "seed": 42,
                "company": "test-company",
                "simulation": {
                    "start_date": START.isoformat(),
                    "duration_hours": 6,
                    "accounts": [{"id": ACCOUNT_ID, "name": "test-account", "regions": [REGION]}],
                },
                "demand": {"enabled": False},
                "scripted_events": [
                    {
                        "hour": 0,
                        "action": "create_ecs_clusters",
                        "count": 1,
                        "cluster_name": CLUSTER_NAME,
                    },
                    {
                        "hour": 0,
                        "action": "create_ecs_services",
                        "count": 1,
                        "cluster_name": CLUSTER_NAME,
                        "service_name": SERVICE_NAME,
                        "task_definition": "task:1",
                        "desired_size": 2,
                        "launch_type": "FARGATE",
                        "cpu": CPU,
                        "memory": MEMORY,
                    },
                    {
                        "hour": 3,
                        "action": "update_ecs_services",
                        "selector": "resource_type=ecs_service",
                        "desired_size": 5,
                    },
                    {
                        "hour": 3,
                        "action": "update_ecs_services",
                        "selector": "resource_type=ecs_service",
                        "desired_size": 1,
                    },
                ],
            }
        )
        director = FluxDirector(scenario=scenario, output_dir=tmp_path)
        director.add_observer(
            GroundTruthObserver(
                output_dir=tmp_path,
                world_state=director.world,
                pricing_loader=director.pricing_loader,
            )
        )
        director.run()

        service = next(
            resource
            for resource in director.world.resources.values()
            if isinstance(resource, ECSServiceResource)
        )
        assert _counts(service) == (1, 1, 0)

        records = _read_ground_truth(tmp_path)
        assert _reconciliation_errors(records) == []
        changes = _service_state_changes(records, service.id)
        at_three = [
            record
            for record in changes
            if datetime.fromisoformat(record["timestamp"]) == START + timedelta(hours=3)
        ]
        assert len(at_three) == 2
        assert float(at_three[0]["cost_delta"]) == 0.0
        assert float(at_three[1]["cost_delta"]) == pytest.approx(-TASK_PRICE)
        assert not [
            record
            for record in changes
            if datetime.fromisoformat(record["timestamp"]) > START + timedelta(hours=3)
        ]


class TestScaleUpDemandProfile:
    """A scaled service bills around its new size under a demand profile."""

    def test_demand_rebases_running_count_around_new_size(self, tmp_path: Path) -> None:
        scenario = ScenarioConfig.model_validate(
            {
                "seed": 42,
                "company": "test-company",
                "simulation": {
                    "start_date": START.isoformat(),
                    "duration_hours": 15,
                    "accounts": [{"id": ACCOUNT_ID, "name": "test-account", "regions": [REGION]}],
                },
                "demand": {
                    "cadence": {"profile": "none"},
                    "overrides": {"ecs_service": {"noise": 0}},
                },
                "scripted_events": [
                    {
                        "hour": 0,
                        "action": "create_ecs_clusters",
                        "count": 1,
                        "cluster_name": CLUSTER_NAME,
                    },
                    {
                        "hour": 0,
                        "action": "create_ecs_services",
                        "count": 1,
                        "cluster_name": CLUSTER_NAME,
                        "service_name": SERVICE_NAME,
                        "task_definition": "task:1",
                        "desired_size": 2,
                        "launch_type": "FARGATE",
                        "cpu": CPU,
                        "memory": MEMORY,
                    },
                    {
                        "hour": 3,
                        "action": "update_ecs_services",
                        "selector": "resource_type=ecs_service",
                        "desired_size": 5,
                    },
                ],
            }
        )
        director = FluxDirector(scenario=scenario, output_dir=tmp_path)
        director.add_observer(
            CUR2Observer(
                output_dir=tmp_path,
                world_state=director.world,
                pricing_loader=director.pricing_loader,
                interval_ledger=director.interval_ledger,
                scenario=scenario,
                commitment_ledger=director.commitment_ledger,
            )
        )
        director.run()

        service = next(
            resource
            for resource in director.world.resources.values()
            if isinstance(resource, ECSServiceResource)
        )
        assert _counts(service) == (5, 5, 0)

        rows = [
            row
            for row in read_cur2_table(tmp_path).to_pylist()
            if row["line_item_product_code"] == "AmazonECS"
            and row["line_item_usage_type"] == "USE1-Fargate-GB-Hours"
        ]
        by_hour = {
            row["line_item_usage_start_date"].replace(tzinfo=UTC).hour: float(
                row["line_item_usage_amount"]
            )
            for row in rows
        }
        # Off-hours factor 0.6, damped to 0.8: the 2-task baseline stays at 2
        # tasks, the 5-task scale-up settles at 4 rather than reverting to 2,
        # and the business-hours block returns to the full 5.
        for hour in (1, 2, 3):
            assert by_hour[hour] == 2.0
        for hour in range(4, 13):
            assert by_hour[hour] == 4.0
        for hour in (13, 14):
            assert by_hour[hour] == 5.0
