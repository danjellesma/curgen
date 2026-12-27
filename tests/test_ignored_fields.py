"""Every field a scenario declares but the simulation never reads is reported."""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from curgen.input_fields import (
    ACTION_FIELDS,
    BASELINE_COMMON_FIELDS,
    BASELINE_SERVICE_FIELDS,
    UNIVERSAL_EVENT_FIELDS,
    WASTE_COMMON_FIELDS,
    WASTE_TYPE_FIELDS,
    collect_ignored_fields,
)
from curgen.scenario import (
    VALID_ACTIONS,
    BaselineResource,
    ScenarioConfig,
    ScenarioValidationError,
    ScriptedEvent,
    WastePattern,
    load_scenario,
)
from tests.cli_helpers import read_manifest, run_cli, write_scenario

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CORE_PATH = PROJECT_ROOT / "src" / "curgen" / "director" / "core.py"
SCENARIOS_DIR = PROJECT_ROOT / "scenarios"
SCENARIO_FILES = sorted(p for p in SCENARIOS_DIR.rglob("*.yaml") if p.name != "catalog.yaml")


def _raw_scenario(**sections: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "company": "Test Corp",
        "seed": 42,
        "simulation": {
            "start_date": "2024-01-01T00:00:00Z",
            "duration_hours": 6,
            "accounts": [{"id": "123456789012", "name": "test", "regions": ["us-east-1"]}],
        },
    }
    return {**base, **sections}


def _scenario(**sections: Any) -> ScenarioConfig:
    return ScenarioConfig.model_validate(_raw_scenario(**sections))


# --------------------------------------------------------------------------- load errors


def test_unknown_baseline_and_waste_keys_are_load_errors() -> None:
    with pytest.raises(ValidationError, match="instance_tpye"):
        BaselineResource(service="rds", instance_tpye="db.r5.large")
    with pytest.raises(ValidationError, match="node_typo"):
        WastePattern(type="stopped_instances", node_typo="cache.r5.large")


def test_unknown_baseline_key_error_names_the_location(tmp_path: Path) -> None:
    path = write_scenario(
        tmp_path / "scenario.yaml",
        _raw_scenario(baseline={"resources": [{"service": "rds", "instance_tpye": "db.r5.large"}]}),
    )
    with pytest.raises(ScenarioValidationError) as excinfo:
        load_scenario(str(path))
    message = str(excinfo.value)
    assert "baseline.resources.0.instance_tpye" in message


@pytest.mark.parametrize("state", ["halted", "running-ish", "RUNNING"])
def test_bad_baseline_state_is_a_load_error_listing_valid_values(state: str) -> None:
    with pytest.raises(ValidationError) as excinfo:
        BaselineResource(service="ec2", state=state)
    message = str(excinfo.value)
    for valid in ("running", "active", "available", "in-use", "stopped"):
        assert valid in message


# --------------------------------------------------------------------------- state annotations


@pytest.mark.parametrize("state", ["running", "active", "available", "in-use"])
def test_baseline_state_annotations_are_accepted_on_any_service(state: str) -> None:
    scenario = _scenario(
        baseline={"resources": [{"service": "s3", "state": state}]},
    )
    assert collect_ignored_fields(scenario) == []


@pytest.mark.parametrize(
    ("service", "fields", "ignored"),
    [
        ("ec2", {"instance_type": "t3.micro", "state": "stopped"}, []),
        ("rds", {"db_instance_class": "db.r5.large", "state": "stopped"}, []),
        (
            "s3",
            {"state": "stopped"},
            [{"location": "baseline.resources[0]", "field": "state"}],
        ),
        (
            "rds",
            {"instance_type": "db.r5.large"},
            [{"location": "baseline.resources[0]", "field": "instance_type"}],
        ),
    ],
)
def test_stopped_and_service_fields_are_checked_per_service(
    service: str, fields: dict[str, Any], ignored: list[dict[str, str]]
) -> None:
    scenario = _scenario(baseline={"resources": [{"service": service, **fields}]})
    assert collect_ignored_fields(scenario) == ignored


# --------------------------------------------------------------------------- collections


