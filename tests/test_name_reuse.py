"""A name can be created again once the resource that held it is deleted (#138).

Both resources report the same AWS ID, but they are separate resources: nothing one of
them was, had or cost may show up on the other. Every end-to-end test runs through the
CLI entry point, so all three outputs come from the same wiring users get.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq
import pytest
import yaml

from curgen import cli
from curgen.billing_interval import BillingInterval, IntervalLedger
from curgen.cur2_files import read_cur2_table
from curgen.director import FluxDirector
from curgen.focus_files import focus_parquet_files
from curgen.lifetimes import lifetime_id, split_lifetime_id
from curgen.models import ECSServiceResource, ResourceState, S3BucketResource
from curgen.scenario import ScenarioConfig
from curgen.world import ResourceExistsError

ACCOUNT_A = "123456789012"
ACCOUNT_B = "210987654321"
START = datetime(2024, 1, 15, tzinfo=UTC)

#: First create at hour 1, delete at hour 4, second create at hour 7, end at hour 10.
CREATE_1, DELETE_1, CREATE_2, END = 1, 4, 7, 10


def _config(events: list[dict[str, Any]], **extra: Any) -> dict[str, Any]:
    return {
        "company": "TestCo",
        "seed": 42,
        "simulation": {
            "start_date": START.isoformat(),
            "duration_hours": extra.pop("hours", END),
            "accounts": [
                {"id": ACCOUNT_A, "name": "A", "regions": ["us-east-1"]},
                {"id": ACCOUNT_B, "name": "B", "regions": ["us-west-2"]},
            ],
        },
        "demand": {"enabled": False},
        "scripted_events": events,
        **extra,
    }


class _Output:
    """The files one run wrote, checked for leaked internal IDs on construction."""

    def __init__(self, root: Path) -> None:
        self.root = root
        cur = read_cur2_table(root)
        self.cur: list[dict[str, Any]] = cur.to_pylist()
        self.focus: list[dict[str, Any]] = [
            row for path in focus_parquet_files(root) for row in pq.read_table(path).to_pylist()
        ]
        self.truth: list[dict[str, Any]] = [
            json.loads(line)
            for path in sorted((root / "ground_truth").glob("*.jsonl"))
            for line in path.read_text(encoding="utf-8").splitlines()
        ]
        texts = [path.read_text(encoding="utf-8") for path in root.rglob("*.json*")]
        for text in [*texts, repr(self.cur), repr(self.focus)]:
            assert "\x1f" not in text
            assert "\\u001f" not in text
            assert "\\x1f" not in text

    def files(self) -> dict[str, bytes]:
        return {
            str(path.relative_to(self.root)): path.read_bytes()
            for path in sorted(self.root.rglob("*"))
            if path.is_file()
        }

    def cur_rows(self, aws_id: str) -> list[dict[str, Any]]:
        return [row for row in self.cur if row["line_item_resource_id"] == aws_id]

    def focus_rows(self, aws_id: str) -> list[dict[str, Any]]:
        return [row for row in self.focus if row["ResourceId"] == aws_id]

    def events(self, aws_id: str, event_type: str = "state_change") -> list[dict[str, Any]]:
        return [
            record
            for record in self.truth
            if record.get("resource_id") == aws_id and record["event_type"] == event_type
        ]


def _hour(moment: datetime) -> int:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return int((moment - START) // timedelta(hours=1))


@pytest.fixture()
def run(tmp_path: Path) -> Callable[..., _Output]:
    def _run(config: dict[str, Any], *args: str, name: str = "run") -> _Output:
        scenario = tmp_path / "scenario.yaml"
        scenario.write_text(yaml.safe_dump(config), encoding="utf-8")
        out = tmp_path / name
        argv = ["run", f"--scenario={scenario}", f"--output={out}", "--focus", "--no-progress"]
        assert cli.main([*argv, *args]) == 0
        (root,) = [path for path in out.iterdir() if path.is_dir()]
        return _Output(root)

    return _run


_ARN = f"arn:aws:{{}}:us-east-1:{ACCOUNT_A}:"

#: create action, fields both creates share, fields that differ, AWS ID, FOCUS name.
_TYPES = [
    pytest.param(
        "s3_buckets",
        {"bucket_name": "again"},
        ({"storage_gb": 1000}, {"storage_gb": 5000, "storage_class": "STANDARD_IA"}),
        "again",
        None,
        id="s3",
    ),
    pytest.param(
        "sqs_queues",
        {"queue_name": "again"},
        ({"monthly_requests": 90_000_000}, {"monthly_requests": 10_000_000}),
        _ARN.format("sqs") + "again",
        "again",
        id="sqs",
    ),
    pytest.param(
        "sns_topics",
        {"topic_name": "again"},
        ({"monthly_notifications": 90_000_000}, {"monthly_notifications": 10_000_000}),
        _ARN.format("sns") + "again",
        "again",
        id="sns",
    ),
    pytest.param(
        "log_groups",
        {"log_group_name": "/again"},
        ({"ingested_bytes_per_month": 10**12}, {"ingested_bytes_per_month": 3 * 10**12}),
        _ARN.format("logs") + "log-group:/again",
        "/again",
        id="log-group",
    ),
    pytest.param(
        "cloudwatch_alarms",
        {"alarm_name": "again"},
        ({"metric_count": 1}, {"metric_count": 4}),
        _ARN.format("cloudwatch") + "alarm:again",
        "again",
        id="cloudwatch-alarm",
    ),
    pytest.param(
        "eks_clusters",
        {"cluster_name": "again"},
        ({}, {"extended_support": True}),
        _ARN.format("eks") + "cluster/again",
        "again",
        id="eks-cluster",
    ),
    pytest.param(
        "opensearch_domains",
        {"domain_name": "again"},
        ({"instance_count": 1}, {"instance_count": 3}),
        _ARN.format("es") + "domain/again",
        "again",
        id="opensearch",
    ),
    pytest.param(
        "ecs_services",
        {"cluster_name": "web", "service_name": "again"},
        ({"desired_size": 2}, {"desired_size": 5, "cpu": "1024", "memory": "2048"}),
        _ARN.format("ecs") + "service/web/again",
        "again",
        id="ecs-service",
    ),
    pytest.param(
        "bedrock_endpoints",
        {"endpoint_name": "again"},
        ({"hourly_input_tokens": 10**6}, {"hourly_input_tokens": 7 * 10**6}),
        None,
        "again",
        id="bedrock",
    ),
    pytest.param(
        "sagemaker_endpoints",
        {"endpoint_name": "again"},
        ({"instance_count": 1}, {"instance_count": 4}),
        _ARN.format("sagemaker") + "endpoint/again",
        "again",
        id="sagemaker-endpoint",
    ),
    pytest.param(
        "athena_workgroups",
        {"workgroup_name": "again"},
        ({"monthly_tb_scanned": 100}, {"monthly_tb_scanned": 700}),
        _ARN.format("athena") + "workgroup/again",
        "again",
        id="athena-workgroup",
    ),
    pytest.param(
        "glue_jobs",
        {"job_name": "again", "run_every_hours": 1},
        ({"dpus": 2}, {"dpus": 20}),
        _ARN.format("glue") + "job/again",
        "again",
        id="glue-job",
    ),
    pytest.param(
        "glue_catalogs",
        {},
        ({"stored_objects": 1_000_000}, {"stored_objects": 9_000_000}),
        _ARN.format("glue") + "catalog",
        None,
        id="glue-catalog",
    ),
]


def _cycle(
    kind: str, name: dict[str, Any], variants: tuple[dict[str, Any], dict[str, Any]]
) -> list[dict[str, Any]]:
    first, second = variants
    create = {"action": f"create_{kind}", **name}
    return [
        {"hour": 0, "action": "create_ecs_clusters", "cluster_name": "web"},
        {"hour": CREATE_1, **create, **first, "tags": {"owner": "first", "old": "yes"}},
        {"hour": DELETE_1, "action": f"delete_{kind}", "selector": "tag:owner=first"},
        {"hour": CREATE_2, **create, **second, "tags": {"owner": "second"}},
    ]


@pytest.mark.parametrize(("kind", "name", "variants", "aws_id", "display_name"), _TYPES)
@pytest.mark.parametrize("demand", [False, True], ids=["flat", "demand"])
def test_each_lifetime_has_its_own_rows_tags_cost_and_ground_truth(
    run: Callable[..., _Output],
    kind: str,
    name: dict[str, Any],
    variants: tuple[dict[str, Any], dict[str, Any]],
    aws_id: str | None,
    display_name: str | None,
    demand: bool,
) -> None:
    config = _config(_cycle(kind, name, variants), demand={"enabled": demand})
    if demand:
        config["demand"]["cadence"] = {"profile": "business"}
    output = run(config)
    if aws_id is None:
        (aws_id,) = {r["ResourceId"] for r in output.focus if r["ResourceName"] == display_name}
        assert aws_id

    # The bill: one AWS ID, billed only while a resource held the name, with the tags and
    # cost of whichever one that was.
    cur_cost: dict[int, float] = defaultdict(float)
    for row in output.cur_rows(aws_id):
        hour = _hour(row["line_item_usage_start_date"])
        assert CREATE_1 <= hour <= DELETE_1 or CREATE_2 <= hour < END
        tags = dict(row["resource_tags"])
        expected = {"owner": "first", "old": "yes"} if hour <= DELETE_1 else {"owner": "second"}
        assert {key.removeprefix("user_"): value for key, value in tags.items()} == expected
        cur_cost[hour] += float(row["line_item_unblended_cost"])
    assert set(range(CREATE_1 + 1, DELETE_1)) | set(range(CREATE_2 + 1, END)) <= set(cur_cost)

    focus_cost: dict[int, float] = defaultdict(float)
    for row in output.focus_rows(aws_id):
        hour = _hour(row["ChargePeriodStart"])
        assert row["ResourceName"] == display_name
        assert json.loads(row["Tags"])["owner"] == ("first" if hour <= DELETE_1 else "second")
        focus_cost[hour] += float(row["BilledCost"])
    assert focus_cost == pytest.approx(cur_cost, abs=1e-6)

    # Ground truth: two complete life stories, each with its own running cost.
    events = output.events(aws_id)
    ends = [i for i, event in enumerate(events) if event["new_state"] == "terminated"]
    assert len(ends) == 1
    first, second = events[: ends[0] + 1], events[ends[0] + 1 :]
    for story in (first, second):
        assert story[0]["previous_state"] == story[0]["new_state"] != "terminated"
        for before, after in zip(story, story[1:], strict=False):
            assert after["previous_state"] == before["new_state"]
    assert sum(event["cost_delta"] for event in first) == pytest.approx(0, abs=1e-9)
    for story, hour in ((first, DELETE_1 - 1), (second, END - 1)):
        running = sum(
            event["cost_delta"]
            for event in story
            if _hour(datetime.fromisoformat(event["timestamp"])) <= hour
        )
        assert running == pytest.approx(cur_cost[hour], rel=1e-6)
        assert running > 0
    assert cur_cost[DELETE_1 - 1] != pytest.approx(cur_cost[END - 1], rel=0.01)


def test_ecs_cluster_name_can_be_reused(run: Callable[..., _Output]) -> None:
    """Clusters are free, so only ground truth and the world state can show them."""
    create = {"action": "create_ecs_clusters", "cluster_name": "again"}
    output = run(
        _config(
            [
                {"hour": 0, **create},
                {"hour": 1, "action": "delete_ecs_clusters"},
                {"hour": 2, **create},
            ]
        )
    )

    states = [e["new_state"] for e in output.events(_ARN.format("ecs") + "cluster/again")]
    assert states == ["provisioning", "active", "stopping", "terminated", "provisioning", "active"]


@pytest.mark.parametrize("granularity", ["hourly", "daily"])
def test_recurring_pattern_reuses_one_name_every_day(
    run: Callable[..., _Output], granularity: str
) -> None:
    pattern = {
        "name": "nightly",
        "schedule": "daily 02:00-05:00",
        "actions_on_start": [
            {"action": "create_s3_buckets", "bucket_name": "nightly", "storage_gb": 1000}
        ],
        "actions_on_end": [{"action": "delete_s3_buckets", "selector": "bucket_name=nightly"}],
    }
    # Eleven days, so lifetimes reach two digits.
    output = run(
        _config([], patterns=[pattern], hours=11 * 24),
        f"--cur-granularity={granularity}",
        f"--focus-granularity={granularity}",
    )

    per_day: dict[int, float] = defaultdict(float)
    for row in output.cur_rows("nightly"):
        per_day[_hour(row["line_item_usage_start_date"]) // 24] += row["line_item_unblended_cost"]
    assert sorted(per_day) == list(range(11))
    assert list(per_day.values()) == pytest.approx([per_day[0]] * 11)
    assert per_day[0] > 0
    terminated = [e for e in output.events("nightly") if e["new_state"] == "terminated"]
    assert len(terminated) == 11


def test_two_lifetimes_on_one_day_share_a_daily_row(run: Callable[..., _Output]) -> None:
    """A daily export groups by resource ID, so AWS writes one row for identical usage."""
    create = {"action": "create_s3_buckets", "bucket_name": "again", "storage_gb": 1000}
    config = _config(
        [
            {"hour": 1, **create},
            {"hour": 3, "action": "delete_s3_buckets"},
            {"hour": 6, **create},
        ]
    )
    hourly = run(config, name="hourly").cur_rows("again")
    daily = run(config, "--cur-granularity=daily", name="daily").cur_rows("again")

    assert len(daily) == 1
    assert daily[0]["line_item_unblended_cost"] == pytest.approx(
        sum(row["line_item_unblended_cost"] for row in hourly)
    )


def test_baseline_bucket_name_is_reused_in_another_account(run: Callable[..., _Output]) -> None:
    output = run(
        _config(
            [
                {"hour": 2, "action": "delete_s3_buckets", "selector": "bucket_name=shared"},
                {
                    "hour": 3,
                    "action": "create_s3_buckets",
                    "bucket_name": "shared",
                    "account_id": ACCOUNT_B,
                    "storage_gb": 10,
                },
            ],
            baseline={
                "resources": [
                    {
                        "service": "s3",
                        "bucket_name": "shared",
                        "account_id": ACCOUNT_A,
                        "storage_gb": 9000,
                    }
                ]
            },
        )
    )

    accounts = {
        _hour(row["line_item_usage_start_date"]): (
            row["line_item_usage_account_id"],
            row["product_region_code"],
        )
        for row in output.cur_rows("shared")
    }
    assert {accounts[0], accounts[1]} == {(ACCOUNT_A, "us-east-1")}
    assert {accounts[hour] for hour in range(4, END)} == {(ACCOUNT_B, "us-west-2")}


def test_anomaly_reuses_a_name_and_owns_only_its_own_lifetime(
    run: Callable[..., _Output],
) -> None:
    create = {"action": "create_s3_buckets", "bucket_name": "again"}
    output = run(
        _config(
            [
                {"hour": 1, **create, "storage_gb": 100_000},
                {"hour": 3, "action": "delete_s3_buckets"},
            ],
            hours=30,
            anomalies=[
                {
                    "name": "leak",
                    "day": 1,
                    "hour": 0,
                    "description": "bucket comes back",
                    "severity": "medium",
                    "events": [{**create, "storage_gb": 500}],
                }
            ],
        )
    )

    document = json.loads((output.root / "ground_truth/anomalies.json").read_text())
    entries = document["anomalies"] if isinstance(document, dict) else document
    observed = entries[0]["observed"]
    assert observed["status"] == "fired"
    assert observed["resource_ids"] == ["again"]
    hour_cost = sum(
        row["line_item_unblended_cost"]
        for row in output.cur_rows("again")
        if _hour(row["line_item_usage_start_date"]) == 29
    )
    assert observed["cost_delta_per_hour"] == pytest.approx(hour_cost)


def test_anomaly_reusing_its_own_name_lists_the_id_once(run: Callable[..., _Output]) -> None:
    create = {"action": "create_s3_buckets", "bucket_name": "again", "storage_gb": 500}
    output = run(
        _config(
            [],
            hours=30,
            anomalies=[
                {
                    "name": "flap",
                    "day": 0,
                    "hour": 1,
                    "description": "bucket flaps",
                    "severity": "low",
                    "events": [
                        {"hour": 1, **create},
                        {"hour": 2, "action": "delete_s3_buckets"},
                        {"hour": 3, **create},
                    ],
                }
            ],
        )
    )

    document = json.loads((output.root / "ground_truth/anomalies.json").read_text())
    entries = document["anomalies"] if isinstance(document, dict) else document
    assert entries[0]["observed"]["resource_ids"] == ["again"]


def test_savings_plan_covers_each_lifetime_with_its_own_usage(
    run: Callable[..., _Output],
) -> None:
    events = _cycle(
        "ecs_services",
        {"cluster_name": "web", "service_name": "again"},
        ({"desired_size": 2}, {"desired_size": 5}),
    )
    output = run(
        _config(
            events,
            commitments=[
                {
                    "type": "savings_plan",
                    "name": "sp",
                    "offering_type": "ComputeSavingsPlans",
                    "hourly_commitment": "5",
                    "payment_option": "No Upfront",
                    "term": "1yr",
                    "owner_account_id": ACCOUNT_A,
                    "discount_rate": "0.2",
                }
            ],
        )
    )

    aws_id = _ARN.format("ecs") + "service/web/again"
    covered: dict[int, float] = defaultdict(float)
    for row in output.cur_rows(aws_id):
        if row["line_item_line_item_type"] == "SavingsPlanCoveredUsage":
            hour = _hour(row["line_item_usage_start_date"])
            covered[hour] += row["line_item_usage_amount"]
            owner = dict(row["resource_tags"])["user_owner"]
            assert owner == ("first" if hour <= DELETE_1 else "second")
    assert covered[END - 1] == pytest.approx(covered[DELETE_1 - 1] * 5 / 2)
    names = {row["ResourceName"] for row in output.focus_rows(aws_id)}
    assert names == {"again"}


def _split_cost_run(run: Callable[..., _Output]) -> _Output:
    """Run a re-created EC2-launch ECS service on one split-cost host."""
    events = _cycle(
        "ecs_services",
        {"cluster_name": "web", "service_name": "again", "launch_type": "EC2"},
        ({}, {}),
    )
    host = {"service": "ec2", "instance_type": "m5.xlarge", "tags": {"ecs-cluster": "web"}}
    return run(_config(events, baseline={"resources": [host]}), "--split-cost-allocation")


def test_split_cost_tasks_are_not_shared_between_lifetimes(run: Callable[..., _Output]) -> None:
    output = _split_cost_run(run)

    tasks: dict[bool, set[str]] = {True: set(), False: set()}
    for row in output.cur:
        if row["split_line_item_parent_resource_id"]:
            before_delete = _hour(row["line_item_usage_start_date"]) <= DELETE_1
            tasks[before_delete].add(row["line_item_resource_id"])
    assert tasks[True]
    assert tasks[False]
    assert not tasks[True] & tasks[False]


def test_focus_split_tasks_are_not_shared_between_lifetimes(run: Callable[..., _Output]) -> None:
    """The FOCUS split names the same tasks as CUR 2.0, so none outlives its service."""
    output = _split_cost_run(run)

    split = [row for row in output.focus if row["AllocatedResourceId"]]
    tasks: dict[bool, set[str]] = {True: set(), False: set()}
    for row in split:
        tasks[_hour(row["ChargePeriodStart"]) <= DELETE_1].add(row["AllocatedResourceId"])
    assert tasks[True]
    assert tasks[False]
    assert not tasks[True] & tasks[False]
    assert tasks[True] | tasks[False] == {
        row["line_item_resource_id"]
        for row in output.cur
        if row["split_line_item_parent_resource_id"]
    }


def test_extended_support_is_recorded_per_lifetime(run: Callable[..., _Output]) -> None:
    variants = (
        {"kubernetes_version": "1.29", "extended_support": True},
        {"kubernetes_version": "1.30", "extended_support": True},
    )
    output = run(_config(_cycle("eks_clusters", {"cluster_name": "again"}, variants)))

    aws_id = _ARN.format("eks") + "cluster/again"
    records = output.events(aws_id, "extended_support")
    assert [record["engine_version"] for record in records] == ["1.29", "1.30"]
    billed = [
        row for row in output.cur_rows(aws_id) if "extendedSupport" in row["line_item_usage_type"]
    ]
    for record, owner_hours in zip(
        records, (range(DELETE_1 + 1), range(CREATE_2, END)), strict=True
    ):
        rows = [r for r in billed if _hour(r["line_item_usage_start_date"]) in owner_hours]
        assert rows
        assert record["hours"] == len(rows)
        assert record["cost"] == pytest.approx(sum(r["line_item_unblended_cost"] for r in rows))


def test_tag_truth_describes_each_lifetime(run: Callable[..., _Output]) -> None:
    events = _cycle("s3_buckets", {"bucket_name": "again"}, ({}, {}))
    events.insert(0, {"hour": 0, "action": "create_s3_buckets", "bucket_name": "again-not"})
    output = run(_config(events, tagging_policy={"required_tags": ["owner"]}))

    document = json.loads((output.root / "ground_truth/tag_truth.json").read_text())
    entries = [r for r in document["resources"] if r["resource_type"] == "s3"]
    assert [(e["resource_id"], e["canonical_tags"].get("owner")) for e in entries] == [
        ("again", "first"),
        ("again", "second"),
        ("again-not", None),
    ]
    assert [e.get("created_at") for e in entries] == [
        (START + timedelta(hours=CREATE_1)).isoformat().replace("+00:00", "Z"),
        (START + timedelta(hours=CREATE_2)).isoformat().replace("+00:00", "Z"),
        None,
    ]


def test_runs_that_reuse_names_are_deterministic(run: Callable[..., _Output]) -> None:
    events = [
        *_cycle("s3_buckets", {"bucket_name": "a"}, ({"storage_gb": 5}, {"storage_gb": 9})),
        *_cycle("sqs_queues", {"queue_name": "b"}, ({}, {}))[1:],
    ]
    config = _config(sorted(events, key=lambda e: e["hour"]), demand={"enabled": True})

    first, second = run(config, name="one").files(), run(config, name="two").files()

    assert first == second
    assert any(name.startswith("focus/") for name in first)


# --- Creating a name that is still in use ---------------------------------------------


def test_delete_that_missed_the_resource_stops_the_run_with_a_clear_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Which resources a tag selector picks is only known during the run."""
    create = {"action": "create_s3_buckets", "bucket_name": "again", "tags": {"env": "prod"}}
    scenario = tmp_path / "scenario.yaml"
    config = _config(
        [
            {"hour": 0, **create},
            {"hour": 1, "action": "delete_s3_buckets", "selector": "tag:env=test"},
            {"hour": 2, **create},
        ]
    )
    scenario.write_text(yaml.safe_dump(config), encoding="utf-8")

    assert cli.main(["run", f"--scenario={scenario}", f"--output={tmp_path / 'out'}"]) == 1

    error = capsys.readouterr().err
    assert "scripted event at hour 2 (action=create_s3_buckets)" in error
    assert "again already exists (state: active)" in error
    assert "Traceback" not in error


