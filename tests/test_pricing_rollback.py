"""``scripts/rollback_pricing.py`` and ``scripts/compare_pricing.py``, on temporary files only.

Rollback overwrites the price file every bill is computed from, so what matters is that a bad
source changes nothing and that a good one leaves the old prices recoverable. The comparison's
exit code is what stops an update for review.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

import compare_pricing
import rollback_pricing


def _artifact(price: float) -> dict[str, Any]:
    return {
        "version": "2.0.0",
        "last_updated": "2026-01-01",
        "services": {"ec2": {"us-east-1": {"m5.large": {"hourly_price": price}}}},
    }


def _run(module: Any, monkeypatch: pytest.MonkeyPatch, *argv: str | Path) -> int:
    """Run a script's ``main`` and return its exit code."""
    monkeypatch.setattr(sys, "argv", ["script", *map(str, argv)])
    try:
        module.main()
    except SystemExit as exc:
        assert isinstance(exc.code, int)
        return exc.code
    return 0


# --------------------------------------------------------------------------- rollback


@pytest.fixture
def pricing_dir(tmp_path: Path) -> Path:
    """A live price file, two dated snapshots, and a backup an earlier rollback made."""
    root = tmp_path / "pricing"
    root.mkdir()
    for age, (name, price) in enumerate(
        [
            ("aws_pricing.json", 9.0),
            ("aws_pricing_backup_20260301_000000.json", 8.0),
            ("aws_pricing_2026-02-01.json", 2.0),
            ("aws_pricing_2026-01-01.json", 1.0),
        ]
    ):
        path = root / name
        path.write_text(json.dumps(_artifact(price)))
        os.utime(path, (1_000_000 - age, 1_000_000 - age))
    return root


def _live_price(pricing_dir: Path) -> float:
    data = json.loads((pricing_dir / "aws_pricing.json").read_text())
    price: float = data["services"]["ec2"]["us-east-1"]["m5.large"]["hourly_price"]
    return price


def _new_backups(pricing_dir: Path) -> list[Path]:
    return [
        path
        for path in pricing_dir.glob("aws_pricing_backup_*.json")
        if path.name != "aws_pricing_backup_20260301_000000.json"
    ]


@pytest.mark.parametrize(
    ("options", "price"),
    [
        pytest.param([], 2.0, id="latest-snapshot-never-a-backup"),
        pytest.param(["--date", "2026-01-01"], 1.0, id="by-date"),
    ],
)
def test_rollback_restores_a_snapshot_and_keeps_the_old_prices(
    pricing_dir: Path, monkeypatch: pytest.MonkeyPatch, options: list[str], price: float
) -> None:
    live = (pricing_dir / "aws_pricing.json").read_bytes()
    assert _run(rollback_pricing, monkeypatch, "--pricing-dir", pricing_dir, *options) == 0
    assert _live_price(pricing_dir) == price
    (backup,) = _new_backups(pricing_dir)
    assert backup.read_bytes() == live


def test_rollback_without_a_backup(pricing_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert _run(rollback_pricing, monkeypatch, "--pricing-dir", pricing_dir, "--no-backup") == 0
    assert _live_price(pricing_dir) == 2.0
    assert _new_backups(pricing_dir) == []


@pytest.mark.parametrize(
    "source",
    [
        pytest.param("{", id="truncated-json"),
        pytest.param('{"services": {"ec2": {}}}', id="no-version"),
        pytest.param('{"version": "2.0.0"}', id="no-services-key"),
        pytest.param('{"version": "2.0.0", "services": {}}', id="no-services"),
    ],
)
def test_rollback_refuses_a_bad_source_and_changes_nothing(
    pricing_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text(source)
    argv = ["--pricing-dir", pricing_dir, "--file", bad]
    assert _run(rollback_pricing, monkeypatch, *argv) == 1
    assert _live_price(pricing_dir) == 9.0
    assert _new_backups(pricing_dir) == []


def test_rollback_without_a_matching_snapshot_changes_nothing(
    pricing_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for options in (["--date", "2020-01-01"], ["--file", tmp_path / "absent.json"]):
        assert _run(rollback_pricing, monkeypatch, "--pricing-dir", pricing_dir, *options) == 1
    for snapshot in pricing_dir.glob("aws_pricing_2026-*.json"):
        snapshot.unlink()
    assert _run(rollback_pricing, monkeypatch, "--pricing-dir", pricing_dir) == 1
    assert _live_price(pricing_dir) == 9.0


# --------------------------------------------------------------------------- comparison


def _compare(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, old: Any, new: Any, *options: str
) -> int:
    paths = [tmp_path / "old.json", tmp_path / "new.json"]
    for path, data in zip(paths, (old, new), strict=True):
        path.write_text(json.dumps(data))
    return _run(compare_pricing, monkeypatch, *paths, *options)


@pytest.mark.parametrize(
    ("service", "new_price", "options", "code"),
    [
        pytest.param("ec2", 1.0, [], 0, id="unchanged"),
        pytest.param("ec2", 1.09, [], 0, id="below-the-threshold"),
        pytest.param("ec2", 1.2, [], 2, id="rise"),
        pytest.param("ec2", 0.8, [], 2, id="fall"),
        pytest.param("ec2", 1.2, ["--threshold", "25"], 0, id="raised-threshold"),
        pytest.param("kms", 2.0, [], 0, id="minor-service"),
    ],
)
def test_comparison_exit_code_asks_for_review(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    service: str,
    new_price: float,
    options: list[str],
    code: int,
) -> None:
    """Exit 2 only when a major service moves by at least the threshold, in either direction."""
    old, new = (
        {"services": {service: {"us-east-1": {"x": {"hourly_price": price}}}}}
        for price in (1.0, new_price)
    )
    assert _compare(tmp_path, monkeypatch, old, new, *options) == code


def test_comparison_summary_counts_global_prices_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    old = {**_artifact(1.0), "global": {"eks": {"fee": 1.0}}}
    new = {**_artifact(1.3), "global": {"eks": {"fee": 1.6}}}
    assert _compare(tmp_path, monkeypatch, old, new, "--json") == 2
    summary = json.loads(capsys.readouterr().out)
    assert summary["by_service"] == {"ec2": 1, "global": 1}
    assert summary["by_magnitude"] == {"CRITICAL": 1, "HIGH": 1, "MEDIUM": 0, "LOW": 0}
    assert summary["major_service_changes"] == 1


def test_comparison_of_an_unreadable_file_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    good, bad = tmp_path / "good.json", tmp_path / "bad.json"
    good.write_text(json.dumps(_artifact(1.0)))
    bad.write_text("{")
    assert _run(compare_pricing, monkeypatch, good, bad) == 1
    assert _run(compare_pricing, monkeypatch, good, tmp_path / "absent.json") == 1
