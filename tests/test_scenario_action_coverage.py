"""Tests that all director service methods have corresponding scenario actions."""

import inspect
import re

from curgen.director import FluxDirector
from curgen.scenario import (
    VALID_ACTIONS,
    BaselineResource,
    WastePattern,
)


def _get_valid_actions() -> set[str]:
    """The validated action vocabulary.

    Imported rather than scraped from the validator's source: it used to be a
    local set literal inside `ScriptedEvent.validate_action`, which this test
    recovered with a regex over `inspect.getsource`. That silently returned
    whatever the regex matched, so it could not fail loudly if the set moved.
    The set is now the module-level `VALID_ACTIONS`, which the validator gates
    on and `scripts/gen_docs.py` generates `docs/reference/actions.md` from.
    """
    return set(VALID_ACTIONS)


def _get_dispatcher_actions() -> set[str]:
    """Extract action strings handled by _execute_scripted_event."""
    source = inspect.getsource(FluxDirector._execute_scripted_event)
    actions = set(re.findall(r'event\.action\s*==\s*"(\w+)"', source))
    return actions


def _get_valid_baseline_services() -> set[str]:
    """Extract valid_services from BaselineResource.validate_service."""
    source = inspect.getsource(BaselineResource.validate_service)
    set_match = re.search(r"valid_services\s*=\s*\{(.+?)\}", source, re.DOTALL)
    assert set_match, "Could not find valid_services set in validator source"
    return set(re.findall(r'"(\w+)"', set_match.group(1)))


def _get_baseline_dispatcher_services() -> set[str]:
    """Extract service strings handled by _create_single_baseline_resource."""
    source = inspect.getsource(FluxDirector._create_single_baseline_resource)
    return set(re.findall(r'service\s*==\s*"(\w+)"', source))


def _get_valid_waste_types() -> set[str]:
    """Extract valid_types from WastePattern.validate_type."""
    source = inspect.getsource(WastePattern.validate_type)
    set_match = re.search(r"valid_types\s*=\s*\{(.+?)\}", source, re.DOTALL)
    assert set_match, "Could not find valid_types set in validator source"
    return set(re.findall(r'"(\w+)"', set_match.group(1)))


def _get_waste_dispatcher_types() -> set[str]:
    """Extract waste_type strings handled by _create_single_waste_resource."""
    source = inspect.getsource(FluxDirector._create_single_waste_resource)
    return set(re.findall(r'waste_type\s*==\s*"(\w+)"', source))


class TestScenarioActionCoverage:
    """Verify all validated actions have dispatcher branches and vice versa."""

    def test_all_valid_actions_have_dispatcher(self) -> None:
        """Every action in valid_actions must have a dispatcher branch."""
        valid = _get_valid_actions()
        dispatched = _get_dispatcher_actions()
        missing = valid - dispatched
        assert not missing, f"Actions in valid_actions but not dispatched: {missing}"

    def test_all_dispatched_actions_are_valid(self) -> None:
        """Every dispatched action must be in valid_actions."""
        valid = _get_valid_actions()
        dispatched = _get_dispatcher_actions()
        extra = dispatched - valid
        assert not extra, f"Actions dispatched but not in valid_actions: {extra}"

    def test_minimum_action_count(self) -> None:
        """We should have at least 50 total actions (20 services x ~2.5 avg)."""
        valid = _get_valid_actions()
        assert len(valid) >= 50, f"Expected >= 50 actions, got {len(valid)}"

    def test_all_baseline_services_have_dispatcher(self) -> None:
        """Every service in BaselineResource.valid_services must have a
        branch in _create_single_baseline_resource -- otherwise it silently
        (or, now, loudly) falls into the unsupported-service branch."""
        valid = _get_valid_baseline_services()
        dispatched = _get_baseline_dispatcher_services()
        missing = valid - dispatched
        assert not missing, (
            f"Baseline services accepted by validate_service but not handled by "
            f"_create_single_baseline_resource: {missing}"
        )

    def test_all_waste_types_have_dispatcher(self) -> None:
        """Every waste type in WastePattern.valid_types must have a branch in
        _create_single_waste_resource -- otherwise it silently (or,
        now, loudly) falls into the unsupported-waste-type branch."""
        valid = _get_valid_waste_types()
        dispatched = _get_waste_dispatcher_types()
        missing = valid - dispatched
        assert not missing, (
            f"Waste types accepted by validate_type but not handled by "
            f"_create_single_waste_resource: {missing}"
        )
