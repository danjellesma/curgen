"""Secrets Manager pricing and the volume a scripted secret declares."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from curgen.models import SecretsManagerResource
from tests.priced_run_helpers import (
    billed,
    monthly,
    resource_cost_by_hour,
    synthetic_pricing,
    tagged,
)
from tests.service_helpers import run_events


@pytest.mark.parametrize("calls", [0, 50_000])
def test_secret_and_api_calls_bill_separately(tmp_path: Path, calls: int) -> None:
    """The monthly secret fee is spread over 730 hours; calls are priced per 10,000."""
    prices = synthetic_pricing(
        tmp_path, "secretsmanager", {"secret_per_month": 0.73, "api_calls_per_10000": 0.05}
    )
    secret, requests = billed(prices.price_secretsmanager(monthly_api_calls=calls))
    assert secret == (
        "USE1-AWSSecretsManager-Secrets",
        "Secrets",
        Decimal("1") / Decimal("730"),
        Decimal("0.73"),
    )
    assert requests == (
        "USE1-AWSSecretsManagerAPIRequest",
        "API Requests",
        monthly(calls),
        Decimal("0.000005"),
    )


def test_scripted_secret_bills_its_declared_calls(tmp_path: Path) -> None:
    """monthly_api_calls on the create event is what the CUR charges for."""
    event = {
        "hour": 0,
        "action": "create_secrets",
        "count": 1,
        "monthly_api_calls": 5_000_000,
        "tags": {"Svc": "secret"},
    }
    run = run_events(tmp_path, [event], hours=2)

    (secret,) = tagged(run, "secret")
    expected = run.director.pricing_loader.get_secretsmanager_hourly_price(5_000_000)
    assert resource_cost_by_hour(run, secret.id) == pytest.approx({1: expected})

    with pytest.raises(ValidationError, match="monthly_api_calls"):
        SecretsManagerResource.model_validate({**secret.model_dump(), "monthly_api_calls": -1})