def test_every_kind_of_ignored_field_is_collected_in_scenario_order() -> None:
    scenario = _scenario(
        growth_curve={"type": "linear", "growth_rate": 0.1},
        tech_mix={"ec2": 1.0},
        scripted_events=[
            {
                "hour": 0,
                "action": "update_ecs_services",
                "cpu": "1024",
                "bogus": 1,
            }
        ],
        baseline={
            "resources": [
                {"service": "rds", "instance_type": "db.r5.large"},
                {"service": "s3", "state": "stopped"},
            ],
            "waste": [{"type": "stopped_instances", "node_type": "cache.r5.large"}],
        },
    )
    assert collect_ignored_fields(scenario) == [
        {"location": "scenario", "field": "growth_curve"},
        {"location": "scenario", "field": "tech_mix"},
        {"location": "scripted event at hour 0 (update_ecs_services)", "field": "bogus"},
        {"location": "scripted event at hour 0 (update_ecs_services)", "field": "cpu"},
        {"location": "baseline.resources[0]", "field": "instance_type"},
        {"location": "baseline.resources[1]", "field": "state"},
        {"location": "baseline.waste[0]", "field": "node_type"},
    ]


def test_clean_scenario_reports_no_ignored_fields() -> None:
    scenario = _scenario(
        scripted_events=[
            {
                "hour": 0,
                "action": "launch_instances",
                "count": 1,
                "instance_type": "t3.micro",
                "tags": {"Team": "data"},
            }
        ],
        baseline={
            "resources": [
                {
                    "service": "ec2",
                    "instance_type": "t3.micro",
                    "state": "active",
                    "tags": {"Team": "data"},
                }
            ],
            "waste": [{"type": "stopped_instances", "instance_type": "t3.large"}],
        },
    )
    assert collect_ignored_fields(scenario) == []


def test_compiled_pattern_and_anomaly_fields_are_not_reported(tmp_path: Path) -> None:
    path = write_scenario(
        tmp_path / "scenario.yaml",
        {
            "company": "Test Corp",
            "seed": 42,
            "simulation": {
                "start_date": "2024-01-01T00:00:00Z",
                "duration_hours": 48,
                "accounts": [{"id": "123456789012", "name": "test", "regions": ["us-east-1"]}],
            },
            "patterns": [
                {
                    "name": "daily-launch",
                    "schedule": "daily 00:00-23:00",
                    "actions_on_start": [
                        {
                            "action": "launch_instances",
                            "count": 1,
                            "instance_type": "t3.micro",
                        }
                    ],
                    "actions_on_end": [],
                }
            ],
            "anomalies": [
                {
                    "name": "spike",
                    "day": 1,
                    "hour": 0,
                    "description": "spike",
                    "severity": "medium",
                    "events": [
                        {
                            "action": "launch_instances",
                            "count": 1,
                            "instance_type": "m5.large",
                        }
                    ],
                }
            ],
        },
    )
    scenario = load_scenario(str(path))
    assert collect_ignored_fields(scenario) == []


# --------------------------------------------------------------------------- CLI and dry run


def test_ignored_fields_fail_strict_and_are_in_the_manifest(tmp_path: Path) -> None:
    scenario = write_scenario(
        tmp_path / "scenario.yaml",
        _raw_scenario(
            scripted_events=[{"hour": 0, "action": "update_ecs_services", "cpu": "1024"}],
            baseline={"resources": [{"service": "rds", "instance_type": "db.r5.large"}]},
        ),
    )
    result = run_cli("run", "--scenario", scenario, "--output", tmp_path / "plain")
    assert result.code == 0
    assert "Ignored fields: 2" in result.out
    (run_dir,) = (tmp_path / "plain").iterdir()
    diagnostics = read_manifest(run_dir)["diagnostics"]
    assert diagnostics["ignored_fields"] == [
        {"location": "scripted event at hour 0 (update_ecs_services)", "field": "cpu"},
        {"location": "baseline.resources[0]", "field": "instance_type"},
    ]

    strict = run_cli("run", "--scenario", scenario, "--output", tmp_path / "strict", "--strict")
    assert strict.code == 3
    assert "2 ignored fields" in strict.err
    assert "see warnings above and manifest.json" in strict.err


_WINDOW = [9, 17]


@pytest.mark.parametrize(
    ("demand", "locations"),
    [
        ({"business_hours_utc": _WINDOW}, ["demand"]),
        ({"business_hours_utc": _WINDOW, "cadence": {"profile": "none"}}, []),
        ({"business_hours_utc": _WINDOW, "enabled": False}, []),
        ({"cadence": {"profile": "business"}}, []),
        ({"overrides": {"sqs": {"business_hours_utc": _WINDOW}}}, ["demand.overrides.sqs"]),
        ({"overrides": {"sqs": {"business_hours_utc": _WINDOW, "cadence": "none"}}}, []),
        (
            {
                "cadence": {"profile": "none"},
                "overrides": {"sqs": {"business_hours_utc": _WINDOW, "cadence": "business"}},
            },
            ["demand.overrides.sqs"],
        ),
        # The override falls back to the account's window, so that window is read.
        ({"business_hours_utc": _WINDOW, "overrides": {"sqs": {"cadence": "none"}}}, []),
        # It brings its own window, so nothing reads the account's.
        (
            {
                "business_hours_utc": _WINDOW,
                "overrides": {"sqs": {"cadence": "none", "business_hours_utc": [1, 5]}},
            },
            ["demand"],
        ),
    ],
)
def test_business_hours_utc_is_reported_only_when_no_curve_reads_it(
    demand: dict[str, Any], locations: list[str]
) -> None:
    assert collect_ignored_fields(_scenario(demand=demand)) == [
        {"location": location, "field": "business_hours_utc"} for location in locations
    ]


