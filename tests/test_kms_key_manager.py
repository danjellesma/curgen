"""KMS AWS-managed keys: request-only billing, refused lifecycle and validation."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from curgen.billing_interval import extract_billing_key, is_billable
from curgen.director import FluxDirector
from curgen.models import KMSKeyResource, KMSKeyState, ResourceState
from curgen.pricing import PricingLoader, sum_line_items
from curgen.scenario import BaselineResource, ScenarioConfig
from tests.service_helpers import (
    ACCOUNT,
    REGION,
    SECONDS_PER_HOUR,
    assert_line_items,
    make_director,
    rates,
    run_events,
)


def test_aws_managed_key_bills_requests_only() -> None:
    loader = PricingLoader()
    rate = rates(loader, "kms")
    assert_line_items(
        loader.price_kms(
            "SYMMETRIC_DEFAULT",
            monthly_requests=730_000,
            key_manager="AWS",
        ),
        [("us-east-1-KMS-Requests", "Requests", 1_000, rate["requests_per_10000"] / 10_000)],
    )
    assert loader.get_kms_hourly_price(
        "SYMMETRIC_DEFAULT", 730_000, key_manager="AWS"
    ) == pytest.approx(1_000 * rate["requests_per_10000"] / 10_000)


def test_customer_managed_key_keeps_its_key_charge() -> None:
    loader = PricingLoader()
    rate = rates(loader, "kms")
    items = loader.price_kms("SYMMETRIC_DEFAULT", monthly_requests=730_000)
    assert [item.usage_type for item in items] == [
        "us-east-1-KMS-Keys",
        "us-east-1-KMS-Requests",
    ]
    assert items[0].unit == "Keys"
    assert float(items[0].quantity) == pytest.approx(1 / 730)
    assert float(items[0].rate) == pytest.approx(rate["key_per_month"])
    assert sum_line_items(items) == pytest.approx(
        rate["key_per_month"] / 730 + 1000 * rate["requests_per_10000"] / 10_000
    )


def test_aws_managed_key_bill_reconciles_cur_focus_and_ground_truth(tmp_path: Path) -> None:
    events = [
        {
            "hour": 0,
            "action": "create_kms_keys",
            "key_manager": "AWS",
            "monthly_requests": 730_000,
            "tags": {"app": "x"},
        }
    ]
    run = run_events(tmp_path, events, hours=4)
    expected = sum_line_items(
        run.director.pricing_loader.price_kms(
            "SYMMETRIC_DEFAULT", monthly_requests=730_000, key_manager="AWS"
        )
    )
    assert run.cost_by_hour() == pytest.approx({1: expected, 2: expected, 3: expected})
    assert run.focus_cost_by_hour() == pytest.approx(run.cost_by_hour())
    checkpoints = run.checkpoints()
    for hour in (1, 2, 3):
        assert checkpoints[hour] == pytest.approx(expected)

    usage_types = {row["line_item_usage_type"] for row in run.cur_rows}
    assert usage_types == {"us-east-1-KMS-Requests"}
    request_row = next(
        r for r in run.cur_rows if r["line_item_usage_type"].endswith("-KMS-Requests")
    )
    assert float(request_row["line_item_usage_amount"]) == pytest.approx(1_000.0)


def test_billing_key_appends_manager_only_for_aws(tmp_path: Path) -> None:
    director = make_director(tmp_path)
    customer_id = director.create_kms_key(ACCOUNT, REGION)
    aws_id = director.create_kms_key(ACCOUNT, REGION, key_manager="AWS")
    director.env.run(until=SECONDS_PER_HOUR)
    customer = director.world.get_resource(customer_id)
    aws = director.world.get_resource(aws_id)
    assert isinstance(customer, KMSKeyResource)
    assert isinstance(aws, KMSKeyResource)
    assert len(extract_billing_key(customer)) == 6
    assert extract_billing_key(customer)[-1] == 10_000
    assert len(extract_billing_key(aws)) == 7
    assert extract_billing_key(aws)[-1] == "AWS"
    assert is_billable(key=extract_billing_key(aws)) is True


def test_aws_managed_key_refuses_disable_and_delete(tmp_path: Path) -> None:
    director = make_director(tmp_path, hours=12)
    key_id = director.create_kms_key(ACCOUNT, REGION, key_manager="AWS")
    director.env.run(until=SECONDS_PER_HOUR)
    key = director.world.get_resource(key_id)
    assert isinstance(key, KMSKeyResource)
    assert key.kms_state is KMSKeyState.ENABLED
    assert key.state is ResourceState.ACTIVE
    assert director.disable_kms_key(key_id) is False
    assert director.delete_kms_key(key_id) is False
    assert (key.kms_state, key.state) == (KMSKeyState.ENABLED, ResourceState.ACTIVE)
    assert key.deletion_date is None


def test_scripted_aws_key_refusals_are_reported_in_diagnostics(tmp_path: Path) -> None:
    run = run_events(
        tmp_path,
        [
            {"hour": 0, "action": "create_kms_keys", "key_manager": "AWS", "tags": {"app": "x"}},
            {"hour": 2, "action": "delete_kms_keys", "selector": "tag:app=x"},
        ],
        hours=6,
    )
    (key,) = [r for r in run.director.world.resources.values() if isinstance(r, KMSKeyResource)]
    assert key.kms_state is KMSKeyState.ENABLED
    (refusal,) = run.director.refused_actions
    assert (refusal["hour"], refusal["action"], refusal["resource_type"]) == (
        2,
        "delete_kms_keys",
        "kms",
    )
    assert refusal["resource_id"] == key.aws_id


def test_invalid_key_manager_is_rejected_at_load() -> None:
    with pytest.raises(ValidationError):
        ScenarioConfig.model_validate(
            {
                "seed": 42,
                "company": "Test",
                "simulation": {
                    "start_date": "2024-01-01T00:00:00Z",
                    "duration_hours": 2,
                    "accounts": [{"id": ACCOUNT, "name": "a", "regions": [REGION]}],
                },
                "scripted_events": [
                    {"hour": 0, "action": "create_kms_keys", "key_manager": "BOTH"}
                ],
            }
        )
    with pytest.raises(ValidationError):
        BaselineResource(service="s3", key_manager="BOTH")


def test_default_key_manager_is_customer_and_bills_both_lines(tmp_path: Path) -> None:
    run = run_events(
        tmp_path,
        [{"hour": 0, "action": "create_kms_keys", "tags": {"app": "default"}}],
        hours=2,
    )
    (key,) = [r for r in run.director.world.resources.values() if isinstance(r, KMSKeyResource)]
    assert key.key_manager == "CUSTOMER"
    assert len(extract_billing_key(key)) == 6
    assert {row["line_item_usage_type"] for row in run.cur_rows} == {
        "us-east-1-KMS-Keys",
        "us-east-1-KMS-Requests",
    }


def test_director_create_defaults_key_manager_customer(tmp_path: Path) -> None:
    director: FluxDirector = make_director(tmp_path)
    key_id = director.create_kms_key(ACCOUNT, REGION)
    key = director.world.get_resource(key_id)
    assert isinstance(key, KMSKeyResource)
    assert key.key_manager == "CUSTOMER"
