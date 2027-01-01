"""Glue run schedules, prices and the Data Catalog.

The shared lifecycle and guard modules cover creation, updates and deletion.
"""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from curgen.cli import run_simulation
from curgen.pricing import PricingLoader
from curgen.scenario import ScriptedEvent
from tests.priced_run_helpers import billed, monthly, synthetic_pricing
from tests.service_helpers import ACCOUNT, REGION, ServiceRun, make_director, run_events

SCENARIO = Path(__file__).parent.parent / "scenarios" / "teaching" / "glue_etl.yaml"

_RATES = {
    "etl_per_dpu_hour": 0.5,
    "etl_flex_per_dpu_hour": 0.3,
    "crawler_per_dpu_hour": 0.4,
    "catalog": {"storage_per_100000_objects_month": 2.0, "requests_per_million": 3.0},
}


def _dpu_hours(run: ServiceRun) -> dict[int, float]:
    """DPU-hours billed in each hour of a run that starts at midnight UTC."""
    start = run.director.scenario.simulation.start_date.replace(tzinfo=None)
    usage: dict[int, float] = {}
    for row in run.cur_rows:
        hour = int(
            (row["line_item_usage_start_date"].replace(tzinfo=None) - start).total_seconds() // 3600
        )
        usage[hour] = usage.get(hour, 0.0) + float(row["line_item_usage_amount"])
    return usage


def _job(**fields: Any) -> dict[str, Any]:
    return {"hour": 0, "action": "create_glue_jobs", "dpus": 10, **fields}


def test_each_meter_bills_its_own_usage_type_and_rate(tmp_path: Path) -> None:
    prices = synthetic_pricing(tmp_path, "glue", _RATES)
    assert billed(prices.price_glue_job("STANDARD", 900)) == [
        ("USE1-ETL-DPU-Hour", "DPU-Hour", Decimal(15), Decimal("0.5"))
    ]
    assert billed(prices.price_glue_job("FLEX", 30)) == [
        ("USE1-ETL-Flex-DPU-Hour", "DPU-Hour", Decimal("0.5"), Decimal("0.3"))
    ]
    assert billed(prices.price_glue_crawler(120)) == [
        ("USE1-Crawler-DPU-Hour", "DPU-Hour", Decimal(2), Decimal("0.4"))
    ]


def test_the_catalog_bills_from_the_first_object_and_request(tmp_path: Path) -> None:
    """AWS's free first million of each is not subtracted, like every other free tier."""
    prices = synthetic_pricing(tmp_path, "glue", _RATES)
    assert billed(prices.price_glue_catalog(1, 2)) == [
        ("USE1-Catalog-Storage", "Obj-Month", monthly(1), Decimal("0.00002")),
        ("USE1-Catalog-Request", "Request", monthly(2), Decimal("0.000003")),
    ]


@pytest.mark.parametrize(
    ("schedule", "expected"),
    [
        pytest.param({"start_hour_utc": 5, "run_minutes": 60}, {5: 10, 29: 10}, id="daily"),
        pytest.param(
            {"start_hour_utc": 22, "run_minutes": 150}, {22: 10, 23: 10, 24: 5}, id="past-midnight"
        ),
        pytest.param(
            {"start_hour_utc": 9, "run_every_hours": 8, "run_minutes": 30},
            {1: 5, 9: 5, 17: 5, 25: 5},
            id="every-eight-hours-around-the-start",
        ),
        pytest.param({"run_minutes": 60}, {24: 10}, id="created-in-its-start-hour"),
    ],
)
def test_runs_bill_only_the_hours_they_touch(
    tmp_path: Path, schedule: dict[str, int], expected: dict[int, float]
) -> None:
    run = run_events(tmp_path, [_job(**schedule)], hours=30)
    assert _dpu_hours(run) == pytest.approx(expected)
    assert run.checkpoints()[12] == 0