def test_ignored_business_hours_warn_and_fail_strict(tmp_path: Path) -> None:
    scenario = write_scenario(
        tmp_path / "scenario.yaml", _raw_scenario(demand={"business_hours_utc": _WINDOW})
    )
    strict = run_cli("run", "--scenario", scenario, "--output", tmp_path / "strict", "--strict")
    assert strict.code == 3
    assert "business_hours_utc" in strict.err
    assert "demand.cadence.hours" in strict.err
    (run_dir,) = (tmp_path / "strict").iterdir()
    assert read_manifest(run_dir)["diagnostics"]["ignored_fields"] == [
        {"location": "demand", "field": "business_hours_utc"}
    ]

    # The effective cadence decides, so the CLI override makes the same scenario clean.
    none = run_cli(
        "run",
        "--scenario",
        scenario,
        "--output",
        tmp_path / "none",
        "--strict",
        "--cadence",
        "none",
    )
    assert none.code == 0


def test_dry_run_shows_ignored_field_warnings_and_leaves_exit_code_alone(tmp_path: Path) -> None:
    scenario = write_scenario(
        tmp_path / "scenario.yaml",
        _raw_scenario(baseline={"resources": [{"service": "rds", "instance_type": "db.r5.large"}]}),
    )
    result = run_cli("run", "--scenario", scenario, "--dry-run", "--strict")
    assert result.code == 0
    assert "instance_type" in result.err
    assert "baseline service rds" in result.err


def test_a_pattern_warns_once_for_the_same_ignored_field(tmp_path: Path) -> None:
    path = write_scenario(
        tmp_path / "scenario.yaml",
        {
            "company": "Test Corp",
            "seed": 42,
            "simulation": {
                "start_date": "2024-01-01T00:00:00Z",
                "duration_hours": 120,
                "accounts": [{"id": "123456789012", "name": "test", "regions": ["us-east-1"]}],
            },
            "patterns": [
                {
                    "name": "daily-launch",
                    "schedule": "daily 00:00-23:00",
                    "actions_on_start": [
                        {
                            "action": "launch_instances",
                            "count": 1,
                            "instance_type": "t3.micro",
                            "bogus": 1,
                        }
                    ],
                    "actions_on_end": [],
                }
            ],
        },
    )
    scenario = load_scenario(str(path))
    ignored = collect_ignored_fields(scenario)
    assert len(ignored) == 5
    assert {entry["field"] for entry in ignored} == {"bogus"}

    result = run_cli("run", "--scenario", path, "--output", tmp_path / "out", "-q")
    assert result.code == 0
    # -q raises the log level to ERROR, so the deduplicated warning is checked on a
    # normal run instead.
    result = run_cli("run", "--scenario", path, "--output", tmp_path / "out2")
    assert result.code == 0
    assert result.err.count("bogus") == 1


# --------------------------------------------------------------------------- shipped scenarios


@pytest.mark.parametrize(
    "path", SCENARIO_FILES, ids=[str(p.relative_to(SCENARIOS_DIR)) for p in SCENARIO_FILES]
)
def test_shipped_scenario_has_no_ignored_fields(path: Path) -> None:
    assert collect_ignored_fields(load_scenario(str(path))) == []


# --------------------------------------------------------------------------- table drift


def _class_function(tree: ast.Module, name: str) -> ast.FunctionDef:
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "FluxDirector")
    return next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == name)


def _attrs(node: ast.AST, variable: str) -> set[str]:
    found: set[str] = set()
    for child in ast.walk(node):
        if (
            isinstance(child, ast.Attribute)
            and isinstance(child.value, ast.Name)
            and child.value.id == variable
            and not child.attr.startswith("_")
        ):
            found.add(child.attr)
        if (
            isinstance(child, ast.Call)
            and isinstance(child.func, ast.Name)
            and child.func.id == "getattr"
            and child.args
            and isinstance(child.args[0], ast.Name)
            and child.args[0].id == variable
            and len(child.args) >= 2
            and isinstance(child.args[1], ast.Constant)
            and isinstance(child.args[1].value, str)
        ):
            found.add(child.args[1].value)
    return found


