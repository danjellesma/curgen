"""``line_item_iam_principal``: who called an Amazon Bedrock endpoint."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from curgen.cli import run_simulation
from curgen.cur2_files import read_cur2_table
from curgen.input_fields import missing_update_fields
from curgen.scenario import ScriptedEvent, load_scenario
from tests.service_helpers import ServiceRun, run_events

USER = "arn:aws:iam::123456789012:user/research"
ROLE_V1 = "arn:aws:sts::123456789012:assumed-role/assistant-v1/prod"
ROLE_V2 = "arn:aws:sts::123456789012:assumed-role/assistant-v2/prod"


def _create(name: str = "chat", hour: int = 0, **fields: Any) -> dict[str, Any]:
    return {
        "hour": hour,
        "action": "create_bedrock_endpoints",
        "endpoint_name": name,
        "hourly_input_tokens": 400_000,
        "hourly_output_tokens": 50_000,
        **fields,
    }


def _update(hour: int, **fields: Any) -> dict[str, Any]:
    return {
        "hour": hour,
        "action": "update_bedrock_endpoints",
        "selector": "endpoint_name=chat",
        **fields,
    }


def _callers(run: ServiceRun) -> dict[int, set[str | None]]:
    callers: dict[int, set[str | None]] = {}
    for row in run.cur_rows:
        hour = row["line_item_usage_start_date"].hour
        callers.setdefault(hour, set()).add(row["line_item_iam_principal"])
    return callers


def test_rows_name_the_caller_of_each_hour(tmp_path: Path) -> None:
    run = run_events(
        tmp_path,
        [
            _create(iam_principal=ROLE_V1),
            {"hour": 0, "action": "create_s3_buckets", "bucket_name": "b", "storage_gb": 10},
            _update(3, iam_principal=ROLE_V2),
        ],
        hours=5,
    )
    bedrock = [r for r in run.cur_rows if r["line_item_product_code"] == "AmazonBedrock"]
    others = [r for r in run.cur_rows if r["line_item_product_code"] != "AmazonBedrock"]
    assert others and all(row["line_item_iam_principal"] is None for row in others)
    by_hour = {
        hour: {
            row["line_item_iam_principal"]
            for row in bedrock
            if row["line_item_usage_start_date"].hour == hour
        }
        for hour in range(1, 5)
    }
    assert by_hour == {1: {ROLE_V1}, 2: {ROLE_V1}, 3: {ROLE_V2}, 4: {ROLE_V2}}


def test_naming_a_caller_changes_no_cost_or_row(tmp_path: Path) -> None:
    """The principal is attribution only, in CUR 2.0, FOCUS and the checkpoints."""
    named = run_events(
        tmp_path / "named",
        [_create(iam_principal=ROLE_V1), _update(2, iam_principal=ROLE_V2)],
        hours=5,
    )
    plain = run_events(tmp_path / "plain", [_create()], hours=5)
    assert all(row["line_item_iam_principal"] is None for row in plain.cur_rows)
    stripped = [{**row, "line_item_iam_principal": None} for row in named.cur_rows]
    assert stripped == plain.cur_rows
    assert named.focus_rows == plain.focus_rows
    assert named.checkpoints() == plain.checkpoints()


def test_ground_truth_records_a_caller_change_with_no_cost(tmp_path: Path) -> None:
    run = run_events(
        tmp_path, [_create(iam_principal=ROLE_V1), _update(2, iam_principal=ROLE_V2)], hours=4
    )
    changes = [r for r in run.ground_truth if r["event_type"] == "state_change"]
    assert [r["iam_principal"] for r in changes] == [ROLE_V1, ROLE_V1, ROLE_V2]
    assert changes[-1]["cost_delta"] == 0.0
    assert changes[-1]["timestamp"] == "2024-01-15T02:00:00Z"


def test_a_reused_endpoint_name_keeps_each_owners_caller(tmp_path: Path) -> None:
    """Both endpoints share a resource ID; the rows still name their own caller."""
    run = run_events(
        tmp_path,
        [
            _create(iam_principal=USER),
            {
                "hour": 2,
                "action": "delete_bedrock_endpoints",
                "selector": "endpoint_name=chat",
            },
            _create(hour=4, iam_principal=ROLE_V1),
        ],
        hours=7,
    )
    assert len({row["line_item_resource_id"] for row in run.cur_rows}) == 1
    callers = _callers(run)
    assert callers[1] == {USER}
    assert callers[6] == {ROLE_V1}


@pytest.mark.parametrize("ground_truth", [True, False])
def test_daily_rows_split_on_the_caller(tmp_path: Path, ground_truth: bool) -> None:
    """One day with two callers is two rows per token kind, never one with a lost caller."""
    scenario = tmp_path / "scenario.yaml"
    scenario.write_text(
        f"""