def test_a_run_in_progress_keeps_the_settings_it_started_with(tmp_path: Path) -> None:
    """An update applies from the next run, whether it changes the size, class or length."""
    run = run_events(
        tmp_path,
        [
            _job(start_hour_utc=2, run_every_hours=6, run_minutes=180),
            {
                "hour": 3,
                "action": "update_glue_jobs",
                "dpus": 20,
                "execution_class": "FLEX",
                "run_minutes": 60,
            },
        ],
        hours=12,
    )
    assert _dpu_hours(run) == pytest.approx({2: 10, 3: 10, 4: 10, 8: 20})
    classes = {row["line_item_usage_type"] for row in run.cur_rows}
    assert classes == {"USE1-ETL-DPU-Hour", "USE1-ETL-Flex-DPU-Hour"}


def test_an_update_in_the_hour_a_run_starts_applies_to_that_run(tmp_path: Path) -> None:
    run = run_events(
        tmp_path,
        [_job(start_hour_utc=4), {"hour": 4, "action": "update_glue_jobs", "dpus": 6}],
        hours=8,
    )
    assert _dpu_hours(run) == pytest.approx({4: 6})


def test_deleting_a_job_ends_the_run_in_progress(tmp_path: Path) -> None:
    run = run_events(
        tmp_path,
        [
            _job(start_hour_utc=2, run_minutes=240),
            {"hour": 4, "action": "delete_glue_jobs"},
        ],
        hours=8,
    )
    assert _dpu_hours(run) == pytest.approx({2: 10, 3: 10})


def test_scheduled_changes_are_recorded_with_their_own_cause(tmp_path: Path) -> None:
    """Starting, tapering and ending a run each write a record that repeats the state."""
    run = run_events(tmp_path, [_job(start_hour_utc=2, run_minutes=90)], hours=6)
    changes = [record for record in run.ground_truth if record.get("cause") == "schedule"]
    assert [(c["previous_state"], c["new_state"]) for c in changes] == [("active", "active")] * 3
    assert [c["cost_delta"] for c in changes] == pytest.approx([4.4, -2.2, -2.2])


def test_rows_carry_aws_names(tmp_path: Path) -> None:
    run = run_events(
        tmp_path,
        [
            _job(run_every_hours=1),
            _job(run_every_hours=1, execution_class="FLEX"),
            {"hour": 0, "action": "create_glue_crawlers", "run_every_hours": 1},
            {"hour": 0, "action": "create_glue_catalogs"},
        ],
        hours=3,
    )
    assert {row["line_item_operation"] for row in run.cur_rows} == {
        "Jobrun",
        "FlexJobrun",
        "CrawlerRun",
        "Storage",
        "Request",
    }
    assert {
        (row["ServiceName"], row["ServiceCategory"], row["ServiceSubcategory"])
        for row in run.focus_rows
    } == {("AWS Glue", "Analytics", "Data Processing")}
    assert {(row["SkuMeter"], row["ConsumedUnit"]) for row in run.focus_rows} == {
        ("ETL Job Usage", "DPU-Hours"),
        ("Flex ETL Job Usage", "DPU-Hours"),
        ("Crawler Usage", "DPU-Hours"),
        ("Catalog Storage", "Object-Months"),
        ("Catalog Requests", "Requests"),
    }


def test_arns_follow_the_aws_format(tmp_path: Path) -> None:
    director = make_director(tmp_path)
    prefix = f"arn:aws:glue:{REGION}:{ACCOUNT}"
    assert director.create_glue_job("etl", ACCOUNT, REGION) == f"{prefix}:job/etl"
    assert director.create_glue_crawler("lake", ACCOUNT, REGION) == f"{prefix}:crawler/lake"
    assert director.create_glue_catalog(ACCOUNT, REGION) == f"{prefix}:catalog"


@pytest.mark.parametrize(
    ("action", "fields", "message"),
    [
        ("create_glue_jobs", {"dpus": 1}, "dpus must be at least 2"),
        ("update_glue_jobs", {"dpus": 1}, "dpus must be at least 2"),
        ("create_glue_crawlers", {"run_minutes": 9}, "run_minutes must be at least 10"),
        ("update_glue_crawlers", {"run_minutes": 9}, "run_minutes must be at least 10"),
        ("create_glue_jobs", {"run_every_hours": 1, "run_minutes": 61}, "would overlap"),
        ("create_glue_jobs", {"run_every_hours": 5}, "run_every_hours"),
        ("create_glue_jobs", {"start_hour_utc": 24}, "start_hour_utc"),
        ("create_glue_jobs", {"execution_class": "SPOT"}, "execution_class"),
        ("create_glue_jobs", {"job_name": ""}, "job_name"),
        ("create_glue_catalogs", {"stored_objects": -1}, "stored_objects"),
    ],
)
def test_runs_aws_would_not_start_are_rejected(
    action: str, fields: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValidationError, match=message):
        ScriptedEvent.model_validate({"hour": 0, "action": action, **fields})


