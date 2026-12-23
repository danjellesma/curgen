"""SQS pricing, queue identity and the AWS limits on queue settings."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from curgen.models import SQSQueueResource
from tests.priced_run_helpers import billed, monthly, synthetic_pricing
from tests.service_helpers import ACCOUNT, REGION, make_director


@pytest.mark.parametrize(
    ("fifo", "usage_type", "rate"),
    [(False, "Requests-RBP", "0.0000004"), (True, "Requests-FIFO-RBP", "0.0000005")],
)
@pytest.mark.parametrize("requests", [0, 3_000_000])
def test_requests_bill_per_million(
    tmp_path: Path, fifo: bool, usage_type: str, rate: str, requests: int
) -> None:
    """FIFO and standard queues have their own rate and usage type."""
    prices = synthetic_pricing(
        tmp_path,
        "sqs",
        {"standard": {"requests_per_million": 0.4}, "fifo": {"requests_per_million": 0.5}},
    )
    assert billed(prices.price_sqs(fifo_queue=fifo, monthly_requests=requests)) == [
        (usage_type, "Requests", monthly(requests), Decimal(rate))
    ]


@pytest.fixture
def queue(tmp_path: Path) -> SQSQueueResource:
    """A queue created by the director with its default settings."""
    director = make_director(tmp_path)
    created = director.world.get_resource(director.create_sqs_queue("orders", ACCOUNT, REGION))
    assert isinstance(created, SQSQueueResource)
    return created


def test_queue_identity(queue: SQSQueueResource) -> None:
    """The ARN and URL both name the account, region and queue."""
    assert queue.id == f"arn:aws:sqs:{REGION}:{ACCOUNT}:orders"
    assert queue.queue_url == f"https://sqs.{REGION}.amazonaws.com/{ACCOUNT}/orders"


@pytest.mark.parametrize(
    ("field", "lowest", "highest"),
    [
        ("visibility_timeout_seconds", 0, 43_200),
        ("delay_seconds", 0, 900),
        ("message_retention_seconds", 60, 1_209_600),
        ("monthly_requests", 0, None),
    ],
)
def test_settings_stay_within_aws_limits(
    queue: SQSQueueResource, field: str, lowest: int, highest: int | None
) -> None:
    """Both ends of AWS's range are accepted and one past either end is not."""
    values = queue.model_dump()
    for allowed in (lowest, highest):
        if allowed is not None:
            SQSQueueResource.model_validate({**values, field: allowed})
    for refused in (lowest - 1, None if highest is None else highest + 1):
        if refused is not None:
            with pytest.raises(ValidationError, match=field):
                SQSQueueResource.model_validate({**values, field: refused})
