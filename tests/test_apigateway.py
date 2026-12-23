"""API Gateway: line item prices and the identity of a created API.

The bill and ground truth over a lifecycle are in test_service_billing.py; refusals
shared by every service and attribute bounds are in test_service_guards.py.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import pytest

from curgen.models import APIGatewayResource
from curgen.pricing import PricingLoader
from tests.service_helpers import ACCOUNT, REGION, assert_line_items, make_director, rates

MILLION = 1_000_000


@pytest.mark.parametrize(
    ("api_type", "usage_type"),
    [("REST", "USE1-ApiGatewayRequest"), ("HTTP", "USE1-ApiGatewayHttpRequest")],
)
def test_request_apis_bill_the_months_requests_evenly(api_type: str, usage_type: str) -> None:
    """7.3M requests a month is 10,000 in each of the month's 730 hours."""
    loader = PricingLoader()
    rate = rates(loader, "apigateway")[api_type]["requests_per_million"] / MILLION
    assert_line_items(
        loader.price_apigateway(api_type, 7_300_000), [(usage_type, "Requests", 10_000, rate)]
    )


def test_websocket_apis_bill_messages_and_connection_minutes() -> None:
    """Connection minutes are modelled as a tenth of the message count."""
    loader = PricingLoader()
    rate = rates(loader, "apigateway")["WEBSOCKET"]
    assert_line_items(
        loader.price_apigateway("WEBSOCKET", 7_300_000),
        [
            ("USE1-ApiGatewayMessage", "Requests", 10_000, rate["messages_per_million"] / MILLION),
            (
                "USE1-ApiGatewayMinute",
                "Minutes",
                1_000,
                rate["connection_minutes_per_million"] / MILLION,
            ),
        ],
    )


@pytest.mark.parametrize(
    ("api_type", "path"), [("REST", "restapis"), ("HTTP", "apis"), ("WEBSOCKET", "apis")]
)
def test_arn_path_depends_on_the_api_type(
    api_type: Literal["REST", "HTTP", "WEBSOCKET"], path: str, tmp_path: Path
) -> None:
    """Only REST APIs live under /restapis."""
    director = make_director(tmp_path)
    api = director.world.get_resource(director.create_api_gateway(api_type, ACCOUNT, REGION))
    assert isinstance(api, APIGatewayResource)
    assert api.api_arn == f"arn:aws:apigateway:us-east-1::/{path}/{api.api_id}"
