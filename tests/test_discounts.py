"""The ``discount:`` scenario block and the policy renderers resolve.

A FinOps tool needs a bill where the net cost differs from the public on-demand cost, so that
it can reconcile gross to net and separate committed, discounted and list spend. These tests
pin the scenario side of that: what a scenario may declare, what it may not, and the policy the
renderers will apply.

The CUR and FOCUS columns are covered by ``test_cur2_discounts`` and ``test_focus_discounts``.
"""

from __future__ import annotations

import re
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
from curgen.scenario import ScenarioConfig, ScenarioValidationError, load_scenario
from curgen.service_names import pricing_service_for_resource_type

ACCOUNT_ID = "123456789012"

REPO_ROOT = Path(__file__).resolve().parents[1]
#: The module whose per-service branches are the authoritative billable vocabulary.
EXPANSION_SOURCE = REPO_ROOT / "src" / "curgen" / "expansion.py"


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


def test_rate_for_prefers_a_service_override() -> None:
    policy = _policy(6, services={"ec2": 10, "s3": 0})
    assert policy.rate_for("ec2", marketplace=False) == pytest.approx(0.10)
    assert policy.rate_for("s3", marketplace=False) == 0.0
    assert policy.rate_for("lambda", marketplace=False) == pytest.approx(0.06)


@pytest.mark.parametrize(("include_marketplace", "rate"), [(None, 0.0), (False, 0.0), (True, 0.06)])
def test_marketplace_uses_the_default_rate_only_when_included(
    include_marketplace: bool | None, rate: float
) -> None:
    """Excluded unless opted in, and never on a service override."""
    declared = {} if include_marketplace is None else {"include_marketplace": include_marketplace}
    policy = _policy(6, services={"ec2": 12}, **declared)

    assert policy.rate_for("marketplace", marketplace=True) == pytest.approx(rate)


# ---------------------------------------------------------------------------
# resolve_discount
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "overrides",
    [
        {},
        {"discount": {"percent": 0, "services": {"ec2": 0, "s3": 0}}},
        {"discount": {"percent": 0, "include_marketplace": True}},
    ],
)
def test_nothing_to_discount_resolves_to_no_policy(
    tmp_path: Path, overrides: dict[str, Any]
) -> None:
    """A discount that lowers nothing is not a discount: no empty line items."""
    assert resolve_discount(_load(tmp_path, _base_scenario(**overrides))) is None


def test_resolve_keeps_a_policy_when_one_override_is_nonzero(tmp_path: Path) -> None:
    scenario = _load(tmp_path, _base_scenario(discount={"percent": 0, "services": {"ec2": 5}}))
    policy = resolve_discount(scenario)
    assert policy is not None
    assert policy.default_rate == 0.0
    assert policy.rate_for("ec2", marketplace=False) == pytest.approx(0.05)
    assert policy.rate_for("s3", marketplace=False) == 0.0


@pytest.mark.parametrize(
    ("declared", "line_item_type", "map_key"),
    [
        ({}, "EdpDiscount", "edp_discount"),
        ({"type": "edp"}, "EdpDiscount", "edp_discount"),
        ({"type": "private_rate"}, "PrivateRateDiscount", "private_rate_discount"),
    ],
)
def test_discount_type_selects_the_cur_vocabulary(
    tmp_path: Path, declared: dict[str, Any], line_item_type: str, map_key: str
) -> None:
    policy = resolve_discount(
        _load(tmp_path, _base_scenario(discount={**declared, "percent": "4.5"}))
    )
    assert policy is not None
    assert policy.line_item_type == line_item_type
    assert policy.map_key == map_key
    assert policy.rate_for("ec2", marketplace=False) == pytest.approx(0.045)


# ---------------------------------------------------------------------------
# The service vocabulary must track the generator
# ---------------------------------------------------------------------------


def _priced_resource_types() -> set[str]:
    """Return every ``Resource.resource_type`` value ``expansion.py`` prices.

    ``get_interval_cur_metadata`` and ``_priced_interval_line_items`` branch on
    ``svc == "<resource_type>"`` (or ``svc in ("<resource_type>", "<alias>")``, the
    canonical spelling first), and there is no runtime registry of billable types, so
    the source is scanned -- the same drift guard ``tests/test_focus_metadata.py``
    uses for the product codes.
    """
    source = EXPANSION_SOURCE.read_text(encoding="utf-8")
    found = set(re.findall(r'svc == "([^"]+)"', source))
    for alternatives in re.finditer(r"svc in \(([^)]+)\)", source):
        first = re.search(r'"([^"]+)"', alternatives.group(1))
        if first is not None:
            found.add(first.group(1))
    return found


def test_vocabulary_matches_the_billable_resource_types() -> None:
    """Drift guard: the valid keys are exactly the resource types the renderers bill for.

    A discount rate is resolved with ``Resource.resource_type`` -- the value CUR 2.0 puts in
    its ``service`` column -- so that is the vocabulary ``DISCOUNTABLE_SERVICES`` has to
    track. ``FOCUS_SERVICE_INFO`` is keyed by AWS product code instead (EBS, NAT Gateways and
    EKS node groups all bill as ``AmazonEC2``), so it says nothing about which keys are
    billable; ``tests/test_focus_metadata.py`` pins *that* table to the product codes. A new
    billable service that lands in ``expansion.py`` without landing here would be
    undiscountable. An EC2 capacity reservation has no key: its unused capacity takes the
    ``ec2`` rate.
    """
    assert {
        pricing_service_for_resource_type(resource_type)
        for resource_type in _priced_resource_types()
    } == DISCOUNTABLE_SERVICES
