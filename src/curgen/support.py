"""AWS Support plans: the scenario model and the monthly fee calculation.

AWS Support is billed as a monthly plan fee rather than as usage. Each plan has a public rate
schedule: a minimum monthly fee and a marginal percentage of the account's monthly AWS charges.
Business and Enterprise are tiered, so the fee is the sum of the percentage that applies to each
band; Developer and Enterprise On-Ramp are flat percentages. The plan fee is the greater of the
minimum and the tiered amount.

The *base* is the account's monthly gross AWS charges before discounts and credits. Marketplace
charges are excluded unless ``include_marketplace`` opts in, because they are third-party spend,
and support charges themselves are always excluded so the fee cannot compound. The base is a
monthly figure: the fee is computed per billing period and is not prorated, even when the first
or last simulated period is partial.

Whether the base is one account's charges or the whole payer family's follows AWS: Developer and
Business are billed per account, while Enterprise On-Ramp and Enterprise are aggregated across
every account under the same payer. :func:`resolve_support` produces the policy, and
:func:`compute_period_support` produces the charge every renderer (CUR 2.0 and ground truth)
shares, so their totals reconcile by construction.

Semantics, in one place:

* The legacy 2026 public list prices are the source of the schedules in :data:`SUPPORT_SCHEDULES`:
  Developer is 3% with a $29 minimum, Business is 10/7/5/3% with a $100 minimum, Enterprise is
  10/7/5/3% with a $15,000 minimum, and Enterprise On-Ramp is a flat 10% with a $5,500 minimum.
* Credits reduce the fee base only when ``include_credits`` is set, and never below zero. The
  rendered charge keeps both the gross base and the applied credits so ground truth can show the
  reconciliation.
* Amounts are rounded to six decimal places, the same precision as
  :data:`curgen.adjustments.SIX_PLACES`, so every consumer agrees to the last micro-dollar.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from curgen.adjustments import (
    AWS_BILLING_ENTITY,
    MARKETPLACE_BILLING_ENTITY,
    SIX_PLACES,
    AdjustmentCategory,
    BaseCost,
    BaseCostKey,
)

if TYPE_CHECKING:
    from collections.abc import Iterable

    from curgen.adjustments import AdjustmentRecord
    from curgen.scenario import ScenarioConfig

#: Product-code prefix every support charge carries. A fee base excludes these defensively, so a
#: support line already in the costs cannot make AWS Support charge for itself.
SUPPORT_PRODUCT_CODE_PREFIX = "AWSSupport"

#: Usage type of a support fee in CUR 2.0 and AWS's FOCUS 1.2 export.
SUPPORT_USAGE_TYPE = "Dollar"

#: Key the renderers resolve this scenario's discount rate under. It is deliberately absent from
#: :data:`curgen.discounts.DISCOUNTABLE_SERVICES`, so only the default rate ever applies.
SUPPORT_SERVICE_KEY = "support"

type CostMap = Mapping[BaseCostKey, BaseCost] | Mapping[BaseCostKey, list[Decimal]]


class SupportPlan(StrEnum):
    """An AWS Support plan a scenario can subscribe to."""

    NONE = "none"
    DEVELOPER = "developer"
    BUSINESS = "business"
    ENTERPRISE_ON_RAMP = "enterprise_on_ramp"
    ENTERPRISE = "enterprise"


@dataclass(frozen=True)
class SupportTier:
    """One band of a plan's marginal rate schedule.

    Attributes:
        lower: First dollar the band covers (inclusive).
        upper: Dollar the band ends at (exclusive), or ``None`` for the open-ended top band.
        rate: Fraction of the band's chargeable amount billed as support.
    """

    lower: Decimal
    upper: Decimal | None
    rate: Decimal


@dataclass(frozen=True)
class SupportPlanSchedule:
    """A plan's public list-price schedule.

    Attributes:
        plan: The plan this schedule belongs to.
        minimum_fee: Monthly minimum fee in USD, which the tiered amount never goes below.
        tiers: Marginal bands in ascending ``lower`` order.
        aggregated: Whether the fee is computed on the whole payer family's charges rather than
            one account's. True for both Enterprise plans, as AWS bills them.
        product_code: ``line_item_product_code`` of the rendered charge.
        product_name: Display name, also the line item's description.
    """

    plan: SupportPlan
    minimum_fee: Decimal
    tiers: tuple[SupportTier, ...]
    aggregated: bool
    product_code: str
    product_name: str


#: Every plan's public schedule except ``none``, which has no fee. The prices are AWS's legacy
#: 2026 public list prices, in USD.
SUPPORT_SCHEDULES: dict[SupportPlan, SupportPlanSchedule] = {
    SupportPlan.DEVELOPER: SupportPlanSchedule(
        plan=SupportPlan.DEVELOPER,
        minimum_fee=Decimal("29"),
        tiers=(SupportTier(Decimal(0), None, Decimal("0.03")),),
        aggregated=False,
        product_code="AWSSupportDeveloper",
        product_name="AWS Support (Developer)",
    ),
    SupportPlan.BUSINESS: SupportPlanSchedule(
        plan=SupportPlan.BUSINESS,
        minimum_fee=Decimal("100"),
        tiers=(
            SupportTier(Decimal(0), Decimal("10000"), Decimal("0.10")),
            SupportTier(Decimal("10000"), Decimal("80000"), Decimal("0.07")),
            SupportTier(Decimal("80000"), Decimal("250000"), Decimal("0.05")),
            SupportTier(Decimal("250000"), None, Decimal("0.03")),
        ),
        aggregated=False,
        product_code="AWSSupportBusiness",
        product_name="AWS Support (Business)",
    ),
    SupportPlan.ENTERPRISE_ON_RAMP: SupportPlanSchedule(
        plan=SupportPlan.ENTERPRISE_ON_RAMP,
        minimum_fee=Decimal("5500"),
        tiers=(SupportTier(Decimal(0), None, Decimal("0.10")),),
        aggregated=True,
        product_code="AWSSupportEnterprise",
        product_name="AWS Enterprise On Ramp",
    ),
    SupportPlan.ENTERPRISE: SupportPlanSchedule(
        plan=SupportPlan.ENTERPRISE,
        minimum_fee=Decimal("15000"),
        tiers=(
            SupportTier(Decimal(0), Decimal("150000"), Decimal("0.10")),
            SupportTier(Decimal("150000"), Decimal("500000"), Decimal("0.07")),
            SupportTier(Decimal("500000"), Decimal("1000000"), Decimal("0.05")),
            SupportTier(Decimal("1000000"), None, Decimal("0.03")),
        ),
        aggregated=True,
        product_code="AWSSupportEnterprise",
        product_name="AWS Support (Enterprise)",
    ),
}


@dataclass(frozen=True)
class TierCharge:
    """One band's contribution to a plan fee.

    Every band of the schedule appears, even when it is unused, so ground truth can show the
    marginal breakdown.

    Attributes:
        lower: First dollar the band covers (inclusive).
        upper: Dollar the band ends at (exclusive), or ``None`` for the open-ended top band.
        rate: Fraction of the chargeable amount billed as support.
        chargeable: Part of the fee base that fell inside this band.
        amount: ``chargeable * rate``, rounded to six decimal places.
    """

    lower: Decimal
    upper: Decimal | None
    rate: Decimal
    chargeable: Decimal
    amount: Decimal


@dataclass(frozen=True)
class SupportCharge:
    """One billing period's AWS Support charge.

    Attributes:
        plan: The plan billed.
        gross_base: Monthly AWS charges before credits, excluding support itself and Marketplace
            unless the policy opts in.
        credits_applied: USD credits actually subtracted from the base.
        fee_base: Base the tiers were applied to (``gross_base - credits_applied``, at least 0).
        tiered_fee: Sum of the tier amounts, before the minimum is applied.
        minimum_fee: The plan's monthly minimum.
        fee: The gross monthly fee, ``max(minimum_fee, tiered_fee)``, rounded to six decimals.
        tiers: One entry per band of the schedule, in ascending band order.
    """

    plan: SupportPlan
    gross_base: Decimal
    credits_applied: Decimal
    fee_base: Decimal
    tiered_fee: Decimal
    minimum_fee: Decimal
    fee: Decimal
    tiers: tuple[TierCharge, ...]


class SupportConfig(BaseModel):
    """An AWS Support plan declared under ``support:``.

    Attributes:
        plan: ``none``, ``developer``, ``business``, ``enterprise_on_ramp`` or ``enterprise``.
            ``none`` (the default) bills nothing.
        billing_account: The account that receives the charge. Defaults to the scenario's
            management account, or the first declared account when there is no single payer.
        include_marketplace: Whether Marketplace charges are part of the fee base. Default
            ``false``, matching AWS: support is charged on AWS's own spend.
        include_credits: Whether credits reduce the fee base. Default ``false``: the fee is
            charged on gross charges.
    """

    model_config = ConfigDict(extra="forbid")

    plan: Literal["none", "developer", "business", "enterprise_on_ramp", "enterprise"] = Field(
        default="none", description="AWS Support plan, or none to bill no support"
    )
    billing_account: str | None = Field(
        default=None, description="Account that receives the support charge"
    )
    include_marketplace: bool = Field(
        default=False, description="Include third-party AWS Marketplace charges in the fee base"
    )
    include_credits: bool = Field(default=False, description="Reduce the fee base by credits")

    @field_validator("billing_account")
    @classmethod
    def validate_billing_account(cls, v: str | None) -> str | None:
        """Validate that a billing account, if set, is a 12-digit string."""
        if v is None:
            return v
        if not v.isdigit() or len(v) != 12:
            raise ValueError(f"Account ID must be a 12-digit string, got: '{v}'")
        return v


@dataclass(frozen=True)
class SupportPolicy:
    """A resolved support plan: schedule, account scope and the renderers' knobs.

    Attributes:
        plan: The billing plan.
        schedule: The plan's public schedule.
        billing_account: The account that receives the charge.
        include_marketplace: Whether Marketplace charges are part of the fee base.
        include_credits: Whether credits reduce the fee base.
        scope_accounts: Accounts whose charges form the fee base: just ``billing_account`` for a
            per-account plan, or the whole payer family for an aggregated one.
    """

    plan: SupportPlan
    schedule: SupportPlanSchedule
    billing_account: str
    include_marketplace: bool
    include_credits: bool
    scope_accounts: frozenset[str]

    @property
    def per_account(self) -> bool:
        """Whether the fee is computed on one account's charges rather than the payer family's."""
        return not self.schedule.aggregated

    @property
    def product_code(self) -> str:
        """``line_item_product_code`` of the rendered charge."""
        return self.schedule.product_code

    @property
    def product_name(self) -> str:
        """The plan's display name."""
        return self.schedule.product_name

    @property
    def line_item_description(self) -> str:
        """``line_item_line_item_description`` of the rendered charge."""
        return self.schedule.product_name

    @property
    def discount_service_key(self) -> str:
        """The key renderers resolve this scenario's discount rate under."""
        return SUPPORT_SERVICE_KEY

    def account_in_scope(self, account_id: str) -> bool:
        """Whether that account's charges form this policy's fee base."""
        return account_id in self.scope_accounts


