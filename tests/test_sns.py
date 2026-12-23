"""SNS pricing, FIFO topic naming and model bounds."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from curgen.models import SNSTopicResource
from tests.priced_run_helpers import billed, monthly, synthetic_pricing
from tests.service_helpers import ACCOUNT, REGION, make_director


@pytest.mark.parametrize(
    ("fifo", "usage_type", "rate"),
    [(False, "Requests-Tier1", "0.0000005"), (True, "F-Request-Tier1", "0.0000003")],
)
@pytest.mark.parametrize("notifications", [0, 3_000_000])
def test_publishes_bill_per_million(
    tmp_path: Path, fifo: bool, usage_type: str, rate: str, notifications: int
) -> None:
    """FIFO and standard topics have their own rate and usage type."""
    prices = synthetic_pricing(
        tmp_path, "sns", {"publish": {"standard_per_million": 0.5, "fifo_per_million": 0.3}}
    )
    assert billed(prices.price_sns(notifications, fifo_topic=fifo)) == [
        (usage_type, "Requests", monthly(notifications), Decimal(rate))
    ]


@pytest.mark.parametrize(
    ("name", "fifo", "expected"),
    [("alerts", False, "alerts"), ("alerts", True, "alerts.fifo"), ("a.fifo", True, "a.fifo")],
)
def test_fifo_topics_end_in_fifo_once(tmp_path: Path, name: str, fifo: bool, expected: str) -> None:
    """AWS requires the .fifo suffix, so it is added when missing and never doubled."""
    director = make_director(tmp_path)
    topic_id = director.create_sns_topic(name, ACCOUNT, REGION, fifo_topic=fifo)
    assert topic_id == f"arn:aws:sns:{REGION}:{ACCOUNT}:{expected}"

    topic = director.world.get_resource(topic_id)
    assert isinstance(topic, SNSTopicResource)
    with pytest.raises(ValidationError, match="monthly_notifications"):
        SNSTopicResource.model_validate({**topic.model_dump(), "monthly_notifications": -1})
