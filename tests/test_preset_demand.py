"""Keep bundled presets from fighting the built-in demand curve.

Issue #70: the serverless, ai-app and kubernetes presets used hand-written
weekday business-hours ``patterns`` to move metered attributes that the demand
process owns (Lambda invocations, API Gateway requests, Bedrock tokens and EKS
node-group size).  Both mechanisms mutated the same model fields, so the
pattern and the demand curve compounded or overwrote each other and the
preset's spend drifted from the catalog.  The patterns were removed, leaving
the demand curve as the only driver.

These tests lock that in two ways:

- Every bundled preset's recurring schedule patterns are checked against
  :data:`curgen.director.demand.DEMAND_ATTRIBUTES`, so a new pattern that
  writes a demand-owned attribute fails regardless of which service action it
  uses.  A few actions name their parameter differently from the model field;
  those aliases are listed explicitly below.
- The serverless preset's weekday business-to-off-hours usage ratio for Lambda
  and API Gateway is compared with the exact ratio predicted by
  :mod:`curgen.demand`, which only holds when the demand curve is the sole
  source of the daily swing.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

from curgen.cur2_files import read_cur2_table
from curgen.demand import DemandPolicy, demand_block_start, demand_factor
from curgen.director import FluxDirector
from curgen.director.demand import DEMAND_ATTRIBUTES
from curgen.observers.cur2 import CUR2Observer
from curgen.scenario import PatternAction, ScenarioConfig, load_scenario

PRESETS_DIR = Path(__file__).resolve().parent.parent / "scenarios" / "presets"
PRESET_PATHS = sorted(p for p in PRESETS_DIR.glob("*.yaml") if p.name != "catalog.yaml")
SERVERLESS_PRESET = PRESETS_DIR / "serverless.yaml"

#: Model attributes the demand process mutates, across every served resource type.
DEMAND_OWNED_ATTRIBUTES: frozenset[str] = frozenset(
    row.name for rows in DEMAND_ATTRIBUTES.values() for row in rows
)

#: Action parameters whose name differs from the model attribute they write.
#: Keyed ``action -> {parameter name: model attribute name}``.  Add an entry
#: here whenever a new action (or a new alias on an existing action) spells a
#: demand-owned parameter differently from :data:`DEMAND_ATTRIBUTES`; parameters
#: that already match the model attribute need no entry.
ACTION_PARAMETER_ALIASES: dict[str, dict[str, str]] = {
    "create_ecs_services": {"desired_size": "desired_count"},
    "create_tables": {"rcu": "read_capacity_units", "wcu": "write_capacity_units"},
    "invoke_functions": {"invocation_count": "invocations_per_hour"},
    "update_ecs_services": {"desired_size": "desired_count"},
    "update_nat_gateways": {"data_transfer_gb": "data_processed_gb"},
    "update_s3_bucket_storage": {"storage_gb": "storage_bytes"},
    "update_table_capacity": {"rcu": "read_capacity_units", "wcu": "write_capacity_units"},
}


def _action_parameters(action: PatternAction) -> set[str]:
    """Return the parameter names explicitly present on a pattern action."""
    return set(action.model_fields_set) | set((action.model_extra or {}).keys())


def _demand_writes(action: PatternAction) -> list[tuple[str, str]]:
    """Return ``(parameter, attribute)`` pairs an action writes that demand owns.

    Returns an empty list for an action that only touches fixed attributes
    (EC2/RDS lifecycle, tags, selectors, and so on).
    """
    aliases = ACTION_PARAMETER_ALIASES.get(action.action, {})
    writes: list[tuple[str, str]] = []
    for parameter in sorted(_action_parameters(action)):
        attribute = aliases.get(parameter, parameter)
        if attribute in DEMAND_OWNED_ATTRIBUTES:
            writes.append((parameter, attribute))
    return writes


@pytest.mark.parametrize("preset_path", PRESET_PATHS, ids=lambda path: path.stem)
def test_preset_patterns_do_not_write_demand_owned_attributes(preset_path: Path) -> None:
    """No bundled preset pattern may move an attribute the demand curve owns."""
    scenario = load_scenario(str(preset_path))
    violations: list[str] = []
    for pattern in scenario.patterns:
        for side in ("actions_on_start", "actions_on_end"):
            for action in getattr(pattern, side):
                for parameter, attribute in _demand_writes(action):
                    violations.append(
                        f"{preset_path.name}: pattern {pattern.name!r} {side} action "
                        f"{action.action!r} writes demand-owned {attribute!r} via "
                        f"parameter {parameter!r}"
                    )
    assert not violations, "\n".join(violations)


def _matching_resource_id(
    director: FluxDirector,
    resource_type: str,
    required_tags: dict[str, str],
) -> str:
    """Return a stable id for a world resource of ``resource_type`` with ``required_tags``."""
    matching = sorted(
        resource.id
        for resource in director.world.resources.values()
        if resource.resource_type == resource_type
        and all(resource.tags.get(key) == value for key, value in required_tags.items())
    )
    assert matching, f"no {resource_type} resource with tags {required_tags}"
    return matching[0]


def _hourly_usage(
    rows: list[dict[str, Any]],
    *,
    resource_id: str,
    product_code: str,
    usage_type_matches: Callable[[str], bool],
    day: datetime,
    hour: int,
) -> float:
    """Sum a resource's hourly usage quantity for one product code and usage type."""
    matching = [
        row
        for row in rows
        if row["line_item_resource_id"] == resource_id
        and row["line_item_product_code"] == product_code
        and usage_type_matches(row["line_item_usage_type"])
        and row["line_item_usage_start_date"].date() == day.date()
        and row["line_item_usage_start_date"].hour == hour
    ]
    assert matching, f"no CUR row for {resource_id} ({product_code}) at {day.date()} hour {hour}"
    return sum(float(row["line_item_usage_amount"]) for row in matching)


