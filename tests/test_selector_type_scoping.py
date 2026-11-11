"""A selecting action only ever picks resources of the type it operates on.

Before type scoping, ``select_resources`` sorted every live
match by ID and truncated to ``count``, and only then did the service method
check the type. ``update_ecs_services`` with ``selector: all, count: 15`` took the
15 lowest-ID resources of *any* service and refused the non-ECS ones: 341
refused targets in ``scale/large_multi_service``.
"""

from __future__ import annotations

import ast
import inspect
import textwrap
from datetime import datetime
from pathlib import Path

from curgen.director import FluxDirector
from curgen.director.targets import ACTION_TARGET_TYPES
from curgen.models import EC2Resource, ELBResource, ResourceState
from curgen.scenario import VALID_ACTIONS, ScenarioConfig, ScriptedEvent
from curgen.selector import select_resources
from curgen.world import WorldState

_NOW = datetime(2024, 1, 1)


def _ec2(rid: str) -> EC2Resource:
    return EC2Resource(
        id=rid,
        account_id="123456789012",
        region="us-east-1",
        state=ResourceState.RUNNING,
        created_at=_NOW,
        tags={"Team": "web"},
        instance_type="t3.micro",
        launch_time=_NOW,
    )


def _elb(rid: str) -> ELBResource:
    return ELBResource(
        id=rid,
        account_id="123456789012",
        region="us-east-1",
        state=ResourceState.ACTIVE,
        created_at=_NOW,
        tags={"Team": "web"},
        load_balancer_arn=rid,
        load_balancer_name="lb",
        lb_type="application",
        scheme="internet-facing",
        dns_name="lb.elb.amazonaws.com",
    )


def _selecting_actions() -> set[str]:
    """Actions whose dispatcher branch calls ``self._select_for_event``.

    Read from the dispatcher's source rather than listed by hand, so a new
    selecting action cannot be added without this test noticing.
    """
    source = textwrap.dedent(inspect.getsource(FluxDirector._execute_scripted_event))
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.If):
            continue
        test = node.test
        if not (
            isinstance(test, ast.Compare)
            and isinstance(test.left, ast.Attribute)
            and test.left.attr == "action"
            and isinstance(test.comparators[0], ast.Constant)
        ):
            continue
        body = ast.Module(body=node.body, type_ignores=[])
        if any(
            isinstance(call, ast.Call)
            and isinstance(call.func, ast.Attribute)
            and call.func.attr == "_select_for_event"
            for call in ast.walk(body)
        ):
            found.add(test.comparators[0].value)
    return found


class TestActionTargetTable:
    def test_every_selecting_action_has_an_entry(self) -> None:
        selecting = _selecting_actions()
        assert len(selecting) >= 50, "the AST walk found too few actions; is it still matching?"
        assert selecting == set(ACTION_TARGET_TYPES)

    def test_entries_are_valid_actions(self) -> None:
        assert set(ACTION_TARGET_TYPES) <= VALID_ACTIONS

    def test_only_modify_tags_is_type_agnostic(self) -> None:
        assert [a for a, t in ACTION_TARGET_TYPES.items() if t is None] == ["modify_tags"]


class TestSelectResourcesTypeFilter:
    def test_filter_applies_before_count(self) -> None:
        """With count=1 the lower-ID ELB would win if filtering happened after."""
        world = WorldState(seed=42)
        world.add_resource(_elb("a-elb"))
        world.add_resource(_ec2("z-ec2"))

        unscoped = select_resources(world, "tag:Team=web", 1)
        scoped = select_resources(world, "tag:Team=web", 1, EC2Resource)

        assert [r.id for r in unscoped] == ["a-elb"]
        assert [r.id for r in scoped] == ["z-ec2"]

    def test_no_resource_of_type_is_empty(self) -> None:
        world = WorldState(seed=42)
        world.add_resource(_elb("a-elb"))
        assert select_resources(world, "all", 5, EC2Resource) == []


def _director(tmp_path: Path) -> FluxDirector:
    scenario = ScenarioConfig(
        scenario_name="scoping",
        company="Test Corp",
        seed=42,
        simulation={
            "start_date": "2024-01-01T00:00:00",
            "duration_hours": 1,
            "accounts": [{"id": "123456789012", "name": "t", "regions": ["us-east-1"]}],
        },
    )
    return FluxDirector(scenario=scenario, output_dir=tmp_path)


class TestDispatcherScoping:
    def test_terminate_skips_lower_id_load_balancer(self, tmp_path: Path) -> None:
        director = _director(tmp_path)
        director.world.add_resource(_elb("a-elb"))
        director.world.add_resource(_ec2("z-ec2"))

        director._execute_scripted_event(
            ScriptedEvent(hour=0, action="terminate_instances", count=1, selector="tag:Team=web")
        )

        assert director.refused_actions == []
        assert director.zero_match_events == []
        assert director.world.get_resource("a-elb").state == ResourceState.ACTIVE  # type: ignore[union-attr]
        assert director.world.get_resource("z-ec2").state != ResourceState.RUNNING  # type: ignore[union-attr]

    def test_selector_matching_only_other_types_is_zero_match(self, tmp_path: Path) -> None:
        """Nothing of the right type is a zero-match event, not a list of refusals."""
        director = _director(tmp_path)
        director.world.add_resource(_elb("a-elb"))

        director._execute_scripted_event(
            ScriptedEvent(hour=0, action="stop_instances", count=1, selector="tag:Team=web")
        )

        assert director.refused_actions == []
        assert director.zero_match_events == [
            {"hour": 0, "action": "stop_instances", "selector": "tag:Team=web"}
        ]
