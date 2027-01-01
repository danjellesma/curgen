"""Batch creates with an explicit name suffix it per resource (issue #107).

A create event with ``count > 1`` and a fixed name used to build the same
name-bearing ARN for every resource and raise ``ValueError: Resource ...
already exists`` mid-run. Count 1 keeps the exact name; a batch treats the
name as a base and appends a seeded suffix per resource.
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from curgen.director import FluxDirector
from curgen.patterns import compile_patterns
from curgen.scenario import SchedulePattern
from tests.service_helpers import make_director

_CASES = [
    ("create_log_groups", "log_group_name", "/app/api", "cloudwatchlogs"),
    ("create_cloudwatch_metrics", "metric_namespace", "Shop/Api", "cloudwatch_metrics"),
    ("create_cloudwatch_alarms", "alarm_name", "errors", "cloudwatch_alarm"),
    ("create_cloudwatch_dashboards", "dashboard_name", "ops", "cloudwatch_dashboard"),
    ("create_s3_buckets", "bucket_name", "assets", "s3"),
    ("create_eks_clusters", "cluster_name", "prod", "eks_cluster"),
    ("create_sqs_queues", "queue_name", "orders", "sqs"),
    ("create_sns_topics", "topic_name", "alerts", "sns"),
    ("create_opensearch_domains", "domain_name", "search", "opensearch"),
    ("create_bedrock_endpoints", "endpoint_name", "rag", "bedrock"),
    ("create_sagemaker_endpoints", "endpoint_name", "rank", "sagemaker_endpoint"),
    ("create_sagemaker_notebooks", "notebook_name", "lab", "sagemaker_notebook"),
    ("create_athena_workgroups", "workgroup_name", "ad-hoc", "athena_workgroup"),
    (
        "create_athena_capacity_reservations",
        "reservation_name",
        "dashboards",
        "athena_capacity_reservation",
    ),
    ("create_glue_jobs", "job_name", "nightly", "glue_job"),
    ("create_glue_crawlers", "crawler_name", "lake", "glue_crawler"),
]

_ATTR = {
    "cloudwatchlogs": "log_group_name",
    "cloudwatch_metrics": "metric_namespace",
    "cloudwatch_alarm": "alarm_name",
    "cloudwatch_dashboard": "dashboard_name",
    "s3": "bucket_name",
    "eks_cluster": "cluster_name",
    "sqs": "queue_name",
    "sns": "topic_name",
    "opensearch": "domain_name",
    "bedrock": "endpoint_name",
    "sagemaker_endpoint": "endpoint_name",
    "sagemaker_notebook": "notebook_name",
    "athena_workgroup": "workgroup_name",
    "athena_capacity_reservation": "reservation_name",
    "glue_job": "job_name",
    "glue_crawler": "crawler_name",
}


def _run(tmp_path: Path, event: dict[str, Any]) -> FluxDirector:
    director = make_director(tmp_path, [event], hours=1)
    director.run()
    return director


def _names(director: FluxDirector, resource_type: str) -> list[str]:
    attr = _ATTR[resource_type]
    return [
        str(getattr(resource, attr))
        for resource in director.world.resources.values()
        if resource.resource_type == resource_type
    ]


@pytest.mark.parametrize(("action", "name_field", "base", "resource_type"), _CASES)
def test_count_three_suffixes_the_explicit_name(
    tmp_path: Path,
    action: str,
    name_field: str,
    base: str,
    resource_type: str,
) -> None:
    """A batch with an explicit name creates three distinct suffixed names."""
    director = _run(
        tmp_path,
        {"hour": 0, "action": action, "count": 3, name_field: base},
    )

    names = _names(director, resource_type)
    assert len(names) == 3
    assert len(set(names)) == 3
    pattern = re.compile(rf"^{re.escape(base)}-[0-9a-f]{{8}}$")
    assert all(pattern.match(name) for name in names), names


@pytest.mark.parametrize(("action", "name_field", "base", "resource_type"), _CASES)
@pytest.mark.parametrize("count", [None, 1])
def test_single_create_keeps_the_exact_name(
    tmp_path: Path,
    action: str,
    name_field: str,
    base: str,
    resource_type: str,
    count: int | None,
) -> None:
    """Count 1 (or omitted) uses the explicit name verbatim, unsuffixed."""
    event: dict[str, Any] = {"hour": 0, "action": action, name_field: base}
    if count is not None:
        event["count"] = count
    director = _run(tmp_path, event)

    assert _names(director, resource_type) == [base]


@pytest.mark.parametrize(
    ("action", "name_field", "fifo_field", "resource_type"),
    [
        ("create_sqs_queues", "queue_name", "fifo_queue", "sqs"),
        ("create_sns_topics", "topic_name", "fifo_topic", "sns"),
    ],
)
@pytest.mark.parametrize("base", ["orders", "orders.fifo"])
def test_fifo_batch_puts_the_suffix_before_fifo(
    tmp_path: Path,
    action: str,
    name_field: str,
    fifo_field: str,
    resource_type: str,
    base: str,
) -> None:
    """FIFO names in a batch stay valid: suffix first, then one .fifo tail."""
    director = _run(
        tmp_path,
        {
            "hour": 0,
            "action": action,
            "count": 3,
            name_field: base,
            fifo_field: True,
        },
    )

    names = _names(director, resource_type)
    assert len(names) == 3
    assert len(set(names)) == 3
    stem = base.removesuffix(".fifo")
    pattern = re.compile(rf"^{re.escape(stem)}-[0-9a-f]{{8}}\.fifo$")
    assert all(pattern.match(name) for name in names), names


@pytest.mark.parametrize(
    ("action", "name_field", "fifo_field", "resource_type"),
    [
        ("create_sqs_queues", "queue_name", "fifo_queue", "sqs"),
        ("create_sns_topics", "topic_name", "fifo_topic", "sns"),
    ],
)
def test_single_fifo_keeps_the_exact_name(
    tmp_path: Path,
    action: str,
    name_field: str,
    fifo_field: str,
    resource_type: str,
) -> None:
    """Count 1 with an explicit .fifo name leaves it unchanged."""
    director = _run(
        tmp_path,
        {
            "hour": 0,
            "action": action,
            "count": 1,
            name_field: "orders.fifo",
            fifo_field: True,
        },
    )

    assert _names(director, resource_type) == ["orders.fifo"]


def test_pattern_batch_is_suffixed_through_the_same_dispatch(tmp_path: Path) -> None:
    """Patterns compile to scripted events, so their batches are suffixed too."""
    pattern = SchedulePattern.model_validate(
        {
            "name": "batch",
            "schedule": "daily 00:00",
            "actions_on_start": [
                {"action": "create_s3_buckets", "count": 3, "bucket_name": "assets"}
            ],
        }
    )
    events = [
        event.model_dump(exclude_unset=True)
        for event in compile_patterns([pattern], datetime(2024, 1, 15), 1)
    ]
    director = make_director(tmp_path, events, hours=1)
    director.run()

    names = _names(director, "s3")
    assert len(names) == 3
    assert len(set(names)) == 3
    regex = re.compile(r"^assets-[0-9a-f]{8}$")
    assert all(regex.match(name) for name in names), names
