"""KMS: key and request prices, and the disable, enable and deletion states.

The bill and ground truth over a lifecycle are in test_service_billing.py; refusals
shared by every service and attribute bounds are in test_service_guards.py.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from pathlib import Path

import pytest

from curgen.director import FluxDirector
from curgen.models import KMSKeyResource, KMSKeyState, ResourceState
from curgen.pricing import PricingLoader
from tests.service_helpers import (
    ACCOUNT,
    REGION,
    SECONDS_PER_HOUR,
    assert_line_items,
    make_director,
    rates,
    run_events,
)


@pytest.mark.parametrize(
    ("key_spec", "usage_type", "rate_key"),
    [
        ("SYMMETRIC_DEFAULT", "us-east-1-KMS-Requests", "requests_per_10000"),
        ("RSA_2048", "us-east-1-KMS-Requests-Asymmetric", "asymmetric_requests_per_10000"),
        ("RSA_4096", "us-east-1-KMS-Requests-Asymmetric", "asymmetric_requests_per_10000"),
        ("ECC_NIST_P256", "us-east-1-KMS-Requests-Asymmetric", "asymmetric_requests_per_10000"),
    ],
)
def test_keys_bill_a_monthly_charge_and_their_requests(
    key_spec: str, usage_type: str, rate_key: str
) -> None:
    """The key charge is the same for every spec; asymmetric requests cost more."""
    loader = PricingLoader()
    rate = rates(loader, "kms")
    assert_line_items(
        loader.price_kms(key_spec, monthly_requests=730_000),
        [
            ("us-east-1-KMS-Keys", "Keys", 1 / 730, rate["key_per_month"]),
            (usage_type, "Requests", 1_000, rate[rate_key] / 10_000),
        ],
    )


@pytest.fixture
def enabled_key(tmp_path: Path) -> tuple[FluxDirector, KMSKeyResource]:
    """A key that finished creating, with the clock at hour 1."""
    director = make_director(tmp_path, hours=48)
    key_id = director.create_kms_key(ACCOUNT, REGION)
    director.env.run(until=SECONDS_PER_HOUR)
    key = director.world.get_resource(key_id)
    assert isinstance(key, KMSKeyResource)
    assert key.kms_state is KMSKeyState.ENABLED
    return director, key


def test_disable_and_enable(enabled_key: tuple[FluxDirector, KMSKeyResource]) -> None:
    """Each switch works once, and only from the opposite state."""
    director, key = enabled_key
    assert director.enable_kms_key(key.id) is False
    assert director.disable_kms_key(key.id)
    assert (key.kms_state, key.state) == (KMSKeyState.DISABLED, ResourceState.STOPPED)
    assert director.disable_kms_key(key.id) is False
    assert director.enable_kms_key(key.id)
    assert (key.kms_state, key.state) == (KMSKeyState.ENABLED, ResourceState.ACTIVE)


@pytest.mark.parametrize(("requested_days", "days"), [(1, 7), (10, 10), (99, 30)])
def test_deletion_waits_for_the_pending_window(
    requested_days: int, days: int, enabled_key: tuple[FluxDirector, KMSKeyResource]
) -> None:
    """AWS allows 7 to 30 days; the simulation runs one hour for each of them."""
    director, key = enabled_key
    assert director.delete_kms_key(key.id, pending_window_days=requested_days)
    assert key.deletion_date == key.state_transitions[-1].timestamp + timedelta(days=days)
    assert director.delete_kms_key(key.id) is False

    deleted_at = (1 + days) * SECONDS_PER_HOUR
    director.env.run(until=deleted_at - 1)
    assert key.kms_state is KMSKeyState.PENDING_DELETION
    director.env.run(until=deleted_at + 1)
    assert key.kms_state is KMSKeyState.DELETED


def test_only_the_latest_deletion_schedule_deletes(
    enabled_key: tuple[FluxDirector, KMSKeyResource],
) -> None:
    """A cancelled 7-day timer must not delete a key rescheduled for 30 days."""
    director, key = enabled_key
    assert director.delete_kms_key(key.id, pending_window_days=7)
    assert director.cancel_kms_key_deletion(key.id)
    assert director.delete_kms_key(key.id, pending_window_days=30)

    director.env.run(until=(1 + 7) * SECONDS_PER_HOUR + 1)
    assert (key.kms_state, key.state) == (KMSKeyState.PENDING_DELETION, ResourceState.DELETING)

    second_deadline = (1 + 30) * SECONDS_PER_HOUR
    director.env.run(until=second_deadline - 1)
    assert key.kms_state is KMSKeyState.PENDING_DELETION
    director.env.run(until=second_deadline + 1)
    assert key.kms_state is KMSKeyState.DELETED


def test_rescheduling_in_the_same_hour_with_the_same_window_deletes_once(
    enabled_key: tuple[FluxDirector, KMSKeyResource], caplog: pytest.LogCaptureFixture
) -> None:
    """Two requests can share a deletion_date, so the timer token must be unique."""
    director, key = enabled_key
    assert director.delete_kms_key(key.id, pending_window_days=7)
    assert director.cancel_kms_key_deletion(key.id)
    assert director.delete_kms_key(key.id, pending_window_days=7)

    with caplog.at_level(logging.DEBUG, logger="curgen.director.services.kms"):
        director.env.run(until=(1 + 7) * SECONDS_PER_HOUR + 1)

    assert key.kms_state is KMSKeyState.DELETED
    assert [transition.state for transition in key.state_transitions].count(
        KMSKeyState.DELETED
    ) == 1
    assert not [record for record in caplog.records if record.levelno >= logging.WARNING]


def test_cancelled_deletion_leaves_a_disabled_key(
    enabled_key: tuple[FluxDirector, KMSKeyResource],
) -> None:
    """As in AWS, the key comes back disabled and stays past the original deletion time."""
    director, key = enabled_key
    assert director.cancel_kms_key_deletion(key.id) is False
    assert director.disable_kms_key(key.id)
    assert director.delete_kms_key(key.id, pending_window_days=7)
    assert director.enable_kms_key(key.id) is False

    assert director.cancel_kms_key_deletion(key.id)
    director.env.run(until=20 * SECONDS_PER_HOUR)

    assert (key.kms_state, key.deletion_date) == (KMSKeyState.DISABLED, None)
    assert director.enable_kms_key(key.id)


def test_scripted_cancellation_keeps_the_key(tmp_path: Path) -> None:
    """The cancel event reaches a key in its pending window, which no longer looks active."""
    selector = {"selector": "tag:app=x"}
    run = run_events(
        tmp_path,
        [
            {"hour": 0, "action": "create_kms_keys", "tags": {"app": "x"}},
            {"hour": 2, "action": "delete_kms_keys", "pending_window_days": 7, **selector},
            {"hour": 4, "action": "cancel_kms_key_deletions", **selector},
        ],
        hours=12,
    )
    (key,) = run.director.world.resources.values()
    assert isinstance(key, KMSKeyResource)
    assert key.kms_state is KMSKeyState.DISABLED
    assert run.director.refused_actions == []
    assert run.director.zero_match_events == []
