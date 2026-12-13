"""The ``support:`` scenario block and the AWS Support fee calculation (issue #59).

AWS Support is billed monthly as the greater of a plan minimum or a marginal percentage of AWS
charges. These tests pin the model and the maths that the CUR 2.0 renderer and ground truth will
share:

* every band boundary of every plan, exact and just above, including the flat plans' minimum
  crossover;
* the minimum-fee floor for each plan, at a low base and at zero;
* the scenario model's validation, and how the default billing account and account scope resolve;
* the fee base's account scope, billing-entity and product-code filters, and the credit
  interaction.

Nothing here renders output; the integration tests are added with the renderer.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from pydantic import ValidationError

from curgen.adjustments import (
    AWS_BILLING_ENTITY,
    MARKETPLACE_BILLING_ENTITY,
    AdjustmentCategory,
    AdjustmentRecord,
    BaseCost,
    BaseCostKey,
)
from curgen.scenario import ScenarioConfig
from curgen.support import (
    SUPPORT_SCHEDULES,
    SupportConfig,
    SupportPlan,
    SupportPolicy,
    compute_period_support,
    compute_support_charge,
    credit_total_for_period,
    resolve_support,
    support_fee_base,
)

PAYER = "111111111111"
MEMBER = "222222222222"
OTHER = "333333333333"

JAN = datetime(2024, 1, 1, tzinfo=UTC)
FEB = datetime(2024, 2, 1, tzinfo=UTC)


# --------------------------------------------------------------------------- helpers


def _account(account_id: str, *, payer: str | None = None) -> dict[str, Any]:
    """A declared account block, optionally under a payer."""
    account: dict[str, Any] = {
        "id": account_id,
        "name": f"Account {account_id}",
        "regions": ["us-east-1"],
    }
    if payer is not None:
        account["payer_account_id"] = payer
    return account


def _scenario(
    *,
    accounts: list[dict[str, Any]] | None = None,
    support: dict[str, Any] | None = None,
) -> ScenarioConfig:
    """Validate a minimal scenario with an optional ``support`` block."""
    raw: dict[str, Any] = {
        "company": "Test Corp",
        "seed": 42,
        "simulation": {
            "start_date": "2024-01-01T00:00:00",
            "duration_hours": 48,
            "accounts": accounts if accounts is not None else [_account(PAYER)],
        },
    }
    if support is not None:
        raw["support"] = support
    return ScenarioConfig.model_validate(raw)


def _policy(
    plan: str,
    *,
    accounts: list[dict[str, Any]] | None = None,
    **overrides: Any,
) -> SupportPolicy:
    """Resolve a support policy through the real scenario model."""
    scenario = _scenario(
        accounts=accounts,
        support={"plan": plan, **overrides},
    )
    policy = resolve_support(scenario)
    assert policy is not None
    return policy


def _key(
    account_id: str,
    *,
    product_code: str = "AmazonEC2",
    billing_entity: str = AWS_BILLING_ENTITY,
    period_start: datetime = JAN,
) -> BaseCostKey:
    """A base-cost key in the default period."""
    return BaseCostKey(
        period_start=period_start,
        account_id=account_id,
        product_code=product_code,
        billing_entity=billing_entity,
        usage_date=date(2024, 1, 1),
    )


def _costs(*entries: tuple[BaseCostKey, Decimal]) -> dict[BaseCostKey, list[Decimal]]:
    """A base-cost accumulator's mapping from ``(key, charge)`` pairs."""
    return {key: [charge, Decimal(0)] for key, charge in entries}


def _record(
    category: AdjustmentCategory,
    amount: Decimal,
    *,
    account_id: str = PAYER,
    billing_entity: str = AWS_BILLING_ENTITY,
) -> AdjustmentRecord:
    """An adjustment record dated in January."""
    return AdjustmentRecord(
        category=category,
        name="adjustment",
        period_start=JAN,
        period_end=FEB,
        usage_start=JAN,
        usage_end=JAN + timedelta(hours=1),
        account_id=account_id,
        product_code="AmazonEC2",
        billing_entity=billing_entity,
        amount=amount,
    )


# --------------------------------------------------------------------------- tier maths