def test_name_is_not_free_while_the_resource_is_still_deleting(tmp_path: Path) -> None:
    create = {"action": "create_s3_buckets", "bucket_name": "again"}
    config = _config(
        [
            {"hour": 0, **create},
            {"hour": 2, "action": "delete_s3_buckets"},
            {"hour": 2, **create},
        ]
    )
    # Building the config directly skips the load-time check, which rejects this one.
    director = FluxDirector(ScenarioConfig.model_validate(config), output_dir=tmp_path)

    with pytest.raises(ResourceExistsError, match=r"again already exists \(state: DELETING\)"):
        director.run()


# --- Identity and delayed transitions, driven through the director --------------------


def _director(tmp_path: Path) -> FluxDirector:
    return FluxDirector(ScenarioConfig.model_validate(_config([])), output_dir=tmp_path)


def _service(director: FluxDirector, desired_count: int) -> ECSServiceResource:
    resource_id = director.create_ecs_service(
        cluster_name="web",
        service_name="again",
        task_definition="app:1",
        desired_count=desired_count,
        launch_type="FARGATE",
        cpu="256",
        memory="512",
        account_id=ACCOUNT_A,
        region="us-east-1",
    )
    resource = director.world.get_resource(resource_id)
    assert isinstance(resource, ECSServiceResource)
    return resource