def resolve_support(scenario: ScenarioConfig) -> SupportPolicy | None:
    """Resolve and validate the scenario's support plan.

    The default billing account is the scenario's management account -- the one account another
    account references as ``payer_account_id``. With no single payer, or several, the first
    declared account receives the charge, matching how the rest of the scenario defaults.

    Args:
        scenario: The validated scenario.

    Returns:
        The policy every renderer feeds base costs into, or ``None`` when no support block is
        declared or the plan is ``none``.

    Raises:
        ValueError: If ``support.billing_account`` names an account the scenario does not
            declare.
    """
    config = scenario.support
    if config is None:
        return None
    plan = SupportPlan(config.plan)
    if plan is SupportPlan.NONE:
        return None

    accounts = scenario.simulation.accounts
    declared = {account.id for account in accounts}
    payer_ids = {
        account.payer_account_id for account in accounts if account.payer_account_id is not None
    }
    if config.billing_account is not None:
        billing_account = config.billing_account
        if billing_account not in declared:
            raise ValueError(
                f"support.billing_account names account {billing_account!r}, which is not a "
                f"declared account id. Declared accounts: {', '.join(sorted(declared))}."
            )
    elif len(payer_ids) == 1:
        billing_account = next(iter(payer_ids))
    else:
        billing_account = accounts[0].id

    schedule = SUPPORT_SCHEDULES[plan]
    scope = {billing_account}
    if schedule.aggregated:
        scope |= {account.id for account in accounts if account.payer_account_id == billing_account}
    return SupportPolicy(
        plan=plan,
        schedule=schedule,
        billing_account=billing_account,
        include_marketplace=config.include_marketplace,
        include_credits=config.include_credits,
        scope_accounts=frozenset(scope),
    )