#: ``(plan, fee base, tiered fee, fee)`` at each schedule boundary and just above it.
TIER_BOUNDARY_CASES = [
    # Enterprise: 10% to 150K, 7% to 500K, 5% to 1M, 3% above.
    (SupportPlan.ENTERPRISE, "0", "0", "15000"),
    (SupportPlan.ENTERPRISE, "1", "0.1", "15000"),
    (SupportPlan.ENTERPRISE, "150000", "15000", "15000"),
    (SupportPlan.ENTERPRISE, "151000", "15070", "15070"),
    (SupportPlan.ENTERPRISE, "500000", "39500", "39500"),
    (SupportPlan.ENTERPRISE, "501000", "39550", "39550"),
    (SupportPlan.ENTERPRISE, "1000000", "64500", "64500"),
    (SupportPlan.ENTERPRISE, "1001000", "64530", "64530"),
    # Business: 10% to 10K, 7% to 80K, 5% to 250K, 3% above.
    (SupportPlan.BUSINESS, "0", "0", "100"),
    (SupportPlan.BUSINESS, "1", "0.1", "100"),
    (SupportPlan.BUSINESS, "10000", "1000", "1000"),
    (SupportPlan.BUSINESS, "11000", "1070", "1070"),
    (SupportPlan.BUSINESS, "80000", "5900", "5900"),
    (SupportPlan.BUSINESS, "81000", "5950", "5950"),
    (SupportPlan.BUSINESS, "250000", "14400", "14400"),
    (SupportPlan.BUSINESS, "251000", "14430", "14430"),
    # Enterprise On-Ramp: flat 10%, so the only boundary is where 10% overtakes the minimum.
    (SupportPlan.ENTERPRISE_ON_RAMP, "0", "0", "5500"),
    (SupportPlan.ENTERPRISE_ON_RAMP, "1", "0.1", "5500"),
    (SupportPlan.ENTERPRISE_ON_RAMP, "54999", "5499.9", "5500"),
    (SupportPlan.ENTERPRISE_ON_RAMP, "55000", "5500", "5500"),
    (SupportPlan.ENTERPRISE_ON_RAMP, "56000", "5600", "5600"),
    # Developer: flat 3%, minimum $29 overtaken at $966.66...
    (SupportPlan.DEVELOPER, "0", "0", "29"),
    (SupportPlan.DEVELOPER, "1", "0.03", "29"),
    (SupportPlan.DEVELOPER, "966.66", "28.9998", "29"),
    (SupportPlan.DEVELOPER, "966.67", "29.0001", "29.0001"),
    (SupportPlan.DEVELOPER, "1000", "30", "30"),
]


@pytest.mark.parametrize(
    ("plan", "base", "tiered", "fee"),
    [(plan, Decimal(b), Decimal(t), Decimal(f)) for plan, b, t, f in TIER_BOUNDARY_CASES],
    ids=[f"{case[0]}-{case[1]}" for case in TIER_BOUNDARY_CASES],
)
def test_tier_boundaries(plan: SupportPlan, base: Decimal, tiered: Decimal, fee: Decimal) -> None:
    """Marginal bands produce the documented fee at and just above each boundary."""
    schedule = SUPPORT_SCHEDULES[plan]
    charge = compute_support_charge(plan, base)

    assert charge.plan is plan
    assert charge.gross_base == base
    assert charge.fee_base == base
    assert charge.credits_applied == 0
    assert charge.tiered_fee == tiered
    assert charge.minimum_fee == schedule.minimum_fee
    assert charge.fee == fee
    # Every band is reported, and the breakdown adds up to the tiered fee exactly.
    assert len(charge.tiers) == len(schedule.tiers)
    assert sum((tier.amount for tier in charge.tiers), Decimal(0)) == charge.tiered_fee
    for tier_charge, tier in zip(charge.tiers, schedule.tiers, strict=True):
        assert tier_charge.rate == tier.rate
        assert tier_charge.chargeable >= 0
        assert tier_charge.amount == tier_charge.chargeable * tier_charge.rate


@pytest.mark.parametrize(
    ("plan", "fee"),
    [
        (SupportPlan.DEVELOPER, Decimal("29")),
        (SupportPlan.BUSINESS, Decimal("100")),
        (SupportPlan.ENTERPRISE_ON_RAMP, Decimal("5500")),
        (SupportPlan.ENTERPRISE, Decimal("15000")),
    ],
)
def test_minimum_fee_at_zero_base(plan: SupportPlan, fee: Decimal) -> None:
    """An account with no charges still pays the plan minimum."""
    charge = compute_support_charge(plan, Decimal(0))

    assert charge.tiered_fee == 0
    assert charge.fee == fee
    assert charge.fee == charge.minimum_fee
    assert all(tier.chargeable == 0 for tier in charge.tiers)
    assert all(tier.amount == 0 for tier in charge.tiers)


