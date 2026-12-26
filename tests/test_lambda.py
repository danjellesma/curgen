"""Lambda: request and duration prices, and spend that follows the invocation rate.

The bill and ground truth over a lifecycle are in test_service_billing.py; refusals
shared by every service and attribute bounds are in test_service_guards.py.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from curgen.models import LambdaResource
from curgen.pricing import PricingLoader
from curgen.selector import select_resources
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
    ("memory_mb", "invocations", "duration_ms", "gb_seconds"),
    [(1024, 1000, 100, 100), (512, 2000, 250, 250), (128, 8000, 1000, 1000), (1024, 0, 100, 0)],
)
def test_requests_and_gb_seconds_are_separate_line_items(
    memory_mb: int, invocations: int, duration_ms: int, gb_seconds: float
) -> None:
    """Duration bills memory in GB times seconds run; an idle function costs nothing."""
    loader = PricingLoader()
    rate = rates(loader, "lambda")["pricing"]
    assert_line_items(
        loader.price_lambda(memory_mb, REGION, invocations, duration_ms),
        [
            ("Request", "Requests", invocations, rate["request_price_per_request"]),
            (
                "Lambda-GB-Second",
                "Lambda-GB-Second",
                gb_seconds,
                rate["duration_price_per_gb_second"],
            ),
        ],
    )


def test_invoke_changes_only_what_is_given(tmp_path: Path) -> None:
    """Duration can change alone, and an invalid value changes nothing."""
    director = make_director(tmp_path)
    function_id = director.create_function(
        "fn", "python3.12", 512, 30, ACCOUNT, REGION, invocations_per_hour=4000, avg_duration_ms=100
    )
    director.env.run(until=SECONDS_PER_HOUR)
    function = director.world.get_resource(function_id)
    assert isinstance(function, LambdaResource)

    assert director.invoke_function(function_id, count=None, avg_duration_ms=500)
    assert (function.invocations_per_hour, function.avg_duration_ms) == (4000, 500)

    assert director.invoke_function(function_id, count=-1) is False
    assert director.invoke_function(function_id, count=1000, avg_duration_ms=0) is False
    assert (function.invocations_per_hour, function.avg_duration_ms) == (4000, 500)

    assert director.delete_function(function_id)
    assert director.invoke_function(function_id, count=5000) is False


def test_an_idle_function_leaves_the_bill(tmp_path: Path) -> None:
    """At zero invocations AWS writes no Lambda rows, and the ground truth drops to zero."""
    run = run_events(
        tmp_path,
        [
            {"hour": 0, "action": "create_functions", "memory_mb": 1024, "tags": {"app": "x"}},
            {
                "hour": 2,
                "action": "invoke_functions",
                "selector": "tag:app=x",
                "invocations_per_hour": 0,
            },
        ],
        hours=4,
    )
    assert set(run.cost_by_hour()) == set(run.focus_cost_by_hour()) == {1}
    assert run.checkpoints()[2] == 0


def test_baseline_functions_bill_their_declared_rate(tmp_path: Path) -> None:
    """A baseline entry's invocations and duration reach the bill from hour 0."""
    run = run_events(
        tmp_path,
        [],
        hours=3,
        baseline=[
            {
                "service": "lambda",
                "count": 1,
                "memory_mb": 512,
                "invocations_per_hour": 15_000,
                "avg_duration_ms": 300,
            }
        ],
    )
    hourly = run.director.pricing_loader.get_lambda_hourly_price(512, REGION, 15_000, 300)
    assert run.cost_by_hour() == pytest.approx({0: hourly, 1: hourly, 2: hourly})


def test_function_name_selector(tmp_path: Path) -> None:
    """function_name matches the whole name, not a prefix of it."""
    director = make_director(tmp_path)
    target = director.create_function("api", "python3.12", 512, 30, ACCOUNT, REGION)
    director.create_function("api-v2", "python3.12", 512, 30, ACCOUNT, REGION)
    assert [r.id for r in select_resources(director.world, "function_name=api", 10)] == [target]
