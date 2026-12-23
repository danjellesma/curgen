"""Every action, baseline service and waste type a scenario may name is implemented.

The accepted names and the dispatcher branches are written separately, so either can
gain an entry the other lacks. The names are read from source, because a missing
branch only shows up at run time, and only in a scenario that uses it.
"""

from __future__ import annotations

import inspect
import re
from collections.abc import Callable
from typing import Any

import pytest

from curgen.director import FluxDirector
from curgen.scenario import VALID_ACTIONS, BaselineResource, WastePattern


def _compared_literals(method: Callable[..., Any], variable: str) -> set[str]:
    """String literals a method compares ``variable`` with."""
    pattern = rf'{re.escape(variable)}\s*==\s*"(\w+)"'
    return set(re.findall(pattern, inspect.getsource(method)))


def _set_literal(method: Callable[..., Any], name: str) -> set[str]:
    """Members of the set literal assigned to ``name`` inside a method."""
    match = re.search(rf"\b{name}\s*=\s*\{{(.+?)\}}", inspect.getsource(method), re.DOTALL)
    assert match, f"no {name} set literal in {method.__qualname__}"
    return set(re.findall(r'"(\w+)"', match.group(1)))


def test_every_action_is_dispatched() -> None:
    assert _compared_literals(FluxDirector._execute_scripted_event, "event.action") == VALID_ACTIONS


@pytest.mark.parametrize(
    ("validator", "set_name", "dispatcher", "variable"),
    [
        (
            BaselineResource.validate_service,
            "valid_services",
            FluxDirector._create_single_baseline_resource,
            "service",
        ),
        (
            WastePattern.validate_type,
            "valid_types",
            FluxDirector._create_single_waste_resource,
            "waste_type",
        ),
    ],
    ids=["baseline-service", "waste-type"],
)
def test_every_baseline_entry_is_dispatched(
    validator: Callable[..., Any], set_name: str, dispatcher: Callable[..., Any], variable: str
) -> None:
    accepted = _set_literal(validator, set_name)
    assert accepted - _compared_literals(dispatcher, variable) == set()