def test_unused_bands_are_reported_at_zero() -> None:
    """A base inside the first band still lists every later band with no charge."""
    charge = compute_support_charge(SupportPlan.ENTERPRISE, Decimal("1000"))

    assert charge.tiers[0].chargeable == Decimal("1000")
    assert charge.tiers[0].amount == Decimal("100")
    assert [tier.chargeable for tier in charge.tiers[1:]] == [Decimal(0)] * 3
    assert [tier.amount for tier in charge.tiers[1:]] == [Decimal(0)] * 3


def test_charge_keeps_the_gross_base_and_applied_credits() -> None:
    """The result reconciles the pre-credit base with what the tiers saw."""
    charge = compute_support_charge(
        SupportPlan.BUSINESS,
        Decimal("4000"),
        gross_base=Decimal("5000"),
        credits_applied=Decimal("1000"),
    )

    assert charge.gross_base == Decimal("5000")
    assert charge.credits_applied == Decimal("1000")
    assert charge.fee_base == Decimal("4000")
    assert charge.tiered_fee == Decimal("400")
    assert charge.fee == Decimal("400")


def test_negative_fee_base_is_clamped() -> None:
    """A base below zero cannot produce a negative tiered fee."""
    charge = compute_support_charge(SupportPlan.BUSINESS, Decimal("-50"))

    assert charge.fee_base == 0
    assert charge.tiered_fee == 0
    assert charge.fee == Decimal("100")


def test_compute_support_charge_rejects_none() -> None:
    """``none`` has no schedule and must be rejected."""
    with pytest.raises(ValueError, match="NONE"):
        compute_support_charge(SupportPlan.NONE, Decimal("100"))


# --------------------------------------------------------------------------- scenario model


def test_support_config_defaults_to_none() -> None:
    """A scenario with no support block, or plan ``none``, bills nothing."""
    config = SupportConfig()

    assert config.plan == "none"
    assert config.billing_account is None
    assert config.include_marketplace is False
    assert config.include_credits is False
    assert resolve_support(_scenario()) is None
    assert resolve_support(_scenario(support={"plan": "none"})) is None


def test_support_config_rejects_a_bad_billing_account() -> None:
    """An account id that is not 12 digits fails with the AccountConfig wording."""
    with pytest.raises(ValidationError, match="Account ID must be a 12-digit string"):
        SupportConfig(plan="business", billing_account="12345")
    with pytest.raises(ValidationError, match="Account ID must be a 12-digit string"):
        SupportConfig(plan="business", billing_account="12345678901a")


def test_support_config_rejects_an_unknown_plan() -> None:
    """The plan is a closed vocabulary."""
    with pytest.raises(ValidationError):
        SupportConfig.model_validate({"plan": "platinum"})


def test_support_config_rejects_unknown_keys() -> None:
    """A misspelled option fails instead of being ignored."""
    with pytest.raises(ValidationError):
        SupportConfig.model_validate({"plan": "business", "include_marketplace_charges": True})


# --------------------------------------------------------------------------- resolution


def test_resolve_support_defaults_to_the_only_account() -> None:
    """One account pays for itself and is the whole per-account scope."""
    policy = _policy("business")

    assert policy.plan is SupportPlan.BUSINESS
    assert policy.billing_account == PAYER
    assert policy.scope_accounts == frozenset({PAYER})
    assert policy.per_account is True
    assert policy.product_code == "AWSSupportBusiness"
    assert policy.product_name == "AWS Support (Business)"
    assert policy.line_item_description == "AWS Support (Business)"
    assert policy.discount_service_key == "support"
    assert policy.account_in_scope(PAYER)
    assert not policy.account_in_scope(MEMBER)


def test_resolve_support_defaults_to_the_management_account() -> None:
    """The single account another account names as payer receives the charge."""
    accounts = [_account(MEMBER, payer=PAYER), _account(PAYER), _account(OTHER)]
    policy = _policy("business", accounts=accounts)

    assert policy.billing_account == PAYER
    assert policy.scope_accounts == frozenset({PAYER})


