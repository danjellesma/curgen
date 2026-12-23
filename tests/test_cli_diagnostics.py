"""Anything a run silently changed or dropped is reported, recorded and fails ``--strict``."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.cli_helpers import CLIResult, read_manifest, run_cli, write_scenario

_LAUNCH = {
    "hour": 0,
    "action": "launch_instances",
    "count": 2,
    "instance_type": "t3.micro",
    "tags": {"Team": "data"},
}


def _run(
    tmp_path: Path, *flags: str, events: list[dict[str, Any]], region: str = "us-east-1"
) -> tuple[CLIResult, dict[str, Any]]:
    """Run a six-hour scenario; return the result and the manifest's diagnostics."""
    scenario = write_scenario(
        tmp_path / "scenario.yaml",
        {
            "company": "Test Corp",
            "seed": 42,
            "simulation": {
                "start_date": "2024-01-01T00:00:00",
                "duration_hours": 6,
                "accounts": [{"id": "123456789012", "name": "test", "regions": [region]}],
            },
            "scripted_events": events,
        },
    )
    result = run_cli("run", "--scenario", scenario, "--output", tmp_path / "out", *flags)
    (run_dir,) = (tmp_path / "out").iterdir()
    diagnostics: dict[str, Any] = read_manifest(run_dir)["diagnostics"]
    return result, diagnostics


#: Tag keys are user data, so ``team`` for ``Team`` cannot be rejected on load. It is only
#: noticeable when the selection comes back empty.
_ZERO_MATCH = [_LAUNCH, {"hour": 2, "action": "terminate_instances", "selector": "tag:team=data"}]
#: The second stop selects both instances, finds them stopped, and refuses each one.
_REFUSED = [
    _LAUNCH,
    {"hour": 1, "action": "stop_instances", "count": 2, "selector": "tag:Team=data"},
    {"hour": 3, "action": "stop_instances", "count": 2, "selector": "tag:Team=data"},
]


def test_clean_run_passes_strict_and_mentions_nothing(tmp_path: Path) -> None:
    result, diagnostics = _run(tmp_path, "--strict", events=_REFUSED[:2])
    assert result.code == 0
    assert result.err == ""
    assert "Scripted events:" not in result.out
    assert "Pricing fallbacks" not in result.out
    assert not any(diagnostics.values())


@pytest.mark.parametrize(("flags", "code"), [([], 0), (["--strict"], 3)])
def test_event_that_matches_nothing(tmp_path: Path, flags: list[str], code: int) -> None:
    """``--strict`` changes only the exit code: the output is still written for inspection."""
    result, diagnostics = _run(tmp_path, *flags, events=_ZERO_MATCH)
    assert result.code == code
    assert "[CURGen] WARNING" in result.err
    assert "matched no resources" in result.err
    assert ("--strict" in result.err) == (code == 3)
    assert "2 scheduled, 2 executed, 1 matched no resources, 0 refused" in result.out
    assert diagnostics == {
        "zero_match_events": [
            {"hour": 2, "action": "terminate_instances", "selector": "tag:team=data"}
        ],
        "refused_actions": [],
        "ignored_fields": [],
        "event_warnings": [],
        "pricing_fallbacks": [],
    }


def test_action_refused_by_a_selected_resource(tmp_path: Path) -> None:
    result, diagnostics = _run(tmp_path, "--strict", events=_REFUSED)
    assert result.code == 3
    assert "0 matched no resources, 2 refused on a selected resource" in result.out
    assert "2 refused actions" in result.err
    refused = diagnostics["refused_actions"]
    assert [(r["hour"], r["action"], r["resource_type"], r["state"]) for r in refused] == [
        (3, "stop_instances", "ec2", "stopped")
    ] * 2
    assert len({r["resource_id"] for r in refused}) == 2


def test_resource_with_no_price(tmp_path: Path) -> None:
    """The snapshot has no EBS prices for eu-west-4, so the volume bills at a default."""
    volume = {"hour": 0, "action": "create_volumes", "volume_type": "gp3", "size_gb": 100}
    result, diagnostics = _run(tmp_path, "--strict", events=[volume], region="eu-west-4")
    assert result.code == 3
    assert "Pricing fallback:" in result.err
    fallbacks = diagnostics["pricing_fallbacks"]
    assert ["ebs", "eu-west-4"] in [entry[:2] for entry in fallbacks]
    assert f"Pricing fallbacks: {len(fallbacks)} " in result.out


def test_quiet_silences_warnings_but_not_strict(tmp_path: Path) -> None:
    result, _ = _run(tmp_path, "-q", "--strict", events=_ZERO_MATCH)
    assert result.code == 3
    assert "WARNING" not in result.err
    assert "1 zero-match events" in result.err


def test_importing_the_cli_does_not_configure_logging() -> None:
    """Notebooks and services that import CURGen keep their own logging setup."""
    code = "import logging, curgen.cli; assert not logging.getLogger().handlers"
    subprocess.run([sys.executable, "-c", code], check=True)
