"""The ``discount:`` scenario block and the policy renderers resolve (issue #18).

A FinOps tool needs a bill where the net cost differs from the public on-demand cost, so that
it can reconcile gross to net and separate committed, discounted and list spend. These tests
pin the scenario side of that: what a scenario may declare, what it may not, and the policy the
renderers will apply.

The observers that turn a :class:`~curgen.discounts.DiscountPolicy` into CUR and FOCUS columns
across every service are built separately; nothing here asserts output.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from curgen.discounts import (
    DISCOUNTABLE_SERVICES,
    DiscountConfig,
    DiscountPolicy,
    resolve_discount,
)
from curgen.focus_metadata import FOCUS_SERVICE_INFO
from curgen.scenario import ScenarioConfig, ScenarioValidationError, load_scenario

ACCOUNT_ID = "123456789012"


def _base_scenario(**overrides: Any) -> dict[str, Any]:
    """Minimal 48-hour, single-account scenario as a plain dict."""
    data: dict[str, Any] = {
        "scenario_name": "discounts",
        "company": "Test Corp",
        "seed": 42,
        "simulation": {
            "start_date": "2024-01-01T00:00:00",
            "duration_hours": 48,
            "accounts": [{"id": ACCOUNT_ID, "name": "Test", "regions": ["us-east-1"]}],
        },
    }
    data.update(overrides)
    return data


def _load(tmp_path: Path, data: dict[str, Any]) -> ScenarioConfig:
    """Write ``data`` as YAML and validate it through the real loader."""
    path = tmp_path / "scenario.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return load_scenario(str(path))


def _load_error(tmp_path: Path, data: dict[str, Any]) -> str:
    """Validate ``data`` expecting a load error, and return its message."""
    with pytest.raises(ScenarioValidationError) as excinfo:
        _load(tmp_path, data)
    return str(excinfo.value)


def _policy(percent: float, **overrides: Any) -> DiscountPolicy:
    """Resolve a policy straight from a config, for the `rate_for` tests."""
    config = DiscountConfig(percent=percent, **overrides)
    scenario = ScenarioConfig.model_validate(_base_scenario(discount=config.model_dump()))
    policy = resolve_discount(scenario)
    assert policy is not None
    return policy


# ---------------------------------------------------------------------------
# Loading the YAML shape
# ---------------------------------------------------------------------------


def test_loads_the_documented_yaml_shape(tmp_path: Path) -> None:
    """The block from the docs loads, with every declared rate in place."""
    scenario = _load(
        tmp_path,
        _base_scenario(
            discount={
                "type": "edp",
                "percent": 6,
                "services": {"ec2": 10, "s3": 0},
                "include_marketplace": False,
            }
        ),
    )
    assert scenario.discount is not None
    assert scenario.discount.type == "edp"
    assert scenario.discount.percent == 6
    assert scenario.discount.services == {"ec2": 10, "s3": 0}
    assert scenario.discount.include_marketplace is False


def test_type_defaults_to_edp_and_marketplace_to_excluded(tmp_path: Path) -> None:
    scenario = _load(tmp_path, _base_scenario(discount={"percent": 6}))
    assert scenario.discount is not None
    assert scenario.discount.type == "edp"
    assert scenario.discount.services == {}
    assert scenario.discount.include_marketplace is False


def test_absent_discount_is_none(tmp_path: Path) -> None:
    scenario = _load(tmp_path, _base_scenario())
    assert scenario.discount is None
    assert resolve_discount(scenario) is None


def test_private_rate_is_accepted(tmp_path: Path) -> None:
    scenario = _load(tmp_path, _base_scenario(discount={"type": "private_rate", "percent": "4.5"}))
    assert scenario.discount is not None
    assert scenario.discount.type == "private_rate"
    assert scenario.discount.percent == 4.5


# ---------------------------------------------------------------------------
# Rejected configurations
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("percent", [-1, -0.5, 100, 150])
def test_percent_outside_bounds_is_rejected(tmp_path: Path, percent: float) -> None:
    message = _load_error(tmp_path, _base_scenario(discount={"percent": percent}))
    assert "discount.percent" in message


@pytest.mark.parametrize("rate", [-1, 100, 250])
def test_service_rate_outside_bounds_is_rejected(tmp_path: Path, rate: float) -> None:
    message = _load_error(
        tmp_path, _base_scenario(discount={"percent": 6, "services": {"ec2": rate}})
    )
    assert "services['ec2']" in message
    assert "0 <= rate < 100" in message


def test_zero_percent_and_zero_override_are_accepted(tmp_path: Path) -> None:
    """0 is a legal rate everywhere: it means "not discounted" for that service."""
    scenario = _load(tmp_path, _base_scenario(discount={"percent": 0, "services": {"ec2": 0}}))
    assert scenario.discount is not None
    assert scenario.discount.percent == 0


def test_unknown_service_key_is_rejected(tmp_path: Path) -> None:
    """A typo must not silently leave the service on the default rate."""
    message = _load_error(
        tmp_path, _base_scenario(discount={"percent": 6, "services": {"ec2x": 10}})
    )
    assert "'ec2x'" in message
    assert "Valid services:" in message
    # The message lists the real vocabulary so the fix is mechanical.
    for service in sorted(DISCOUNTABLE_SERVICES):
        assert service in message


def test_marketplace_is_not_a_service_key(tmp_path: Path) -> None:
    """Marketplace is discounted through include_marketplace, not a services key."""
    message = _load_error(
        tmp_path, _base_scenario(discount={"percent": 6, "services": {"marketplace": 10}})
    )
    assert "'marketplace'" in message
    assert "include_marketplace" in message


def test_unknown_discount_key_is_rejected(tmp_path: Path) -> None:
    """``extra="forbid"``: a misspelled key fails at load rather than being ignored."""
    message = _load_error(tmp_path, _base_scenario(discount={"percent": 6, "rate": 3}))
    assert "discount.rate" in message


def test_unknown_discount_type_is_rejected(tmp_path: Path) -> None:
    message = _load_error(tmp_path, _base_scenario(discount={"type": "edp2", "percent": 6}))
    assert "discount.type" in message


# ---------------------------------------------------------------------------
# rate_for
# ---------------------------------------------------------------------------


def test_rate_for_uses_the_default_for_every_service() -> None:
    policy = _policy(6)
    assert policy.default_rate == pytest.approx(0.06)
    for service in ("ec2", "s3", "rds"):
        assert policy.rate_for(service, marketplace=False) == pytest.approx(0.06)


def test_rate_for_prefers_a_service_override() -> None:
    policy = _policy(6, services={"ec2": 10, "s3": 0})
    assert policy.rate_for("ec2", marketplace=False) == pytest.approx(0.10)
    assert policy.rate_for("s3", marketplace=False) == 0.0
    assert policy.rate_for("lambda", marketplace=False) == pytest.approx(0.06)


def test_marketplace_is_excluded_by_default() -> None:
    policy = _policy(6)
    assert policy.include_marketplace is False
    assert policy.rate_for("marketplace", marketplace=True) == 0.0


def test_include_marketplace_discounts_marketplace_charges() -> None:
    policy = _policy(6, include_marketplace=True)
    assert policy.include_marketplace is True
    assert policy.rate_for("marketplace", marketplace=True) == pytest.approx(0.06)


def test_include_marketplace_still_follows_the_default_rate() -> None:
    """A Marketplace charge never picks up a service override, even when included."""
    policy = _policy(6, services={"ec2": 12}, include_marketplace=True)
    assert policy.rate_for("marketplace", marketplace=True) == pytest.approx(0.06)


# ---------------------------------------------------------------------------
# resolve_discount
# ---------------------------------------------------------------------------


def test_resolve_returns_none_without_a_discount(tmp_path: Path) -> None:
    assert resolve_discount(_load(tmp_path, _base_scenario())) is None


def test_resolve_returns_none_when_every_rate_is_zero(tmp_path: Path) -> None:
    """A discount that lowers nothing is not a discount: no empty line items."""
    scenario = _load(
        tmp_path, _base_scenario(discount={"percent": 0, "services": {"ec2": 0, "s3": 0}})
    )
    assert resolve_discount(scenario) is None


def test_resolve_keeps_a_policy_when_one_override_is_nonzero(tmp_path: Path) -> None:
    scenario = _load(tmp_path, _base_scenario(discount={"percent": 0, "services": {"ec2": 5}}))
    policy = resolve_discount(scenario)
    assert policy is not None
    assert policy.default_rate == 0.0
    assert policy.rate_for("ec2", marketplace=False) == pytest.approx(0.05)
    assert policy.rate_for("s3", marketplace=False) == 0.0


def test_resolve_returns_none_for_zero_percent_with_include_marketplace(tmp_path: Path) -> None:
    """A zero rate discounts no Marketplace charge either, so there is nothing to render."""
    scenario = _load(tmp_path, _base_scenario(discount={"percent": 0, "include_marketplace": True}))
    assert resolve_discount(scenario) is None


def test_edp_maps_to_its_line_item_type_and_map_key(tmp_path: Path) -> None:
    scenario = _load(tmp_path, _base_scenario(discount={"percent": 6}))
    policy = resolve_discount(scenario)
    assert policy is not None
    assert policy.kind == "edp"
    assert policy.line_item_type == "EdpDiscount"
    assert policy.map_key == "edp_discount"
    assert policy.description == "Enterprise Discount Program discount"


def test_private_rate_maps_to_its_line_item_type_and_map_key(tmp_path: Path) -> None:
    scenario = _load(tmp_path, _base_scenario(discount={"type": "private_rate", "percent": 4}))
    policy = resolve_discount(scenario)
    assert policy is not None
    assert policy.kind == "private_rate"
    assert policy.line_item_type == "PrivateRateDiscount"
    assert policy.map_key == "private_rate_discount"
    assert policy.description == "Private rate discount"
    assert policy.rate_for("ec2", marketplace=False) == pytest.approx(0.04)


def test_rates_are_fractions_not_percentages(tmp_path: Path) -> None:
    scenario = _load(tmp_path, _base_scenario(discount={"percent": 25, "services": {"ec2": 50}}))
    policy = resolve_discount(scenario)
    assert policy is not None
    assert policy.default_rate == pytest.approx(0.25)
    assert dict(policy.service_rates) == {"ec2": pytest.approx(0.5)}


# ---------------------------------------------------------------------------
# The service vocabulary must track the generator
# ---------------------------------------------------------------------------


def test_vocabulary_matches_the_billable_resource_types() -> None:
    """Drift guard: the valid keys are exactly the services the renderers bill for.

    ``FOCUS_SERVICE_INFO`` is keyed by every ``Resource.resource_type`` a charge can carry,
    which is the same value ``curgen.observers.cur2`` puts in its ``service`` column. A new
    billable service that lands there without landing here would be undiscountable.
    """
    assert frozenset(FOCUS_SERVICE_INFO) == DISCOUNTABLE_SERVICES


def test_marketplace_is_not_in_the_vocabulary() -> None:
    """``include_marketplace`` covers it; a per-service key cannot say "and Marketplace"."""
    assert "marketplace" not in DISCOUNTABLE_SERVICES