def test_resolve_support_aggregates_the_payer_family() -> None:
    """An aggregated plan scopes in the payer and its members, but no one else."""
    accounts = [_account(MEMBER, payer=PAYER), _account(PAYER), _account(OTHER)]
    policy = _policy("enterprise", accounts=accounts)

    assert policy.plan is SupportPlan.ENTERPRISE
    assert policy.billing_account == PAYER
    assert policy.per_account is False
    assert policy.scope_accounts == frozenset({PAYER, MEMBER})
    assert policy.account_in_scope(MEMBER)
    assert not policy.account_in_scope(OTHER)
    assert policy.product_code == "AWSSupportEnterprise"
    assert policy.product_name == "AWS Support (Enterprise)"


def test_resolve_support_honours_an_explicit_billing_account() -> None:
    """A declared billing account overrides the default, and scopes the fee to itself."""
    accounts = [_account(PAYER), _account(MEMBER, payer=PAYER)]
    policy = _policy("business", accounts=accounts, billing_account=MEMBER)

    assert policy.billing_account == MEMBER
    assert policy.scope_accounts == frozenset({MEMBER})


def test_resolve_support_rejects_an_undeclared_billing_account() -> None:
    """A billing account the scenario does not declare fails at load time."""
    with pytest.raises(ValidationError, match="not a declared account"):
        _scenario(support={"plan": "business", "billing_account": OTHER})

    scenario = _scenario(support={"plan": "business"}).model_copy(
        update={"support": SupportConfig(plan="business", billing_account=OTHER)}
    )
    with pytest.raises(ValueError, match="not a declared account"):
        resolve_support(scenario)


def test_support_policy_exposes_the_schedule_details() -> None:
    """Every plan resolves to its documented schedule and names."""
    expected = {
        "developer": ("AWSSupportDeveloper", "AWS Support (Developer)", True),
        "business": ("AWSSupportBusiness", "AWS Support (Business)", True),
        "enterprise_on_ramp": ("AWSSupportEnterprise", "AWS Enterprise On Ramp", False),
        "enterprise": ("AWSSupportEnterprise", "AWS Support (Enterprise)", False),
    }
    for plan, (product_code, product_name, per_account) in expected.items():
        policy = _policy(plan)
        assert policy.product_code == product_code
        assert policy.product_name == product_name
        assert policy.line_item_description == product_name
        assert policy.per_account is per_account
        assert policy.discount_service_key == "support"
        assert policy.schedule is SUPPORT_SCHEDULES[SupportPlan(plan)]


# --------------------------------------------------------------------------- the fee base


def test_fee_base_reads_charges_for_the_period_and_scope_only() -> None:
    """Another account's charges and another period's charges are not the base."""
    policy = _policy("business")
    costs = _costs(
        (_key(PAYER), Decimal("1000")),
        (_key(MEMBER), Decimal("9000")),
        (_key(PAYER, period_start=FEB), Decimal("7000")),
    )

    assert support_fee_base(policy, costs, JAN) == Decimal("1000")


def test_fee_base_accepts_the_base_cost_form() -> None:
    """The accumulator's ``BaseCost`` buckets read the same as its list form."""
    policy = _policy("business")
    costs = {_key(PAYER): BaseCost(charge=Decimal("1000"), eligible=Decimal("900"))}

    assert support_fee_base(policy, costs, JAN) == Decimal("1000")


def test_fee_base_excludes_support_product_codes() -> None:
    """Support is never charged on a support line that is already in the costs."""
    policy = _policy("business")
    costs = _costs(
        (_key(PAYER), Decimal("1000")),
        (_key(PAYER, product_code="AWSSupportBusiness"), Decimal("5000")),
        (_key(PAYER, product_code="AWSSupportEnterprise"), Decimal("5000")),
    )

    assert support_fee_base(policy, costs, JAN) == Decimal("1000")


def test_compute_period_support_ignores_another_accounts_charges() -> None:
    """A per-account plan bills only the billing account's own charges."""
    policy = _policy("business")
    costs = _costs(
        (_key(PAYER), Decimal("10000")),
        (_key(MEMBER), Decimal("10000")),
    )

    charge = compute_period_support(policy, costs=costs, period_start=JAN)

    assert charge.gross_base == Decimal("10000")
    assert charge.fee == Decimal("1000")


