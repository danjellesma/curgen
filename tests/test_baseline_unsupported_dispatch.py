"""Tests that the director's baseline/waste dispatchers raise on an
unsupported value instead of silently skipping.

`BaselineResource.validate_service` and `WastePattern.validate_type` are the
real gate in normal use -- an unsupported value never reaches the director
because scenario loading rejects it first. These tests bypass that gate with
`model_construct` (which skips field validators) to exercise the director's
own defensive `else` branches directly, confirming they raise ValueError
rather than log-and-skip.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from curgen.director import FluxDirector
from curgen.scenario import AccountConfig, BaselineResource, ScenarioConfig, WastePattern


def _make_director(tmp_path: Path) -> FluxDirector:
    config = ScenarioConfig(
        scenario_name="unsupported_dispatch_test",
        company="Test Corp",
        seed=42,
        simulation={
            "start_date": "2024-01-01T00:00:00",
            "duration_hours": 24,
            "accounts": [
                {"id": "123456789012", "name": "test", "regions": ["us-east-1"]},
            ],
        },
        scripted_events=[],
    )
    return FluxDirector(scenario=config, output_dir=tmp_path, scenario_path="test")


class TestUnsupportedBaselineServiceRaises:
    """_create_single_baseline_resource's unsupported-service branch."""

    def test_raises_for_unsupported_service(self, tmp_path: Path) -> None:
        director = _make_director(tmp_path)
        account = AccountConfig(id="123456789012", name="test", regions=["us-east-1"])
        # model_construct bypasses BaselineResource.validate_service, which
        # is the real gate in normal use (scenario loading rejects this
        # before the director ever sees it).
        bad_config = BaselineResource.model_construct(
            service="not_a_real_service",
            account_id=None,
            count=1,
            age_days=0,
            state="running",
            tags={},
        )
        with pytest.raises(ValueError, match="unsupported service"):
            director._create_single_baseline_resource(
                bad_config, account, "us-east-1", datetime(2024, 1, 1)
            )


class TestUnsupportedWasteTypeRaises:
    """_create_single_waste_resource's unsupported-waste-type branch."""

    def test_raises_for_unsupported_waste_type(self, tmp_path: Path) -> None:
        director = _make_director(tmp_path)
        account = AccountConfig(id="123456789012", name="test", regions=["us-east-1"])
        # model_construct bypasses WastePattern.validate_type, which is the
        # real gate in normal use.
        bad_config = WastePattern.model_construct(
            type="not_a_real_waste_type",
            account_id=None,
            count=1,
            age_days=30,
            tags={},
        )
        with pytest.raises(ValueError, match="unsupported waste type"):
            director._create_single_waste_resource(
                bad_config, account, "us-east-1", datetime(2024, 1, 1)
            )