def test_serverless_weekday_swing_comes_from_the_demand_curve(tmp_path: Path) -> None:
    """Serverless Lambda and API Gateway quantities follow the demand curve alone.

    The preset starts on Thursday 2026-10-01.  On that same UTC date, off-hours
    (03:00, demand block starting 00:00) and business hours (15:00, demand
    block starting 13:00) share the per-day noise draw and the long-term
    seasonality/trend factor, so the usage ratio between the two hours must
    equal the ratio of the short-term demand factors for the same resource.
    A hand-written pattern would multiply on top of that ratio and fail.
    """
    raw = yaml.safe_load(SERVERLESS_PRESET.read_text(encoding="utf-8"))
    raw["simulation"]["duration_hours"] = 48
    # Late-month scripted events would fall outside the shortened run and fail
    # validation; they happen after the two sampled hours anyway.
    raw["scripted_events"] = [
        event for event in raw.get("scripted_events", []) if event["hour"] < 48
    ]
    scenario_path = tmp_path / "serverless-48h.yaml"
    scenario_path.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
    scenario: ScenarioConfig = load_scenario(str(scenario_path))

    output_dir = tmp_path / "run"
    output_dir.mkdir()
    director = FluxDirector(
        scenario=scenario, output_dir=output_dir, scenario_path=str(scenario_path)
    )
    director.add_observer(
        CUR2Observer(
            output_dir=output_dir,
            world_state=director.world,
            pricing_loader=director.pricing_loader,
            interval_ledger=director.interval_ledger,
            scenario=scenario,
            commitment_ledger=director.commitment_ledger,
        )
    )
    director.run()
    rows = read_cur2_table(output_dir).to_pylist()

    lambda_id = _matching_resource_id(
        director, "lambda", {"service": "api-handlers", "env": "prod"}
    )
    api_id = _matching_resource_id(director, "apigateway", {"service": "public-api", "env": "prod"})

    demand_day = datetime(2026, 10, 1, tzinfo=UTC)
    assert demand_day.weekday() < 5
    off_hour, business_hour = 3, 15
    off_timestamp = demand_day.replace(hour=off_hour)
    business_timestamp = demand_day.replace(hour=business_hour)
    policy: DemandPolicy = scenario.demand.to_policy()

    targets = [
        (
            "lambda",
            lambda_id,
            "AWSLambda",
            lambda usage_type: usage_type == "Request",
        ),
        (
            "apigateway",
            api_id,
            "AmazonApiGateway",
            lambda usage_type: usage_type.endswith("ApiGatewayRequest"),
        ),
    ]
    for resource_type, resource_id, product_code, usage_type_matches in targets:
        off_block = demand_block_start(off_timestamp, policy, resource_type=resource_type)
        business_block = demand_block_start(business_timestamp, policy, resource_type=resource_type)
        expected_ratio = demand_factor(
            policy,
            scenario.seed,
            resource_id,
            business_block,
            resource_type=resource_type,
        ) / demand_factor(
            policy,
            scenario.seed,
            resource_id,
            off_block,
            resource_type=resource_type,
        )

        off_usage = _hourly_usage(
            rows,
            resource_id=resource_id,
            product_code=product_code,
            usage_type_matches=usage_type_matches,
            day=demand_day,
            hour=off_hour,
        )
        business_usage = _hourly_usage(
            rows,
            resource_id=resource_id,
            product_code=product_code,
            usage_type_matches=usage_type_matches,
            day=demand_day,
            hour=business_hour,
        )
        actual_ratio = business_usage / off_usage
        assert actual_ratio == pytest.approx(expected_ratio, rel=1e-3), (
            f"{resource_type} {resource_id}: {business_hour}:00 usage {business_usage} / "
            f"{off_hour}:00 usage {off_usage} = {actual_ratio:.6f}, expected demand-factor "
            f"ratio {expected_ratio:.6f}"
        )