def test_compute_period_support_includes_the_payer_family_when_aggregated() -> None:
    """An aggregated plan sums the payer's and its members' charges."""
    accounts = [_account(PAYER), _account(MEMBER, payer=PAYER), _account(OTHER)]
    policy = _policy("enterprise", accounts=accounts)
    costs = _costs(
        (_key(PAYER), Decimal("100000")),
        (_key(MEMBER), Decimal("50000")),
        (_key(OTHER), Decimal("1000000")),
    )

    charge = compute_period_support(policy, costs=costs, period_start=JAN)

    assert charge.gross_base == Decimal("150000")
    assert charge.tiered_fee == Decimal("15000")
    assert charge.fee == Decimal("15000")


def test_marketplace_is_excluded_unless_opted_in() -> None:
    """Third-party Marketplace spend is not in the base by default."""
    costs = _costs(
        (
            _key(PAYER, product_code="mp-listing", billing_entity=MARKETPLACE_BILLING_ENTITY),
            Decimal("5000"),
        )
    )

    default = compute_period_support(_policy("business"), costs=costs, period_start=JAN)
    included = compute_period_support(
        _policy("business", include_marketplace=True), costs=costs, period_start=JAN
    )

    assert default.gross_base == 0
    assert default.fee == Decimal("100")
    assert included.gross_base == Decimal("5000")
    assert included.fee == Decimal("500")


def test_credits_reduce_the_base_only_when_included() -> None:
    """``include_credits`` decides whether credits lower the fee base."""
    costs = _costs((_key(PAYER), Decimal("5000")))

    ignored = compute_period_support(
        _policy("business"), costs=costs, period_start=JAN, credit_total=Decimal("1000")
    )
    applied = compute_period_support(
        _policy("business", include_credits=True),
        costs=costs,
        period_start=JAN,
        credit_total=Decimal("1000"),
    )

    assert ignored.gross_base == Decimal("5000")
    assert ignored.credits_applied == 0
    assert ignored.fee_base == Decimal("5000")
    assert ignored.fee == Decimal("500")
    assert applied.gross_base == Decimal("5000")
    assert applied.credits_applied == Decimal("1000")
    assert applied.fee_base == Decimal("4000")
    assert applied.fee == Decimal("400")


def test_credits_never_take_the_base_below_zero() -> None:
    """Credits larger than the base are clamped, and the minimum still applies."""
    costs = _costs((_key(PAYER), Decimal("1000")))

    charge = compute_period_support(
        _policy("business", include_credits=True),
        costs=costs,
        period_start=JAN,
        credit_total=Decimal("5000"),
    )

    assert charge.gross_base == Decimal("1000")
    assert charge.credits_applied == Decimal("1000")
    assert charge.fee_base == 0
    assert charge.fee == Decimal("100")


# --------------------------------------------------------------------------- credit totals


def test_credit_total_sums_only_credits_in_scope() -> None:
    """Only AWS-entity credits on in-scope accounts count."""
    accounts = [_account(PAYER), _account(MEMBER, payer=PAYER), _account(OTHER)]
    policy = _policy("enterprise", accounts=accounts)
    records = [
        _record(AdjustmentCategory.CREDIT, Decimal("-100")),
        _record(AdjustmentCategory.CREDIT, Decimal("-50"), account_id=MEMBER),
        _record(AdjustmentCategory.CREDIT, Decimal("-25"), account_id=OTHER),
        _record(
            AdjustmentCategory.CREDIT,
            Decimal("-10"),
            billing_entity=MARKETPLACE_BILLING_ENTITY,
        ),
        _record(AdjustmentCategory.REFUND, Decimal("-75")),
        _record(AdjustmentCategory.TAX, Decimal("20")),
    ]

    assert credit_total_for_period(records, policy) == Decimal("150")


def test_credit_total_for_per_account_policy_ignores_members() -> None:
    """A per-account plan sees only its own account's credits."""
    accounts = [_account(PAYER), _account(MEMBER, payer=PAYER)]
    policy = _policy("business", accounts=accounts)
    records = [
        _record(AdjustmentCategory.CREDIT, Decimal("-100")),
        _record(AdjustmentCategory.CREDIT, Decimal("-50"), account_id=MEMBER),
    ]

    assert credit_total_for_period(records, policy) == Decimal("100")