def test_a_timer_from_the_old_service_does_not_touch_the_new_one(tmp_path: Path) -> None:
    """The old scale-up timer fires after the new service exists but before its tasks do."""
    director = _director(tmp_path)
    delays = {(10, 30): 10}
    director.world.random.randint = lambda low, high: delays[(low, high)]  # type: ignore[method-assign]

    old = _service(director, 1)
    director.env.run(until=100)
    director.update_ecs_service(old.id, desired_count=4)  # starts tasks at t=120
    director.delete_ecs_service(old.id)  # terminated at t=110
    director.env.run(until=115)
    new = _service(director, 7)  # starts tasks at t=125
    director.env.run(until=122)

    assert new.id != old.id
    assert new.aws_id == old.aws_id == old.id
    assert (old.state, old.running_count) == (ResourceState.TERMINATED, 0)
    assert (new.running_count, new.pending_count) == (0, 7)

    director.env.run(until=130)
    assert (new.running_count, new.pending_count) == (7, 0)
    assert old.running_count == 0


@pytest.mark.parametrize(
    ("create", "kwargs"),
    [
        ("create_function", {"function_name": "again"}),
        ("create_rds_instance", {"db_instance_identifier": "again"}),
        ("create_elasticache_cluster", {"cluster_id": "again"}),
        ("create_redshift_cluster", {"cluster_identifier": "again"}),
    ],
)
def test_direct_callers_can_reuse_other_name_based_ids(
    tmp_path: Path, create: str, kwargs: dict[str, Any]
) -> None:
    """Scenarios cannot name these, but their IDs are built from a name too."""
    director = _director(tmp_path)
    extra = {
        "create_function": {"runtime": "python3.12", "memory_mb": 128, "timeout_seconds": 3},
        "create_rds_instance": {"db_instance_class": "db.t3.micro", "engine": "mysql"},
        "create_elasticache_cluster": {"engine": "redis", "node_type": "cache.t3.micro"},
        "create_redshift_cluster": {"node_type": "ra3.xlplus", "number_of_nodes": 2},
    }[create]
    call = getattr(director, create)
    args = {**kwargs, **extra, "account_id": ACCOUNT_A, "region": "us-east-1"}

    first = director.world.get_resource(call(**args))
    assert first is not None
    with pytest.raises(ResourceExistsError):
        call(**args)
    director.env.run(until=3600)
    director.world.update_resource_state(first.id, ResourceState.TERMINATED, START)
    second = director.world.get_resource(call(**args))
    director.env.run(until=7200)

    assert second is not None
    assert second is not first
    assert second.aws_id == first.aws_id
    assert second.state in (ResourceState.ACTIVE, ResourceState.RUNNING)
    assert first.state == ResourceState.TERMINATED