seed: 1
company: test-company
simulation:
  start_date: "2024-01-15T00:00:00"
  duration_hours: 24
  accounts: [{{id: "123456789012", name: prod, regions: [us-east-1]}}]
demand: {{enabled: false}}
scripted_events:
  - {{hour: 0, action: create_bedrock_endpoints, endpoint_name: chat,
     hourly_input_tokens: 1000000, hourly_output_tokens: 0, iam_principal: "{ROLE_V1}"}}
  - {{hour: 0, action: create_bedrock_endpoints, endpoint_name: batch,
     hourly_input_tokens: 1000000, hourly_output_tokens: 0}}
  - {{hour: 6, action: update_bedrock_endpoints, selector: "endpoint_name=chat",
     iam_principal: "{ROLE_V2}"}}
"""
    )
    output = tmp_path / "out"
    code = run_simulation(
        str(scenario),
        str(output),
        progress=False,
        quiet=True,
        strict=True,
        ground_truth=ground_truth,
        cur_granularity="daily",
    )
    assert code == 0
    (run_dir,) = output.iterdir()
    rows = read_cur2_table(run_dir).to_pylist()
    identities = {(r["identity_line_item_id"], r["identity_time_interval"]) for r in rows}
    assert len(identities) == len(rows)
    usage = {
        (row["line_item_resource_id"].rpartition("/")[2], row["line_item_iam_principal"]): row[
            "line_item_usage_amount"
        ]
        for row in rows
        if row["line_item_usage_amount"]
    }
    # Billing starts at hour 1: five hours before the change, eighteen from it.
    total = usage[("batch", None)]
    assert usage == {
        ("batch", None): pytest.approx(total),
        ("chat", ROLE_V1): pytest.approx(total * 5 / 23),
        ("chat", ROLE_V2): pytest.approx(total * 18 / 23),
    }


def test_demand_changes_keep_the_caller_in_ground_truth(tmp_path: Path) -> None:
    """The fast path for demand records writes the same fields as every other record."""
    teaching = Path(__file__).parent.parent / "scenarios" / "teaching" / "cost_categories.yaml"
    assert load_scenario(teaching).demand is not None
    assert run_simulation(str(teaching), str(tmp_path), progress=False, quiet=True) == 0
    records = [
        json.loads(line)
        for path in tmp_path.glob("*/ground_truth/ground_truth_*.jsonl")
        for line in path.read_text().splitlines()
    ]
    demand = [r for r in records if r.get("cause") == "demand" and r["resource_type"] == "bedrock"]
    assert demand
    assert all(record["iam_principal"].startswith("arn:aws:") for record in demand)
    assert not any("iam_principal" in r for r in records if r.get("resource_type") != "bedrock")


@pytest.mark.parametrize(
    "arn",
    [
        USER,
        ROLE_V1,
        "arn:aws:iam::123456789012:role/service-role/app",
        "arn:aws-us-gov:iam::123456789012:role/app",
    ],
)
def test_documented_principal_arns_are_accepted(arn: str) -> None:
    assert ScriptedEvent(**_create(iam_principal=arn)).iam_principal == arn


@pytest.mark.parametrize(
    "arn",
    [
        "",
        "research",
        "arn:aws:iam::123:user/research",
        "arn:aws:iam::123456789012:group/admins",
        "arn:aws:sts::123456789012:assumed-role/no-session",
        "arn:aws:iam::123456789012:user/",
        USER + "\n",
        USER + " x",
    ],
)
def test_other_principals_fail_at_load(arn: str) -> None:
    with pytest.raises(ValidationError, match="iam_principal"):
        ScriptedEvent(**_create(iam_principal=arn))


def test_changing_only_the_caller_is_a_real_update() -> None:
    assert not missing_update_fields(ScriptedEvent(**_update(1, iam_principal=USER)))
    assert "iam_principal" in missing_update_fields(ScriptedEvent(**_update(1)))
