"""``scripts/pricing_audit.py``: the price diff rules and the lock file for ``pricing/``."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

import pricing_audit

CURRENT = {
    "services": {
        "ec2": {
            "us-east-1": {"m5.large": {"hourly_price": 0.1}},
            "eu-west-1": {"m5.large": {"hourly_price": 0.1}},
        }
    },
    "global": {"eks": {"fee": 0.5}},
    "provenance": {"offers": {"AmazonEC2": "2026-01-01"}},
}


def test_committed_pricing_files_match_the_lock_file() -> None:
    """Fails on any hand edit. Import a delivery instead: see pricing/README.md."""
    assert pricing_audit.verify_lock() == []


@pytest.fixture
def pricing_dir(tmp_path: Path) -> Path:
    for name in (
        "aws_pricing.json",
        "aws_commitments_provenance.json",
        pricing_audit.LOCK_NAME,
    ):
        shutil.copyfile(pricing_audit.PRICING_DIR / name, tmp_path / name)
    shutil.copytree(pricing_audit.PRICING_DIR / "commitments", tmp_path / "commitments")
    return tmp_path


def test_hand_edit_breaks_the_lock(pricing_dir: Path) -> None:
    path = pricing_dir / "aws_pricing.json"
    path.write_text(path.read_text().replace('"regional_per_gb": 0.01', '"regional_per_gb": 0.02'))
    errors = pricing_audit.verify_lock(pricing_dir)
    assert len(errors) == 1
    assert "aws_pricing.json is not the file that was imported" in errors[0]


def test_rate_files_are_locked_too(pricing_dir: Path) -> None:
    (pricing_dir / "commitments" / "extra.savings_plan.csv").write_text("region\n")
    path = pricing_dir / "commitments" / "ecs.savings_plan.csv"
    path.write_text(path.read_text() + "\n")
    errors = " ".join(pricing_audit.verify_lock(pricing_dir))
    assert "commitments/ecs.savings_plan.csv is not the file that was imported" in errors
    assert "commitments/extra.savings_plan.csv is not the file that was imported" in errors


def test_lock_metadata_must_match_the_files(pricing_dir: Path) -> None:
    lock_path = pricing_dir / pricing_audit.LOCK_NAME
    lock = json.loads(lock_path.read_text())
    lock["aws_pricing"]["offers"]["AmazonEC2"] = "2020-01-01"
    lock_path.write_text(json.dumps(lock))
    assert pricing_audit.verify_lock(pricing_dir) == [
        "aws_pricing: offers differs from aws_pricing.json"
    ]


def test_write_lock_replaces_one_entry_and_keeps_the_other(pricing_dir: Path) -> None:
    manifest = pricing_dir / "manifest.json"
    manifest.write_text(json.dumps({"exporter_commit": "abc", "data_snapshot": "2026-12-17T0008Z"}))
    artifact = pricing_dir / "aws_pricing.json"
    before = json.loads((pricing_dir / pricing_audit.LOCK_NAME).read_text())
    accepted = {"removed": ["ec2.*.m1.small.*"]}
    pricing_audit.write_lock(
        "aws_pricing", [artifact], json.loads(artifact.read_text()), manifest, accepted
    )
    after = json.loads((pricing_dir / pricing_audit.LOCK_NAME).read_text())
    assert after["aws_commitments"] == before["aws_commitments"]
    assert after["aws_pricing"]["exporter_commit"] == "abc"
    assert after["aws_pricing"]["data_snapshot"] == "2026-12-17T0008Z"
    assert after["aws_pricing"]["accepted_changes"] == accepted
    assert pricing_audit.verify_lock(pricing_dir) == []


@pytest.mark.parametrize(
    ("manifest", "problem"),
    [
        (None, "origin is unknown"),
        ("{", "not valid JSON"),
        ('{"exporter_commit": "abc"}', "no data_snapshot"),
        ('{"exporter_commit": "unknown", "data_snapshot": "s"}', "no exporter_commit"),
        ('{"exporter_commit": "abc-dirty", "data_snapshot": "s"}', "uncommitted changes"),
        ('{"exporter_commit": "abc", "data_snapshot": "s"}', None),
    ],
)
def test_origin_must_be_traceable(
    tmp_path: Path, manifest: str | None, problem: str | None
) -> None:
    path = tmp_path / "manifest.json"
    if manifest is not None:
        path.write_text(manifest)
    errors = pricing_audit.origin_errors(path)
    if problem is None:
        assert errors == []
    else:
        assert len(errors) == 1
        assert problem in errors[0]


def test_unchanged_and_added_prices_pass() -> None:
    candidate = json.loads(json.dumps(CURRENT))
    candidate["services"]["ec2"]["us-east-1"]["m6i.large"] = {"hourly_price": 0.2}
    candidate["provenance"]["offers"]["AmazonEC2"] = "2026-02-01"
    verdict = pricing_audit.check_changes(pricing_audit.compare_pricing(CURRENT, candidate))
    assert verdict.errors == []
    assert verdict.notes == ["prices: 1 added, 0 removed, 0 changed (0 by more than 10%)"]


def test_removed_prices_are_grouped_across_regions() -> None:
    candidate = {"services": {"ec2": {}}, "global": {}}
    changes = pricing_audit.compare_pricing(CURRENT, candidate)
    (error,) = pricing_audit.check_changes(changes).errors
    assert "3 price(s) removed" in error
    assert "'ec2.*.m5.large.hourly_price' (2)" in error
    assert "'global.eks.fee' (1)" in error
    verdict = pricing_audit.check_changes(
        changes, omitted=["global.eks.*"], allow_removed=["ec2.*.m5.*", "unused.*"]
    )
    assert verdict.errors == []
    assert verdict.accepted == {"removed": ["ec2.*.m5.*"]}


@pytest.mark.parametrize(
    ("price", "accepted"),
    [
        pytest.param(0.109, True, id="small-rise"),
        pytest.param(0.091, True, id="small-fall"),
        pytest.param(0.12, False, id="large-rise"),
        pytest.param(0.08, False, id="large-fall"),
    ],
)
def test_only_moves_beyond_the_limit_need_sign_off(price: float, accepted: bool) -> None:
    candidate = json.loads(json.dumps(CURRENT))
    candidate["services"]["ec2"]["us-east-1"]["m5.large"]["hourly_price"] = price
    changes = pricing_audit.compare_pricing(CURRENT, candidate)
    assert (pricing_audit.check_changes(changes).errors == []) is accepted
    signed_off = pricing_audit.check_changes(changes, allow_price_change=["ec2.us-east-1.*"])
    assert signed_off.errors == []


def test_a_price_that_was_zero_needs_sign_off() -> None:
    """Its relative move is undefined, so it cannot be waved through as small."""
    old, new = ({"global": {"eks": {"fee": fee}}} for fee in (0, 0.0001))
    (error,) = pricing_audit.check_changes(pricing_audit.compare_pricing(old, new)).errors
    assert "'global.eks.fee' (1, for example 0 -> 0.0001)" in error
