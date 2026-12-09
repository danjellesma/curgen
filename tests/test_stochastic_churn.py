"""Tests for stochastic EC2 churn targeting resources that are mid-transition.

A churn draw (terminate/stop/start) used to select any resource that was not
TERMINATED, including ones a previous draw had just moved to STOPPING. Two
draws landing on the same simulation instant with a single candidate therefore
produced a spurious warning from the service layer
(``terminate_instance: resource i-... in state ResourceState.STOPPING,
expected RUNNING or STOPPED``) and a no-op second event.

The director must instead skip a draw whose only candidates are in states the
action cannot act on, and count it in ``stochastic_skipped``.
"""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path

import pytest

from curgen.director import FluxDirector
from curgen.models import ResourceState
from curgen.scenario import AccountConfig, ScenarioConfig, SimulationConfig
from curgen.stochastic import StochasticEvent


def _scenario() -> ScenarioConfig:
    """Minimal two-hour scenario with one account and no planned churn."""
    return ScenarioConfig(
        company="TestCo",
        simulation=SimulationConfig(
            start_date=datetime(2024, 1, 1, 0, 0, 0),
            duration_hours=2,
            accounts=[
                AccountConfig(
                    id="123456789012",
                    name="test-account",
                    regions=["us-east-1"],
                )
            ],
        ),
        seed=42,
        scripted_events=[],
    )


def test_same_instant_terminate_skips_mid_transition_resource(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Two terminate draws at one instant with one candidate must not double-fire.

    The first draw terminates the instance (RUNNING -> STOPPING, with
    TERMINATED scheduled 10-30 simulated seconds later). The second draw fires
    at the same instant, finds the only instance STOPPING, and must skip before
    calling the service rather than retrying against a mid-transition resource.
    """
    director = FluxDirector(scenario=_scenario(), output_dir=tmp_path)
    instance_id = director.launch_instance(
        instance_type="t3.micro",
        account_id="123456789012",
        region="us-east-1",
    )

    director._stochastic_timeline = [
        StochasticEvent(
            sim_seconds=3600,
            action="terminate",
            service="ec2",
            selector=None,
            min_lifetime_hours=0,
        ),
        StochasticEvent(
            sim_seconds=3600,
            action="terminate",
            service="ec2",
            selector=None,
            min_lifetime_hours=0,
        ),
    ]

    calls: list[str] = []
    real_terminate_instance = director.terminate_instance

    def spy_terminate_instance(resource_id: str) -> bool:
        calls.append(resource_id)
        return real_terminate_instance(resource_id)

    director.terminate_instance = spy_terminate_instance  # type: ignore[method-assign]

    with caplog.at_level(logging.WARNING):
        director.run()

    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []
    assert calls == [instance_id]

    resource = director.world.get_resource(instance_id)
    assert resource is not None
    assert resource.state is ResourceState.TERMINATED
    assert director.stochastic_skipped == 1
