"""One UTC rule: no zone means UTC, offsets are converted, output is marked ``Z``."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from curgen.adjustments import CreditConfig, RefundConfig
from curgen.observers.cur2 import _ensure_utc
from curgen.scenario import SimulationConfig
from curgen.score import _load_manifest_start_time
from curgen.timestamps import format_utc

#: The same instant written four ways. It is four hours before a month boundary,
#: so an offset read as local time would move rows to another day and month.
NAIVE_START = "2024-01-31T20:00:00"
EQUIVALENT_STARTS = (
    "2024-01-31T20:00:00Z",
    "2024-02-01T01:30:00+05:30",
    "2024-01-31T12:00:00-08:00",
)
#: A POSIX TZ string 14 hours ahead, one 11 behind, and a zone with a half hour.
MACHINE_ZONES = ("UTC0", "XXX-14", "XXX+11", "Asia/Kathmandu")

SCENARIO = """
scenario_name: "UTC rule"
version: "1.0"
company: "Test Corp"
seed: 42
simulation:
  start_date: "{start}"
  duration_hours: 72
  accounts:
    - id: "100000000001"
      name: "Prod"
      regions: ["us-east-1"]
commitments:
  - type: reserved_instance
    name: "ri-m5"
    region: "us-east-1"
    instance_type: "m5.large"
    count: 1
    scope: "Region"
    payment_option: "No Upfront"
    term: "1yr"
    owner_account_id: "100000000001"
    discount_rate: "0.40"
  - type: savings_plan
    name: "sp-compute"
    offering_type: "ComputeSavingsPlans"
    hourly_commitment: "0.08"
    payment_option: "No Upfront"
    term: "1yr"
    owner_account_id: "100000000001"
    discount_rate: "0.28"
marketplace_subscriptions:
  - name: "observability"
    product_name: "Acme Observability Pro"
    seller: "Acme Monitoring, Inc."
    hourly_fee: "0.50"
    end_hour: 48
  - name: "scanner"
    product_name: "Example Scanner"
    seller: "Example Security LLC"
    monthly_fee: "100.00"
    start_hour: 2
credits:
  - name: "credit"
    amount: "2.00"
    start: 2024-01-31
    expires: 2024-02-02
refunds:
  - name: "refund"
    amount: "0.40"
    date: 2024-02-01
    account_id: "100000000001"
    product_code: "AmazonEC2"
tax:
  - tax_type: "VAT"
    rate: "0.20"
support:
  plan: business
tagging_policy:
  required_tags: ["Environment"]
  activation_days:
    Environment: 1
scripted_events:
  - hour: 0
    action: launch_instances
    count: 2
    instance_type: m5.large
    tags:
      Environment: "production"
  - hour: 12
    action: purchase_savings_plan
    name: "sp-mid-run"
    offering_type: "ComputeSavingsPlans"
    hourly_commitment: "0.05"
    payment_option: "No Upfront"
    term: "1yr"
    discount_rate: "0.28"
  - hour: 30
    action: expire_commitment
    name: "sp-compute"
anomalies:
  - name: spike
    day: 1
    hour: 3
    description: "Extra instances"
    severity: high
    events:
      - action: launch_instances
        count: 1
        instance_type: c5.xlarge
    expected_detection:
      cost_delta_per_hour: 0.17
      explanation: "one c5.xlarge"
      affected_service: ec2
      affected_team: platform
output:
  cur:
    restated_bill:
      enabled: true
