"""CloudWatch Logs: line item prices, retention changes and selectors.

The bill and ground truth over a lifecycle are in test_service_billing.py; refusals
shared by every service and attribute bounds are in test_service_guards.py.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from curgen.models import CloudWatchLogsResource
from curgen.pricing import PricingLoader
from curgen.selector import select_resources
from tests.service_helpers import (
    ACCOUNT,
    REGION,
    SECONDS_PER_HOUR,
    assert_line_items,
    make_director,
    rates,
)


def test_storage_and_ingestion_are_separate_line_items() -> None:
    """Each hour bills 1/730 of the stored GB-months and of the month's ingestion."""
    loader = PricingLoader()
    rate = rates(loader, "cloudwatchlogs")
    assert_line_items(
        loader.price_cloudwatchlogs(stored_gb=730, ingested_gb_per_month=73),
        [
            ("TimedStorage-ByteHrs", "GB-Mo", 1, rate["storage_per_gb_month"]),
            ("DataProcessing-Bytes", "GB", 0.1, rate["ingestion_per_gb"]),
        ],
    )


def test_an_empty_log_group_costs_nothing() -> None:
    """There is no charge for a log group that stores and ingests nothing."""
    assert PricingLoader().get_cloudwatchlogs_hourly_price(0, 0) == 0


@pytest.mark.parametrize("retention_days", [7, None])
def test_retention_update_keeps_the_tags(retention_days: int | None, tmp_path: Path) -> None:
    """The update is announced as a tag change but must not leave a marker tag in the bill."""
    director = make_director(tmp_path)
    group_id = director.create_log_group(
        "/app", ACCOUNT, REGION, tags={"team": "web"}, retention_days=30
    )
    director.env.run(until=SECONDS_PER_HOUR)

    assert director.update_log_group_retention(group_id, retention_days)

    group = director.world.get_resource(group_id)
    assert isinstance(group, CloudWatchLogsResource)
    assert group.retention_days == retention_days
    assert group.tags == {"team": "web"}


@pytest.mark.parametrize(
    ("selector", "expected"),
    [
        ("log_group_name=/app/a", ["/app/a"]),
        ("retention_days=30", ["/app/a"]),
        ("retention_days=none", ["/app/forever"]),
        ("logs_state=deleting", ["/app/a"]),
    ],
)
def test_selectors(selector: str, expected: list[str], tmp_path: Path) -> None:
    """ "none" selects log groups that never expire."""
    director = make_director(tmp_path)
    group_id = director.create_log_group("/app/a", ACCOUNT, REGION, retention_days=30)
    director.create_log_group("/app/forever", ACCOUNT, REGION)
    director.env.run(until=SECONDS_PER_HOUR)
    assert director.delete_log_group(group_id)

    selected = select_resources(director.world, selector, 10)
    assert [r.log_group_name for r in selected if isinstance(r, CloudWatchLogsResource)] == expected