def _flatten_if(ifnode: ast.If) -> list[ast.If]:
    nodes = [ifnode]
    for alternative in ifnode.orelse:
        if isinstance(alternative, ast.If):
            nodes.extend(_flatten_if(alternative))
    return nodes


def _module(body: list[ast.stmt]) -> ast.Module:
    return ast.Module(body=body, type_ignores=[])


def test_action_fields_table_matches_dispatcher_reads_in_both_directions() -> None:
    tree = ast.parse(CORE_PATH.read_text())
    dispatch = _class_function(tree, "_execute_scripted_event")
    helper_names = ("_select_for_event", "_resolve_terminate_count", "_record_refusal")
    helper_reads = {
        name: _attrs(_class_function(tree, name), "event") - UNIVERSAL_EVENT_FIELDS
        for name in helper_names
    }
    with_stmt = next(n for n in dispatch.body if isinstance(n, ast.With))
    chain = next(n for n in with_stmt.body if isinstance(n, ast.If))

    derived: dict[str, set[str]] = {}
    for ifnode in _flatten_if(chain):
        assert isinstance(ifnode.test, ast.Compare)
        action = ifnode.test.comparators[0].value
        assert isinstance(action, str)
        body = _module(ifnode.body)
        reads = _attrs(body, "event")
        called = {
            child.func.attr
            for child in ast.walk(body)
            if isinstance(child, ast.Call)
            and isinstance(child.func, ast.Attribute)
            and isinstance(child.func.value, ast.Name)
            and child.func.value.id == "self"
        }
        for name in helper_names:
            if name in called:
                reads |= helper_reads[name]
        derived[action] = reads - UNIVERSAL_EVENT_FIELDS

    assert set(ACTION_FIELDS) == set(derived) == set(VALID_ACTIONS)
    for action in sorted(derived):
        assert set(ACTION_FIELDS[action]) == derived[action], action


def test_baseline_and_waste_tables_match_dispatcher_reads_in_both_directions() -> None:
    tree = ast.parse(CORE_PATH.read_text())

    def branch_table(
        function_name: str, variable: str, common: frozenset[str]
    ) -> dict[str, set[str]]:
        fn = _class_function(tree, function_name)
        chain = next(n for n in fn.body if isinstance(n, ast.If))
        table: dict[str, set[str]] = {}
        for ifnode in _flatten_if(chain):
            assert isinstance(ifnode.test, ast.Compare)
            key = ifnode.test.comparators[0].value
            assert isinstance(key, str)
            reads = _attrs(_module(ifnode.body), variable) - common
            table[key] = reads
        return table

    baseline = branch_table("_create_single_baseline_resource", "config", BASELINE_COMMON_FIELDS)
    waste = branch_table("_create_single_waste_resource", "config", WASTE_COMMON_FIELDS)

    assert set(BASELINE_SERVICE_FIELDS) == set(baseline)
    for service in sorted(baseline):
        assert set(BASELINE_SERVICE_FIELDS[service]) == baseline[service], service
    assert set(WASTE_TYPE_FIELDS) == set(waste)
    for waste_type in sorted(waste):
        assert set(WASTE_TYPE_FIELDS[waste_type]) == waste[waste_type], waste_type

    init = _class_function(tree, "_initialize_baseline")
    baseline_common = _attrs(init, "res_config")
    baseline_fn = _class_function(tree, "_create_single_baseline_resource")
    first_if = next(i for i, n in enumerate(baseline_fn.body) if isinstance(n, ast.If))
    baseline_common |= _attrs(_module(baseline_fn.body[:first_if]), "config")
    assert baseline_common == set(BASELINE_COMMON_FIELDS)

    waste_common = _attrs(init, "waste_config")
    waste_fn = _class_function(tree, "_create_single_waste_resource")
    first_if = next(i for i, n in enumerate(waste_fn.body) if isinstance(n, ast.If))
    waste_common |= _attrs(_module(waste_fn.body[:first_if]), "config")
    assert waste_common == set(WASTE_COMMON_FIELDS)


def test_every_table_field_is_declared_on_its_model() -> None:
    event_fields = set(ScriptedEvent.model_fields)
    for fields in ACTION_FIELDS.values():
        assert set(fields) <= event_fields
    baseline_fields = set(BaselineResource.model_fields)
    for fields in BASELINE_SERVICE_FIELDS.values():
        assert set(fields) <= baseline_fields
    waste_fields = set(WastePattern.model_fields)
    for fields in WASTE_TYPE_FIELDS.values():
        assert set(fields) <= waste_fields