def test_an_update_that_would_overlap_runs_is_refused(tmp_path: Path) -> None:
    """Only the run length is given, so the clash shows once the job is known."""
    run = run_events(
        tmp_path,
        [
            _job(run_every_hours=2),
            {"hour": 1, "action": "update_glue_jobs", "run_minutes": 121},
        ],
        hours=4,
    )
    assert [refusal["action"] for refusal in run.director.refused_actions] == ["update_glue_jobs"]
    assert _dpu_hours(run) == pytest.approx({2: 10})


def _run_cli(
    tmp_path: Path, region: str, events: list[dict[str, Any]], *, strict: bool = True
) -> tuple[int, Path]:
    """Run ``events`` in ``region`` from the CLI; return its exit code and output root."""
    scenario = tmp_path / "scenario.yaml"
    scenario.write_text(
        yaml.safe_dump(
            {
                "seed": 1,
                "company": "test-company",
                "simulation": {
                    "start_date": "2026-06-01T00:00:00",
                    "duration_hours": 4,
                    "accounts": [{"id": ACCOUNT, "name": "a", "regions": [region]}],
                },
                "scripted_events": events,
            }
        )
    )
    out = tmp_path / "out"
    return run_simulation(str(scenario), str(out), strict=strict, progress=False, quiet=True), out


def test_a_region_without_flex_reports_a_pricing_fallback(tmp_path: Path) -> None:
    """Fifteen regions sell no Flex jobs, so the rate used there is not AWS's."""
    event = _job(execution_class="FLEX", run_every_hours=1)
    code, out = _run_cli(tmp_path, "ca-west-1", [event])
    (manifest,) = out.glob("*/manifest.json")
    assert code == 3
    assert "etl_flex_per_dpu_hour" in manifest.read_text()


def test_a_standard_job_in_that_region_reports_nothing(tmp_path: Path) -> None:
    code, _ = _run_cli(tmp_path, "ca-west-1", [_job(run_every_hours=1)])
    assert code == 0


def test_a_second_catalog_in_one_region_is_a_load_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    create = {"action": "create_glue_catalogs"}
    code, _ = _run_cli(tmp_path, REGION, [{"hour": 0, **create}, {"hour": 2, **create}])
    assert code != 0
    message = capsys.readouterr().err
    assert "already created at hour 0. An account has one per region" in message


def test_the_teaching_scenario_costs_what_its_header_says(tmp_path: Path) -> None:
    code = run_simulation(str(SCENARIO), str(tmp_path), strict=True, progress=False, quiet=True)
    assert code == 0
    (truth,) = tmp_path.glob("*/ground_truth")
    records = [
        json.loads(line)
        for path in sorted(truth.glob("*.jsonl"))
        for line in path.read_text().splitlines()
    ]
    hourly = {
        record["hour"]: record["total_expected_cost"]
        for record in records
        if record["event_type"] == "hourly_checkpoint"
    }
    small = PricingLoader().get_glue_catalog_hourly_price(2_000_000, 10_000_000)
    large = PricingLoader().get_glue_catalog_hourly_price(4_000_000, 10_000_000)
    expected = {
        12: small,
        25: small + 8.80,
        26: small + 4.40,
        27: small + 0.22,
        28: small + 4.40,
        33: small + 0.22,
        97: small + 5.80,
        98: small + 2.90,
        129: small,
        145: large + 5.80,
        201: large,
        202: large + 4.40,
        213: large + 4.40,
        214: large,
        244: large + 4.40,
        270: 0,
    }
    assert {hour: hourly[hour] for hour in expected} == pytest.approx(expected)

    (anomaly,) = json.loads((truth / "anomalies.json").read_text())
    assert anomaly["observed"]["cost_delta_per_hour"] == pytest.approx(4.40)
    assert anomaly["observed"]["ended_at"] == "2026-06-09T22:00:00Z"