def compute_support_charge(
    plan: SupportPlan,
    fee_base: Decimal,
    *,
    gross_base: Decimal | None = None,
    credits_applied: Decimal = Decimal(0),
) -> SupportCharge:
    """Compute one billing period's support fee from its already-aggregated base.

    Args:
        plan: The plan to bill. ``none`` has no schedule and is rejected.
        fee_base: Monthly charges the tiers apply to, after any credits and not below zero.
        gross_base: Charges before credits, kept on the result for reconciliation. Defaults to
            ``fee_base``.
        credits_applied: USD credits already subtracted from the gross base.

    Returns:
        The charge, with one :class:`TierCharge` per schedule band.

    Raises:
        ValueError: If ``plan`` is ``SupportPlan.NONE``, which has no schedule.
    """
    if plan is SupportPlan.NONE:
        raise ValueError("SupportPlan.NONE has no schedule and cannot produce a fee")
    schedule = SUPPORT_SCHEDULES[plan]
    base = max(fee_base, Decimal(0))
    tiers: list[TierCharge] = []
    for tier in schedule.tiers:
        if base <= tier.lower:
            chargeable = Decimal(0)
        else:
            top = base if tier.upper is None else min(base, tier.upper)
            chargeable = top - tier.lower
        tiers.append(
            TierCharge(
                lower=tier.lower,
                upper=tier.upper,
                rate=tier.rate,
                chargeable=chargeable,
                amount=_round(chargeable * tier.rate),
            )
        )
    tiered_fee = sum((tier.amount for tier in tiers), Decimal(0))
    return SupportCharge(
        plan=plan,
        gross_base=_round(gross_base if gross_base is not None else base),
        credits_applied=credits_applied,
        fee_base=base,
        tiered_fee=tiered_fee,
        minimum_fee=schedule.minimum_fee,
        fee=_round(max(schedule.minimum_fee, tiered_fee)),
        tiers=tuple(tiers),
    )


