"""Creating a fixed resource name that is certain to be in use fails at load (#126).

A create action with an explicit name builds the resource ID from that name, so
creating it while the first resource exists stops the run. A delete frees the name
(#138; ``test_name_reuse.py`` covers what such runs produce), so only creates with no
delete between them that could have worked are rejected. These tests cover the load-time
rejection, the cases that must still load, and proof that bypassing the check lets the
run fail.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from curgen import cli
from curgen.director import FluxDirector
from curgen.scenario import ScenarioConfig, ScenarioValidationError, load_scenario
from curgen.world import ResourceExistsError

ACCOUNT_A = "123456789012"
ACCOUNT_B = "210987654321"


def _scenario(
    *,
    events: list[dict[str, Any]] | None = None,
    patterns: list[dict[str, Any]] | None = None,
    baseline: list[dict[str, Any]] | None = None,
    hours: int = 48,
    accounts: list[dict[str, Any]] | None = None,
    start_date: str = "2024-01-15T00:00:00Z",
) -> dict[str, Any]:
    scenario: dict[str, Any] = {
        "company": "TestCo",
        "seed": 42,
        "simulation": {
            "start_date": start_date,
            "duration_hours": hours,
            "accounts": accounts or [{"id": ACCOUNT_A, "name": "A", "regions": ["us-east-1"]}],
        },
        "demand": {"enabled": False},
        "scripted_events": events or [],
        "patterns": patterns or [],
    }
    if baseline is not None:
        scenario["baseline"] = {"resources": baseline}
    return scenario


def _write(tmp_path: Path, scenario: dict[str, Any], name: str = "scenario.yaml") -> Path:
    path = tmp_path / name
    path.write_text(yaml.safe_dump(scenario), encoding="utf-8")
    return path


def _load_error(tmp_path: Path, scenario: dict[str, Any]) -> ScenarioValidationError:
    path = _write(tmp_path, scenario)
    with pytest.raises(ScenarioValidationError) as exc_info:
        load_scenario(str(path))
    return exc_info.value


_RECURRING_CASES = [
    pytest.param(
        "create_s3_buckets",
        {"bucket_name": "fixed-bucket"},
        "bucket_name",
        "fixed-bucket",
        "delete_s3_buckets",
        [],
        id="s3",
    ),
    pytest.param(
        "create_sqs_queues",
        {"queue_name": "fixed-queue"},
        "queue_name",
        "fixed-queue",
        "delete_sqs_queues",
        [],
        id="sqs",
    ),
    pytest.param(
        "create_sns_topics",
        {"topic_name": "fixed-topic"},
        "topic_name",
        "fixed-topic",
        "delete_sns_topics",
        [],
        id="sns",
    ),
    pytest.param(
        "create_log_groups",
        {"log_group_name": "/fixed/logs"},
        "log_group_name",
        "/fixed/logs",
        "delete_log_groups",
        [],
        id="log-group",
    ),
    pytest.param(
        "create_cloudwatch_metrics",
        {"metric_namespace": "fixed-metrics"},
        "metric_namespace",
        "fixed-metrics",
        "delete_cloudwatch_metrics",
        [],
        id="cloudwatch-metrics",
    ),
    pytest.param(
        "create_cloudwatch_alarms",
        {"alarm_name": "fixed-alarms"},
        "alarm_name",
        "fixed-alarms",
        "delete_cloudwatch_alarms",
        [],
        id="cloudwatch-alarms",
    ),
    pytest.param(
        "create_cloudwatch_dashboards",
        {"dashboard_name": "fixed-dashboards"},
        "dashboard_name",
        "fixed-dashboards",
        "delete_cloudwatch_dashboards",
        [],
        id="cloudwatch-dashboards",
    ),
    pytest.param(
        "create_eks_clusters",
        {"cluster_name": "fixed-eks"},
        "cluster_name",
        "fixed-eks",
        "delete_eks_clusters",
        [],
        id="eks-cluster",
    ),
    pytest.param(
        "create_opensearch_domains",
        {"domain_name": "fixed-domain"},
        "domain_name",
        "fixed-domain",
        "delete_opensearch_domains",
        [],
        id="opensearch",
    ),
    pytest.param(
        "create_ecs_clusters",
        {"cluster_name": "fixed-ecs-cluster"},
        "cluster_name",
        "fixed-ecs-cluster",
        "delete_ecs_clusters",
        [],
        id="ecs-cluster",
    ),
    pytest.param(
        "create_ecs_services",
        {"cluster_name": "base-cluster", "service_name": "fixed-service"},
        "service_name",
        "fixed-service",
        "delete_ecs_services",
        [{"hour": 0, "action": "create_ecs_clusters", "cluster_name": "base-cluster"}],
        id="ecs-service",
    ),
    pytest.param(
        "create_bedrock_endpoints",
        {"endpoint_name": "fixed-endpoint"},
        "endpoint_name",
        "fixed-endpoint",
        "delete_bedrock_endpoints",
        [],
        id="bedrock",
    ),
    pytest.param(
        "create_sagemaker_endpoints",
        {"endpoint_name": "fixed-model"},
        "endpoint_name",
        "fixed-model",
        "delete_sagemaker_endpoints",
        [],
        id="sagemaker-endpoint",
    ),
    pytest.param(
        "create_athena_workgroups",
        {"workgroup_name": "fixed-workgroup"},
        "workgroup_name",
        "fixed-workgroup",
        "delete_athena_workgroups",
        [],
        id="athena-workgroup",
    ),
    pytest.param(
        "create_athena_capacity_reservations",
        {"reservation_name": "fixed-capacity"},
        "reservation_name",
        "fixed-capacity",
        "delete_athena_capacity_reservations",
        [],
        id="athena-capacity",
    ),
    pytest.param(
        "create_glue_jobs",
        {"job_name": "fixed-job"},
        "job_name",
        "fixed-job",
        "delete_glue_jobs",
        [],
        id="glue-job",
    ),
    pytest.param(
        "create_glue_crawlers",
        {"crawler_name": "fixed-crawler"},
        "crawler_name",
        "fixed-crawler",
        "delete_glue_crawlers",
        [],
        id="glue-crawler",
    ),
]


@pytest.mark.parametrize(
    ("action", "name_fields", "name_field", "name", "delete_action", "extra_events"),
    _RECURRING_CASES,
)
def test_recurring_pattern_with_fixed_name_is_rejected(
    tmp_path: Path,
    action: str,
    name_fields: dict[str, Any],
    name_field: str,
    name: str,
    delete_action: str,
    extra_events: list[dict[str, Any]],
) -> None:
    """A daily pattern creating a fixed name it never deletes is one load error."""
    pattern = {
        "name": "recur",
        "schedule": "daily 00:00",
        "actions_on_start": [{"action": action, **name_fields, "tags": {"test": "recur"}}],
    }
    error = _load_error(tmp_path, _scenario(events=extra_events, patterns=[pattern]))

    assert len(error.errors) == 1
    message = error.errors[0]
    assert f"{action} (pattern 'recur') at hour 24" in message
    assert f"reuses {name_field} {name!r}" in message
    assert "already created at hour 0 (pattern 'recur')" in message
    assert f"no {delete_action} event that could remove it" in message
    assert f"leave {name_field} out" in message


@pytest.mark.parametrize("selector", ["tag:test=recur", "name", None])
@pytest.mark.parametrize(
    ("action", "name_fields", "name_field", "name", "delete_action", "extra_events"),
    _RECURRING_CASES,
)
def test_recurring_pattern_that_deletes_its_fixed_name_is_allowed(
    tmp_path: Path,
    action: str,
    name_fields: dict[str, Any],
    name_field: str,
    name: str,
    delete_action: str,
    extra_events: list[dict[str, Any]],
    selector: str | None,
) -> None:
    delete = {"action": delete_action}
    if selector is not None:
        delete["selector"] = f"{name_field}={name}" if selector == "name" else selector
    pattern = {
        "name": "recur",
        "schedule": "daily 00:00-01:00",
        "actions_on_start": [{"action": action, **name_fields, "tags": {"test": "recur"}}],
        "actions_on_end": [delete],
    }
    path = _write(tmp_path, _scenario(events=extra_events, patterns=[pattern]))
    director = FluxDirector(scenario=load_scenario(str(path)), output_dir=tmp_path / "out")

    director.run()

    created = [r for r in director.world.resources.values() if getattr(r, name_field, "") == name]
    assert [r.lifetime for r in created] == [1, 2]
    assert len({r.aws_id for r in created}) == 1


def test_two_scripted_events_with_same_fixed_name_are_rejected(tmp_path: Path) -> None:
    error = _load_error(
        tmp_path,
        _scenario(
            events=[
                {"hour": 0, "action": "create_s3_buckets", "bucket_name": "dup"},
                {"hour": 1, "action": "create_s3_buckets", "bucket_name": "dup"},
            ]
        ),
    )

    assert len(error.errors) == 1
    message = error.errors[0]
    assert "create_s3_buckets at hour 1" in message
    assert "bucket_name 'dup' (dup)" in message
    assert "already created at hour 0." in message
    assert "pattern" not in message


def test_baseline_bucket_clashing_with_create_is_rejected(tmp_path: Path) -> None:
    error = _load_error(
        tmp_path,
        _scenario(
            baseline=[{"service": "s3", "bucket_name": "shared-bucket"}],
            events=[{"hour": 2, "action": "create_s3_buckets", "bucket_name": "shared-bucket"}],
        ),
    )

    assert len(error.errors) == 1
    message = error.errors[0]
    assert "create_s3_buckets at hour 2" in message
    assert "bucket_name 'shared-bucket'" in message
    assert "already created before hour 0 by baseline.resources[0]" in message


def test_two_baseline_buckets_with_same_name_are_rejected(tmp_path: Path) -> None:
    error = _load_error(
        tmp_path,
        _scenario(
            baseline=[
                {"service": "s3", "bucket_name": "same-bucket"},
                {"service": "s3", "bucket_name": "same-bucket"},
            ]
        ),
    )

    assert len(error.errors) == 1
    assert "baseline.resources[1]" in error.errors[0]
    assert "baseline.resources[0]" in error.errors[0]


_CREATE = {"action": "create_s3_buckets", "bucket_name": "cycle", "tags": {"test": "cycle"}}
_DELETE = {"action": "delete_s3_buckets", "selector": "bucket_name=cycle"}


@pytest.mark.parametrize(
    "events",
    [
        pytest.param([(0, _CREATE), (1, _DELETE), (2, _CREATE)], id="by-name"),
        pytest.param(
            [(0, _CREATE), (1, {**_DELETE, "selector": "tag:test=cycle"}), (2, _CREATE)],
            id="by-tag",
        ),
        pytest.param(
            # The tag may have been added during the run, so this cannot be ruled out.
            [(0, _CREATE), (1, {**_DELETE, "selector": "tag:test=other"}), (2, _CREATE)],
            id="by-tag-the-create-does-not-set",
        ),
        pytest.param(
            [(0, _CREATE), (1, {"action": "delete_s3_buckets"}), (2, _CREATE)], id="no-selector"
        ),
        pytest.param(
            [(0, _CREATE), (1, _DELETE), (2, _CREATE), (3, _DELETE), (4, _CREATE)],
            id="three-lifetimes",
        ),
    ],
)
def test_name_that_a_delete_may_have_freed_is_allowed(
    tmp_path: Path, events: list[tuple[int, dict[str, Any]]]
) -> None:
    path = _write(tmp_path, _scenario(events=[{"hour": h, **event} for h, event in events]))

    assert len(load_scenario(str(path)).scripted_events) == len(events)


@pytest.mark.parametrize(
    ("events", "first_hour", "second_hour"),
    [
        pytest.param([(0, _CREATE), (0, _DELETE), (2, _CREATE)], 0, 2, id="still-creating"),
        pytest.param([(0, _CREATE), (2, _DELETE), (2, _CREATE)], 0, 2, id="still-deleting"),
        pytest.param([(0, _CREATE), (2, _CREATE), (3, _DELETE)], 0, 2, id="deleted-later"),
        pytest.param(
            [(0, _CREATE), (1, {**_DELETE, "selector": "bucket_name=other"}), (2, _CREATE)],
            0,
            2,
            id="other-name",
        ),
        pytest.param(
            [
                (0, _CREATE),
                (1, {**_DELETE, "selector": "tag:test=cycle, bucket_name=other"}),
                (2, _CREATE),
            ],
            0,
            2,
            id="other-name-in-compound-selector",
        ),
        pytest.param(
            [(0, _CREATE), (1, {"action": "delete_sqs_queues"}), (2, _CREATE)],
            0,
            2,
            id="other-type",
        ),
        pytest.param(
            [(0, _CREATE), (1, _DELETE), (2, _CREATE), (3, _CREATE)], 2, 3, id="third-create"
        ),
    ],
)
def test_name_that_no_delete_can_have_freed_is_rejected(
    tmp_path: Path,
    events: list[tuple[int, dict[str, Any]]],
    first_hour: int,
    second_hour: int,
) -> None:
    raw = _scenario(events=[{"hour": h, **event} for h, event in events])
    error = _load_error(tmp_path, raw)

    assert len(error.errors) == 1
    assert f"create_s3_buckets at hour {second_hour} reuses" in error.errors[0]
    assert f"already created at hour {first_hour}." in error.errors[0]
    # Every rejected scenario really does fail when run.
    director = FluxDirector(ScenarioConfig.model_validate(raw), output_dir=tmp_path / "out")
    with pytest.raises(ResourceExistsError, match=f"at hour {second_hour} "):
        director.run()


@pytest.mark.parametrize(
    ("delete_hour", "create_hour", "allowed"), [(0, 1, True), (1, 1, False), (None, 1, False)]
)
def test_baseline_bucket_name_is_free_only_after_a_delete(
    tmp_path: Path, delete_hour: int | None, create_hour: int, allowed: bool
) -> None:
    """A baseline bucket is active from the start, so hour 0 can already delete it."""
    events = [] if delete_hour is None else [{"hour": delete_hour, **_DELETE}]
    raw = _scenario(
        baseline=[{"service": "s3", "bucket_name": "cycle"}],
        events=[*events, {"hour": create_hour, **_CREATE}],
        hours=4,
    )
    if not allowed:
        assert len(_load_error(tmp_path, raw).errors) == 1
        return
    config = load_scenario(str(_write(tmp_path, raw)))
    FluxDirector(scenario=config, output_dir=tmp_path / "out").run()


def test_fifo_topic_is_matched_by_the_name_it_gets(tmp_path: Path) -> None:
    """The ``.fifo`` suffix is added to the topic, so selectors see it too."""
    create = {"action": "create_sns_topics", "topic_name": "alerts", "fifo_topic": True}

    def events(selector: str) -> list[dict[str, Any]]:
        delete = {"action": "delete_sns_topics", "selector": selector}
        return [{"hour": 0, **create}, {"hour": 1, **delete}, {"hour": 2, **create}]

    load_scenario(str(_write(tmp_path, _scenario(events=events("topic_name=alerts.fifo")))))
    assert _load_error(tmp_path, _scenario(events=events("topic_name=alerts")))


@pytest.mark.parametrize(
    "create",
    [
        {"action": "create_s3_buckets"},
        {"action": "create_sqs_queues"},
        {"action": "create_sns_topics"},
        {"action": "create_log_groups"},
    ],
    ids=["s3", "sqs", "sns", "log-group"],
)
def test_unnamed_recurring_creates_are_allowed(tmp_path: Path, create: dict[str, Any]) -> None:
    pattern = {
        "name": "unnamed",
        "schedule": "daily 00:00",
        "actions_on_start": [create],
    }
    path = _write(tmp_path, _scenario(patterns=[pattern]))
    config = load_scenario(str(path))

    assert len(config.scripted_events) == 2


def test_count_above_one_recurring_create_is_allowed(tmp_path: Path) -> None:
    pattern = {
        "name": "batch",
        "schedule": "daily 00:00",
        "actions_on_start": [{"action": "create_s3_buckets", "count": 2, "bucket_name": "batch"}],
    }
    path = _write(tmp_path, _scenario(patterns=[pattern]))
    config = load_scenario(str(path))
    director = FluxDirector(scenario=config, output_dir=tmp_path / "out")

    director.run()

    assert len(director.world.resources) == 4


def test_pattern_firing_only_once_with_fixed_name_is_allowed(tmp_path: Path) -> None:
    pattern = {
        "name": "once",
        "schedule": "daily 00:00",
        "actions_on_start": [{"action": "create_s3_buckets", "bucket_name": "once"}],
    }
    path = _write(tmp_path, _scenario(patterns=[pattern], hours=24))
    config = load_scenario(str(path))

    assert len(config.scripted_events) == 1


@pytest.mark.parametrize(
    "create",
    [
        {"action": "create_sqs_queues", "queue_name": "shared"},
        {"action": "create_sns_topics", "topic_name": "shared"},
        {"action": "create_log_groups", "log_group_name": "/shared"},
        {"action": "create_eks_clusters", "cluster_name": "shared"},
        {"action": "create_opensearch_domains", "domain_name": "shared"},
        {"action": "create_ecs_clusters", "cluster_name": "shared"},
        {"action": "create_bedrock_endpoints", "endpoint_name": "shared"},
        {"action": "create_sagemaker_endpoints", "endpoint_name": "shared"},
        {"action": "create_sagemaker_notebooks", "notebook_name": "shared"},
    ],
    ids=[
        "sqs",
        "sns",
        "log-group",
        "eks-cluster",
        "opensearch",
        "ecs-cluster",
        "bedrock",
        "sagemaker-endpoint",
        "sagemaker-notebook",
    ],
)
def test_same_name_in_different_accounts_is_allowed(tmp_path: Path, create: dict[str, Any]) -> None:
    accounts = [
        {"id": ACCOUNT_A, "name": "A", "regions": ["us-east-1"]},
        {"id": ACCOUNT_B, "name": "B", "regions": ["us-west-2"]},
    ]
    path = _write(
        tmp_path,
        _scenario(
            accounts=accounts,
            events=[
                {"hour": 0, **create, "account_id": ACCOUNT_A},
                {"hour": 1, **create, "account_id": ACCOUNT_B},
            ],
        ),
    )
    config = load_scenario(str(path))

    assert len(config.scripted_events) == 2


def test_s3_bucket_name_collides_across_accounts(tmp_path: Path) -> None:
    accounts = [
        {"id": ACCOUNT_A, "name": "A", "regions": ["us-east-1"]},
        {"id": ACCOUNT_B, "name": "B", "regions": ["us-west-2"]},
    ]
    error = _load_error(
        tmp_path,
        _scenario(
            accounts=accounts,
            events=[
                {
                    "hour": 0,
                    "action": "create_s3_buckets",
                    "bucket_name": "global-bucket",
                    "account_id": ACCOUNT_A,
                },
                {
                    "hour": 1,
                    "action": "create_s3_buckets",
                    "bucket_name": "global-bucket",
                    "account_id": ACCOUNT_B,
                },
            ],
        ),
    )

    assert len(error.errors) == 1
    assert "bucket_name 'global-bucket' (global-bucket)" in error.errors[0]


@pytest.mark.parametrize(
    "create",
    [
        {"action": "create_functions"},
        {"action": "create_tables"},
        {"action": "create_rds_instances"},
        {"action": "create_secrets", "secret_name": "fixed-secret"},
        {"action": "create_api_gateways", "api_name": "fixed-api"},
    ],
    ids=["lambda", "dynamodb", "rds", "secrets", "api-gateway"],
)
def test_services_with_generated_ids_are_allowed(tmp_path: Path, create: dict[str, Any]) -> None:
    pattern = {
        "name": "generated",
        "schedule": "daily 00:00",
        "actions_on_start": [create],
    }
    path = _write(tmp_path, _scenario(patterns=[pattern]))
    config = load_scenario(str(path))

    assert len(config.scripted_events) == 2


def test_sns_fifo_normalisation_collides_with_literal_fifo_name(tmp_path: Path) -> None:
    error = _load_error(
        tmp_path,
        _scenario(
            events=[
                {
                    "hour": 0,
                    "action": "create_sns_topics",
                    "topic_name": "alerts",
                    "fifo_topic": True,
                },
                {
                    "hour": 1,
                    "action": "create_sns_topics",
                    "topic_name": "alerts.fifo",
                    "fifo_topic": False,
                },
            ]
        ),
    )

    assert len(error.errors) == 1
    assert "arn:aws:sns:us-east-1:123456789012:alerts.fifo" in error.errors[0]


def test_ecs_service_naming_no_cluster_is_skipped(tmp_path: Path) -> None:
    """Which cluster it joins, if any, is only known during the run."""
    pattern = {
        "name": "no-cluster",
        "schedule": "daily 00:00",
        "actions_on_start": [{"action": "create_ecs_services", "service_name": "svc"}],
    }
    config = load_scenario(str(_write(tmp_path, _scenario(patterns=[pattern]))))

    assert len(config.scripted_events) == 2


@pytest.mark.parametrize(
    "events",
    [
        pytest.param([], id="missing-cluster"),
        pytest.param(
            [
                {"hour": 0, "action": "create_ecs_clusters", "cluster_name": "gone"},
                {"hour": 1, "action": "delete_ecs_clusters"},
            ],
            id="deleted-cluster",
        ),
    ],
)
def test_ecs_service_is_rejected_whether_or_not_its_cluster_exists(
    tmp_path: Path, events: list[dict[str, Any]]
) -> None:
    """The run creates a service for any named cluster, so the second one crashes."""
    pattern = {
        "name": "svc",
        "schedule": "daily 00:00",
        "actions_on_start": [
            {"action": "create_ecs_services", "cluster_name": "gone", "service_name": "svc"}
        ],
    }
    path = _write(tmp_path, _scenario(events=events, patterns=[pattern]))

    with pytest.raises(ScenarioValidationError) as exc_info:
        load_scenario(str(path))

    assert len(exc_info.value.errors) == 1
    assert "service/gone/svc" in exc_info.value.errors[0]


def test_named_eks_nodegroups_are_allowed_with_a_cluster(tmp_path: Path) -> None:
    """Node group ARNs add a random ID suffix, so a fixed name never collides."""
    pattern = {
        "name": "nodegroups",
        "schedule": "daily 00:00-01:00",
        "actions_on_start": [
            {
                "action": "create_eks_nodegroups",
                "cluster_name": "ng-cluster",
                "nodegroup_name": "fixed-nodegroup",
                "tags": {"test": "ng"},
            }
        ],
        "actions_on_end": [{"action": "delete_eks_nodegroups", "selector": "tag:test=ng"}],
    }
    path = _write(
        tmp_path,
        _scenario(
            events=[{"hour": 0, "action": "create_eks_clusters", "cluster_name": "ng-cluster"}],
            patterns=[pattern],
        ),
    )
    config = load_scenario(str(path))
    director = FluxDirector(scenario=config, output_dir=tmp_path / "out")

    director.run()

    nodegroups = [
        r for r in director.world.resources.values() if r.resource_type == "eks_nodegroup"
    ]
    assert len(nodegroups) == 2


def _scenario_with_anomaly(events: list[dict[str, Any]]) -> dict[str, Any]:
    scenario = _scenario(events=events)
    scenario["anomalies"] = [
        {
            "name": "leak",
            "day": 1,
            "hour": 0,
            "description": "test anomaly",
            "severity": "medium",
            "events": [{"action": "create_s3_buckets", "bucket_name": "anomaly-bucket"}],
        }
    ]
    return scenario


def test_anomaly_create_colliding_with_scripted_event_is_rejected(tmp_path: Path) -> None:
    error = _load_error(
        tmp_path,
        _scenario_with_anomaly(
            events=[{"hour": 0, "action": "create_s3_buckets", "bucket_name": "anomaly-bucket"}]
        ),
    )

    assert len(error.errors) == 1
    message = error.errors[0]
    assert "create_s3_buckets (anomaly 'leak') at hour 24" in message
    assert "already created at hour 0." in message


def test_duration_override_runs_the_collision_check(tmp_path: Path) -> None:
    pattern = {
        "name": "daily",
        "schedule": "daily 00:00",
        "actions_on_start": [{"action": "create_s3_buckets", "bucket_name": "overridden"}],
    }
    path = _write(tmp_path, _scenario(patterns=[pattern], hours=24))
    assert len(load_scenario(str(path)).scripted_events) == 1

    with pytest.raises(ScenarioValidationError) as exc_info:
        cli.apply_overrides(str(path), days=2, start=None)

    message = exc_info.value.errors[0]
    assert "at hour 24" in message
    assert "already created at hour 0" in message


def test_start_override_runs_the_collision_check(tmp_path: Path) -> None:
    pattern = {
        "name": "weekly",
        "schedule": "mondays 00:00",
        "actions_on_start": [{"action": "create_s3_buckets", "bucket_name": "weekly"}],
    }
    # Tuesday start: only the second Monday (hour 144) falls in 192 hours.
    path = _write(
        tmp_path,
        _scenario(patterns=[pattern], hours=192, start_date="2024-01-16T00:00:00Z"),
    )
    assert len(load_scenario(str(path)).scripted_events) == 1

    with pytest.raises(ScenarioValidationError) as exc_info:
        cli.apply_overrides(str(path), days=None, start="2024-01-15")

    message = exc_info.value.errors[0]
    assert "at hour 168" in message
    assert "already created at hour 0" in message


@pytest.mark.parametrize(
    ("events", "match"),
    [
        pytest.param(
            [
                {"hour": 0, "action": "create_s3_buckets", "bucket_name": "bypass"},
                {"hour": 1, "action": "create_s3_buckets", "bucket_name": "bypass"},
            ],
            r"Resource bypass already exists",
            id="s3",
        ),
        pytest.param(
            [
                {"hour": 0, "action": "create_sqs_queues", "queue_name": "bypass"},
                {"hour": 1, "action": "create_sqs_queues", "queue_name": "bypass"},
            ],
            r"Resource arn:aws:sqs:us-east-1:123456789012:bypass already exists",
            id="sqs",
        ),
        pytest.param(
            [
                {"hour": 0, "action": "create_ecs_clusters", "cluster_name": "bypass-cluster"},
                {
                    "hour": 0,
                    "action": "create_ecs_services",
                    "cluster_name": "bypass-cluster",
                    "service_name": "bypass-service",
                },
                {
                    "hour": 1,
                    "action": "create_ecs_services",
                    "cluster_name": "bypass-cluster",
                    "service_name": "bypass-service",
                },
            ],
            r"Resource arn:aws:ecs:us-east-1:123456789012:service/bypass-cluster/"
            r"bypass-service already exists",
            id="ecs-service",
        ),
        pytest.param(
            [
                {
                    "hour": hour,
                    "action": "create_ecs_services",
                    "cluster_name": "ghost",
                    "service_name": "bypass-service",
                }
                for hour in (0, 1)
            ],
            r"Resource arn:aws:ecs:us-east-1:123456789012:service/ghost/"
            r"bypass-service already exists",
            id="ecs-service-missing-cluster",
        ),
    ],
)
def test_bypassing_the_check_really_crashes_the_run(
    tmp_path: Path, events: list[dict[str, Any]], match: str
) -> None:
    """Constructing ScenarioConfig directly skips load_scenario's check."""
    scenario = ScenarioConfig.model_validate(_scenario(events=events, hours=2))
    director = FluxDirector(scenario=scenario, output_dir=tmp_path / "out")

    with pytest.raises(ValueError, match=match):
        director.run()