def _bucket(state: ResourceState = ResourceState.ACTIVE) -> S3BucketResource:
    return S3BucketResource(
        id="again",
        account_id=ACCOUNT_A,
        region="us-east-1",
        state=state,
        created_at=START,
        bucket_name="again",
        bucket_arn="arn:aws:s3:::again",
    )


def test_ledger_keeps_lifetimes_apart_and_reports_the_aws_id(tmp_path: Path) -> None:
    world = _director(tmp_path).world
    ledger = IntervalLedger()
    first, second = _bucket(), _bucket()
    world.add_resource(first)
    ledger.record_change(first, START)
    world.update_resource_state(first.id, ResourceState.TERMINATED, START)
    ledger.record_change(first, START + timedelta(hours=1))
    world.add_resource(second)
    ledger.record_change(second, START + timedelta(hours=2))
    ledger.close_all(START + timedelta(hours=3))

    def spans(intervals: list[BillingInterval]) -> list[tuple[str, int, int]]:
        return [(i.resource_id, i.lifetime, _hour(i.start_time)) for i in intervals]

    assert spans(ledger.get_intervals(first.id)) == [(first.id, 1, 0), (first.id, 1, 1)]
    assert spans(ledger.get_intervals(second.id)) == [(first.id, 2, 2)]


def test_lifetime_ids_round_trip() -> None:
    assert lifetime_id("arn:aws:s3:::b", 1) == "arn:aws:s3:::b"
    ids = [lifetime_id("arn:aws:s3:::b", n) for n in range(1, 13)]
    assert len(set(ids)) == 12
    assert [split_lifetime_id(i) for i in ids] == [("arn:aws:s3:::b", n) for n in range(1, 13)]
    # Real names may contain '#', as log group names do on AWS.
    assert split_lifetime_id("arn:aws:logs:r:a:log-group:x#2") == (
        "arn:aws:logs:r:a:log-group:x#2",
        1,
    )
    assert re.fullmatch(r"arn:aws:s3:::b\x1f#2", ids[1])