"""

_STAMP = re.compile(r"_\d{8}T\d{6}Z$")
_DATETIME = re.compile(r"^\d{4}-\d\d-\d\d[T ]\d\d:")
_MARKED = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?Z(/|$)")


def _run(root: Path, *, start: str, zone: str) -> Path:
    """Run the scenario through the CLI on a machine set to ``zone``."""
    root.mkdir()
    (root / "scenario.yaml").write_text(SCENARIO.format(start=start))
    subprocess.run(
        [sys.executable, "-m", "curgen.cli", "run", "--scenario", "scenario.yaml"]
        + ["--output", "out", "--focus", "--strict", "--quiet"],
        cwd=root,
        env={**os.environ, "TZ": zone},
        check=True,
        capture_output=True,
    )
    (run_dir,) = (root / "out").iterdir()
    assert _STAMP.search(run_dir.name)
    return run_dir


def _files(run_dir: Path) -> dict[str, bytes]:
    return {
        path.relative_to(run_dir).as_posix(): path.read_bytes()
        for path in sorted(run_dir.rglob("*"))
        if path.is_file()
    }


@pytest.fixture(scope="module")
def baseline(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _run(tmp_path_factory.mktemp("utc") / "base", start=NAIVE_START, zone="UTC0")


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def test_every_json_timestamp_is_marked(baseline: Path) -> None:
    documents: dict[str, list[Any]] = {}
    for path in baseline.rglob("*.json*"):
        text = path.read_text()
        lines = text.splitlines() if path.suffix == ".jsonl" else [text]
        documents[path.relative_to(baseline).as_posix()] = [json.loads(line) for line in lines]

    assert {
        "manifest.json",
        "ground_truth/anomalies.json",
        "ground_truth/tag_truth.json",
        "ground_truth/contract_truth.json",
    } <= documents.keys()
    records = [
        record for name, lines in documents.items() if name.endswith(".jsonl") for record in lines
    ]
    assert {record["event_type"] for record in records} >= {
        "state_change",
        "hourly_checkpoint",
        "commitment_purchase",
        "commitment_expiration",
        "marketplace_charge",
        "billing_adjustment",
        "support_charge",
    }

    stamps = {
        (name, text)
        for name, lines in documents.items()
        for text in _strings(lines)
        if _DATETIME.match(text)
    }
    assert stamps
    assert sorted(item for item in stamps if not _MARKED.match(item[1])) == []


@pytest.mark.parametrize("zone", MACHINE_ZONES[1:])
def test_output_does_not_depend_on_the_machine_time_zone(
    baseline: Path, tmp_path: Path, zone: str
) -> None:
    assert _files(_run(tmp_path / "run", start=NAIVE_START, zone=zone)) == _files(baseline)


@pytest.mark.parametrize("start", EQUIVALENT_STARTS)
def test_start_with_an_offset_is_converted_to_utc(
    baseline: Path, tmp_path: Path, start: str
) -> None:
    assert _files(_run(tmp_path / "run", start=start, zone="XXX-14")) == _files(baseline)


def test_score_reads_marked_and_unmarked_manifests(tmp_path: Path) -> None:
    expected = datetime(2024, 1, 31, 20, tzinfo=UTC)
    for text in ("2024-01-31T20:00:00", "2024-01-31T20:00:00Z"):
        manifest = tmp_path / "manifest.json"
        manifest.write_text(json.dumps({"start_time": text}))
        assert _load_manifest_start_time(tmp_path, "test") == expected


def test_format_utc_converts_and_marks() -> None:
    offset = datetime.fromisoformat("2024-02-01T01:30:00.250000+05:30")
    assert format_utc(offset) == "2024-01-31T20:00:00.250000Z"
    assert format_utc(datetime(2024, 1, 31, 20)) == "2024-01-31T20:00:00Z"


def test_format_utc_keeps_dst_folds_distinct() -> None:
    """Two fall-back folds compare and hash equal but are different instants."""
    zone = ZoneInfo("America/New_York")
    first = datetime(2025, 11, 2, 1, 30, tzinfo=zone, fold=0)
    second = datetime(2025, 11, 2, 1, 30, tzinfo=zone, fold=1)
    assert first == second and hash(first) == hash(second)
    assert format_utc(first) == "2025-11-02T05:30:00Z"
    assert format_utc(second) == "2025-11-02T06:30:00Z"
    assert _ensure_utc(first) == datetime(2025, 11, 2, 5, 30, tzinfo=UTC)
    assert _ensure_utc(second) == datetime(2025, 11, 2, 6, 30, tzinfo=UTC)


def test_datetime_inputs_are_converted_to_utc() -> None:
    config = SimulationConfig(
        start_date=datetime.fromisoformat("2024-02-01T01:30:00+05:30"),
        duration_hours=1,
        accounts=[{"id": "100000000001", "name": "Prod", "regions": ["us-east-1"]}],
    )
    assert config.start_date == datetime(2024, 1, 31, 20, tzinfo=UTC)
    assert config.start_date.utcoffset() == timedelta(0)


@pytest.mark.parametrize(
    "value",
    ["2024-01-05T05:00:00+05:00", datetime.fromisoformat("2024-01-04T19:00:00-05:00")],
)
def test_date_inputs_with_an_offset_use_the_utc_day(value: object) -> None:
    credit = CreditConfig.model_validate(
        {"name": "c", "amount": 1, "start": value, "expires": value}
    )
    assert credit.start == credit.expires == date(2024, 1, 5)
    refund = RefundConfig.model_validate(
        {"name": "r", "amount": 1, "date": value, "account_id": "1", "product_code": "AmazonEC2"}
    )
    assert refund.date == date(2024, 1, 5)


def test_date_input_that_is_not_utc_midnight_is_rejected() -> None:
    # 00:00 at +05:00 is 19:00 on 4 January UTC, not 5 January.
    with pytest.raises(ValidationError, match="zero time"):
        CreditConfig.model_validate(
            {"name": "c", "amount": 1, "start": "2024-01-05T00:00:00+05:00"}
        )
