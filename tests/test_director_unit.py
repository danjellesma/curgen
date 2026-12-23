"""The director's scripted-event and observer contracts, checked through whole runs.

Per-service create and delete paths are in ``test_service_lifecycles.py``; these
tests use EC2 to pin what every action shares: when events run, how many resources
they pick, what is recorded when they pick none, and what observers are told.
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from curgen.director import FluxDirector
from curgen.models import EC2Resource, Resource, ResourceState
from curgen.observers.base import Observer
from tests.service_helpers import make_director

HOUR = timedelta(hours=1)


class RecordingObserver(Observer):
    """Keeps every notification it receives."""

    def __init__(self, output_dir: Path, director: FluxDirector) -> None:
        super().__init__(output_dir, director.world)
        self.states: list[tuple[str, str, str, datetime]] = []
        self.tags: list[tuple[str, dict[str, str], dict[str, str], datetime]] = []
        self.hours: list[tuple[int, datetime]] = []
        self.finalized = 0

    def on_state_change(
        self,
        resource: Resource,
        old_state: ResourceState,
        new_state: ResourceState,
        timestamp: datetime,
    ) -> None:
        self.states.append((resource.id, old_state.value, new_state.value, timestamp))

    def on_tag_change(
        self,
        resource: Resource,
        old_tags: dict[str, str],
        new_tags: dict[str, str],
        timestamp: datetime,
    ) -> None:
        self.tags.append((resource.id, dict(old_tags), dict(new_tags), timestamp))

    def on_hour_boundary(self, hour: int, timestamp: datetime) -> None:
        self.hours.append((hour, timestamp))

    def finalize(self) -> None:
        self.finalized += 1


def _launch(count: int = 1, hour: int = 0, **fields: Any) -> dict[str, Any]:
    return {"hour": hour, "action": "launch_instances", "count": count, **fields}


def _run(tmp_path: Path, *events: dict[str, Any], hours: int = 6) -> FluxDirector:
    director = make_director(tmp_path, events, hours=hours)
    director.run()
    return director


def _state_counts(director: FluxDirector) -> dict[str, int]:
    return dict(Counter(r.state.value for r in director.world.resources.values()))


class TestResourceSelection:
    """How many resources an event acts on, and which."""

    @pytest.mark.parametrize(
        ("target", "terminated"),
        [
            pytest.param({"selector": "tag:env=dev", "count": 2}, 2, id="count-limits"),
            pytest.param({"selector": "tag:env=dev", "count": 10}, 4, id="count-beyond-matches"),
            pytest.param({"selector": "tag:env=dev"}, 4, id="selector-alone-means-all"),
            pytest.param({}, 1, id="neither-means-one"),
            pytest.param({"selector": "tag:env=de"}, 0, id="tag-value-is-exact"),
            pytest.param({"selector": "state=stopped"}, 1, id="by-state"),
        ],
    )
    def test_terminate_picks_the_stated_number(
        self, tmp_path: Path, target: dict[str, Any], terminated: int
    ) -> None:
        """An unbounded count, or a loose match, would delete resources nobody named."""
        director = _run(
            tmp_path,
            _launch(4, tags={"env": "dev"}),
            _launch(2, tags={"env": "prod"}),
            {"hour": 1, "action": "stop_instances", "selector": "tag:env=prod", "count": 1},
            {"hour": 2, "action": "terminate_instances", **target},
        )
        assert _state_counts(director).get("terminated", 0) == terminated
        # An event that matched nothing is reported, not silently dropped.
        assert director.zero_match_events == (
            []
            if terminated
            else [{"hour": 2, "action": "terminate_instances", "selector": target["selector"]}]
        )

    def test_only_the_selected_resources_change(self, tmp_path: Path) -> None:
        """Stop, start and terminate leave everything outside the selector alone."""
        director = _run(
            tmp_path,
            _launch(1, tags={"role": "restarted"}),
            _launch(1, tags={"role": "stopped"}),
            _launch(1, tags={"role": "untouched"}),
            {"hour": 1, "action": "stop_instances", "selector": "tag:role=restarted"},
            {"hour": 1, "action": "stop_instances", "selector": "tag:role=stopped"},
            {"hour": 2, "action": "start_instances", "selector": "tag:role=restarted"},
        )
        states = {r.tags["role"]: r.state.value for r in director.world.resources.values()}
        assert states == {"restarted": "running", "stopped": "stopped", "untouched": "running"}

    @pytest.mark.parametrize("action", ["start_instances", "stop_instances"])
    def test_action_in_the_wrong_state_is_recorded_as_refused(
        self, tmp_path: Path, action: str
    ) -> None:
        """Starting a running instance, or stopping a stopped one, is a scenario mistake."""
        already = [] if action == "start_instances" else [{"hour": 1, "action": action}]
        director = _run(tmp_path, _launch(), *already, {"hour": 2, "action": action})
        (instance_id,) = director.world.resources
        (refusal,) = director.refused_actions
        assert (refusal["hour"], refusal["action"], refusal["resource_id"]) == (
            2,
            action,
            instance_id,
        )


class TestLaunch:
    """Launch defaults and counters."""

    def test_defaults_are_one_t3_micro(self, tmp_path: Path) -> None:
        """Both defaults decide what an under-specified scenario costs."""
        director = _run(tmp_path, {"hour": 0, "action": "launch_instances"})
        (instance,) = director.world.resources.values()
        assert isinstance(instance, EC2Resource)
        assert instance.instance_type == "t3.micro"

    def test_counters_match_what_ran(self, tmp_path: Path) -> None:
        """The run manifest reports these; an event that matched nothing still executed."""
        director = _run(
            tmp_path,
            _launch(3),
            _launch(2, hour=1),
            {"hour": 2, "action": "terminate_instances", "selector": "tag:env=none"},
        )
        assert director.total_resources_created == 5
        assert director.total_events_executed == 3

    def test_ids_repeat_for_a_seed_and_never_collide(self, tmp_path: Path) -> None:
        """Two runs of one scenario must describe the same resources."""
        first, second = (
            list(_run(tmp_path / name, _launch(20), hours=1).world.resources)
            for name in ("first", "second")
        )
        assert len(first) == 20
        assert first == second


class TestObservers:
    """What observers are told, and when."""

    @pytest.fixture
    def observed(self, tmp_path: Path) -> tuple[FluxDirector, RecordingObserver]:
        """A launch at hour 1 and a re-tag at hour 2 of a three-hour run."""
        director = make_director(
            tmp_path,
            [
                _launch(hour=1, tags={"team": "web", "env": "dev"}),
                {
                    "hour": 2,
                    "action": "modify_tags",
                    "selector": "tag:team=web",
                    "tags": {"env": "prod", "owner": "ana"},
                },
            ],
            hours=3,
        )
        observer = RecordingObserver(tmp_path, director)
        director.add_observer(observer)
        director.run()
        return director, observer

    def test_state_changes_carry_their_simulated_time(
        self, observed: tuple[FluxDirector, RecordingObserver]
    ) -> None:
        """The launch lands on its hour; running follows after the start-up delay."""
        director, observer = observed
        (instance_id,) = director.world.resources
        start = director.scenario.simulation.start_date
        created, running = observer.states
        assert created == (instance_id, "pending", "pending", start + HOUR)
        assert running[:3] == (instance_id, "pending", "running")
        assert start + HOUR < running[3] < start + 2 * HOUR

    def test_tag_change_merges_and_reports_both_sides(
        self, observed: tuple[FluxDirector, RecordingObserver]
    ) -> None:
        """Unmentioned tags survive, and the old set is what applied before the change."""
        director, observer = observed
        (instance,) = director.world.resources.values()
        merged = {"team": "web", "env": "prod", "owner": "ana"}
        assert instance.tags == merged
        start = director.scenario.simulation.start_date
        assert observer.tags == [
            (instance.id, {"team": "web", "env": "dev"}, merged, start + 2 * HOUR)
        ]

    def test_every_hour_is_announced_once_then_the_run_is_finalized(
        self, observed: tuple[FluxDirector, RecordingObserver]
    ) -> None:
        """Observers build one bill row per boundary, so a missed or doubled hour is money."""
        director, observer = observed
        start = director.scenario.simulation.start_date
        assert observer.hours == [(hour, start + hour * HOUR) for hour in range(3)]
        assert observer.finalized == 1

    def test_all_observers_hear_the_same_and_removed_ones_hear_nothing(
        self, tmp_path: Path
    ) -> None:
        """Removing an observer twice is harmless."""
        director = make_director(tmp_path, [_launch(2)], hours=2)
        first, second, removed = (RecordingObserver(tmp_path, director) for _ in range(3))
        for observer in (first, second, removed):
            director.add_observer(observer)
        director.remove_observer(removed)
        director.remove_observer(removed)
        director.run()

        assert len(first.states) == 4
        assert (first.states, first.hours) == (second.states, second.hours)
        assert (removed.states, removed.hours, removed.finalized) == ([], [], 0)
