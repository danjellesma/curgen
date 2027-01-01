"""Athena query and capacity reservation pricing, sizes and names.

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
from tests.service_helpers import ACCOUNT, REGION, make_director, run_events

SCENARIO = Path(__file__).parent.parent / "scenarios" / "teaching" / "athena_queries.yaml"


@pytest.mark.parametrize("tb", [0, 0.5, 1500])
def test_queries_bill_an_hours_share_of_the_data_scanned(tmp_path: Path, tb: float) -> None:
    prices = synthetic_pricing(tmp_path, "athena", {"data_scanned_per_tb": 6.0})
    assert billed(prices.price_athena_workgroup(tb)) == [
        ("USE1-DataScannedInTB", "Terabytes", monthly(tb), Decimal("6.0"))
    ]


def test_reserved_capacity_bills_every_dpu_every_hour(tmp_path: Path) -> None:
    prices = synthetic_pricing(tmp_path, "athena", {"capacity_per_dpu_hour": 0.4})
    assert billed(prices.price_athena_capacity_reservation(24)) == [
        ("USE1-ReservedCapacityInDPUHours", "DPU-Hour", Decimal(24), Decimal("0.4"))
    ]


def test_athena_rows_leave_the_operation_blank(tmp_path: Path) -> None:
    """AWS publishes no operation for either meter."""
    run = run_events(
        tmp_path,
        [
            {"hour": 0, "action": "create_athena_workgroups", "monthly_tb_scanned": 730},
            {"hour": 0, "action": "create_athena_capacity_reservations", "dpus": 4},
        ],
        hours=3,
    )
    assert {row["line_item_operation"] or "" for row in run.cur_rows} == {""}
    assert {
        (row["ServiceName"], row["ServiceCategory"], row["ServiceSubcategory"], row["SkuMeter"])
        for row in run.focus_rows
    } == {
        ("Amazon Athena", "Analytics", "Data Processing", "Data Scanned"),
        ("Amazon Athena", "Analytics", "Data Processing", "Reserved Capacity"),
    }
    assert {row["ConsumedUnit"] for row in run.focus_rows} == {"TB", "DPU-Hours"}


def test_arns_follow_the_aws_format(tmp_path: Path) -> None:
    director = make_director(tmp_path)
    prefix = f"arn:aws:athena:{REGION}:{ACCOUNT}"
    assert director.create_athena_workgroup("bi", ACCOUNT, REGION) == f"{prefix}:workgroup/bi"
    assert (
        director.create_athena_capacity_reservation("bi", ACCOUNT, REGION)
        == f"{prefix}:capacity-reservation/bi"
    )


@pytest.mark.parametrize("verb", ["create", "update"])
@pytest.mark.parametrize("dpus", [1, 2, 5, 23])
def test_a_reservation_size_aws_does_not_sell_is_rejected(verb: str, dpus: int) -> None:
    with pytest.raises(ValidationError, match="at least 4 and a multiple of 4"):
        ScriptedEvent(hour=0, action=f"{verb}_athena_capacity_reservations", dpus=dpus)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("workgroup_name", "has space"),
        ("workgroup_name", "a" * 129),
        ("reservation_name", "slash/name"),
        ("monthly_tb_scanned", -1),
        ("monthly_tb_scanned", float("inf")),
    ],
)
def test_values_athena_would_refuse_are_rejected(field: str, value: Any) -> None:
    with pytest.raises(ValidationError, match=field):
        ScriptedEvent.model_validate(
            {"hour": 0, "action": "create_athena_workgroups", field: value}
        )


def _diagnostics(tmp_path: Path, region: str, *, strict: bool) -> tuple[int, dict[str, Any]]:
    """Run a capacity reservation in ``region`` from the CLI; return its exit code and manifest."""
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
                "scripted_events": [
                    {"hour": 0, "action": "create_athena_capacity_reservations", "dpus": 4}
                ],
            }
        )
    )
    code = run_simulation(
        str(scenario), str(tmp_path / "out"), strict=strict, progress=False, quiet=True
    )
    (manifest,) = (tmp_path / "out").glob("*/manifest.json")
    return code, json.loads(manifest.read_text())


def test_a_region_without_reservations_reports_a_pricing_fallback(tmp_path: Path) -> None:
    """Six regions sell no reserved capacity, so the rate used there is not AWS's."""
    code, manifest = _diagnostics(tmp_path, "il-central-1", strict=True)
    assert code == 3
    assert "capacity_per_dpu_hour" in json.dumps(manifest)


def test_a_region_with_reservations_reports_nothing(tmp_path: Path) -> None:
    code, _ = _diagnostics(tmp_path, "eu-west-1", strict=True)
    assert code == 0


def test_the_teaching_scenario_costs_what_its_header_says(tmp_path: Path) -> None:
    """Hourly cost of each phase, including the scan being fixed after six hours."""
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
    prices = PricingLoader()
    scan = prices.get_athena_workgroup_hourly_price
    reserve = prices.get_athena_capacity_reservation_hourly_price
    expected = {
        90: scan(40) + scan(1500) + scan(2),
        100: scan(40) + scan(2) + reserve(24),
        170: scan(40) + scan(2) + reserve(32),
        202: scan(1500) + scan(2) + reserve(32),
        207: scan(1500) + scan(2) + reserve(32),
        208: scan(40) + scan(2) + reserve(32),
        241: scan(40) + scan(2) + scan(1500),
        270: scan(40) + scan(1500),
    }
    assert {hour: hourly[hour] for hour in expected} == pytest.approx(expected)