def support_fee_base(
    policy: SupportPolicy,
    costs: CostMap,
    period_start: datetime,
) -> Decimal:
    """Sum one billing period's gross AWS charges that the support fee applies to.

    Args:
        policy: The resolved support policy.
        costs: Base costs for the whole run, as accumulated by
            :class:`curgen.adjustments.BaseCostAccumulator`; entries outside ``period_start``,
            other accounts and excluded billing entities are ignored.
        period_start: The billing period's start.

    Returns:
        The period's gross base for the policy's scope, before credits.
    """
    period = _utc(period_start)
    entities = {AWS_BILLING_ENTITY}
    if policy.include_marketplace:
        entities.add(MARKETPLACE_BILLING_ENTITY)
    total = Decimal(0)
    for key, value in costs.items():
        if _utc(key.period_start) != period:
            continue
        if key.account_id not in policy.scope_accounts:
            continue
        if key.billing_entity not in entities:
            continue
        if key.product_code.startswith(SUPPORT_PRODUCT_CODE_PREFIX):
            continue
        total += _charge_of(value)
    return _round(total)


def credit_total_for_period(
    records: Iterable[AdjustmentRecord],
    policy: SupportPolicy,
) -> Decimal:
    """Sum the credits that may reduce one period's support fee base.

    Only AWS-entity credit records on accounts in the policy's scope count. Marketplace credits
    and credits on unrelated accounts never reduce AWS Support's base.

    Args:
        records: The period's adjustment records, as :func:`curgen.adjustments.compute_adjustments`
            returned them. Credit amounts are negative.
        policy: The resolved support policy.

    Returns:
        The positive credit total, in USD.
    """
    total = Decimal(0)
    for record in records:
        if record.category is not AdjustmentCategory.CREDIT:
            continue
        if record.account_id not in policy.scope_accounts:
            continue
        if record.billing_entity != AWS_BILLING_ENTITY:
            continue
        if record.amount > 0:
            continue
        total -= record.amount
    return _round(total)


def compute_period_support(
    policy: SupportPolicy,
    *,
    costs: CostMap,
    period_start: datetime,
    credit_total: Decimal = Decimal(0),
) -> SupportCharge:
    """Compute one billing period's support charge for a resolved policy.

    This is the single implementation the CUR 2.0 renderer and ground truth share. Feed it the
    same base costs and credits and it returns the same charge.

    Args:
        policy: The resolved support policy.
        costs: Base costs for the whole run, as accumulated by
            :class:`curgen.adjustments.BaseCostAccumulator`.
        period_start: The billing period's start.
        credit_total: Credits available to reduce the base, normally from
            :func:`credit_total_for_period`. Ignored unless the policy includes credits.

    Returns:
        The period's charge, including the marginal tier breakdown.
    """
    gross_base = support_fee_base(policy, costs, period_start)
    credits_applied = Decimal(0)
    if policy.include_credits and credit_total > 0:
        credits_applied = min(credit_total, gross_base)
    fee_base = gross_base - credits_applied
    return compute_support_charge(
        policy.plan,
        fee_base,
        gross_base=gross_base,
        credits_applied=credits_applied,
    )


def _charge_of(value: BaseCost | list[Decimal]) -> Decimal:
    """Read a bucket's charge, accepting the accumulator's list form."""
    if isinstance(value, BaseCost):
        return value.charge
    return value[0]


def _round(value: Decimal) -> Decimal:
    """Round to the shared six-decimal precision."""
    return value.quantize(SIX_PLACES, rounding=ROUND_HALF_UP)


def _utc(value: datetime) -> datetime:
    """Return ``value`` as aware UTC; naive values are read as UTC."""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
