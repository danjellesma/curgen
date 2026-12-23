"""The director raises on a baseline or waste kind it cannot create.

Scenario loading normally rejects these first. ``model_construct`` skips that validation,
to show that if the two lists drift apart a resource is not silently left out of the bill.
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


_ACCOUNT = AccountConfig(id="123456789012", name="test", regions=["us-east-1"])


def test_unsupported_service(tmp_path: Path) -> None:
    config = BaselineResource.model_construct(service="not_a_real_service", tags={})
    with pytest.raises(ValueError, match="unsupported service 'not_a_real_service'"):
        _make_director(tmp_path)._create_single_baseline_resource(
            config, _ACCOUNT, "us-east-1", datetime(2024, 1, 1)
        )


def test_unsupported_waste_type(tmp_path: Path) -> None:
    config = WastePattern.model_construct(type="not_a_real_waste_type", tags={})
    with pytest.raises(ValueError, match="unsupported waste type 'not_a_real_waste_type'"):
        _make_director(tmp_path)._create_single_waste_resource(
            config, _ACCOUNT, "us-east-1", datetime(2024, 1, 1)
        )
