"""Credits, refunds and tax line items: the scenario model and the calculation.

A real CUR 2.0 invoice does not stop at charges. It also carries ``Credit``,
``Refund`` and ``Tax`` line items, and FOCUS expresses the same three things as
the ``Credit``, ``Adjustment`` and ``Tax`` charge categories. CURGen models all
three as declared scenario lists under ``credits:``, ``refunds:`` and ``tax:``.

The three renderers must agree, so the money is computed exactly once. This
module holds the only implementation:

* the scenario models (:class:`CreditConfig`, :class:`RefundConfig`,
  :class:`TaxConfig`) and their resolution against the run window
  (:func:`resolve_adjustments`), following the same pattern as
  :mod:`curgen.marketplace`;
* the base-cost accumulator every renderer feeds with its own charges
  (:class:`BaseCostAccumulator`), keyed by billing period, usage account,
  product code, billing entity and usage date;
* the pure calculation (:func:`compute_adjustments`), which turns one billing
  period's base costs into the period's adjustment records.

No renderer derives an adjustment amount itself: CUR 2.0, FOCUS and ground
truth all feed the same base costs in and render the same records out, so their
totals reconcile by construction.

Semantics, in one place:

* A **credit** is a USD balance applied to the *credit-eligible* cost of
  AWS-entity usage and recurring-fee rows. Upfront fees and Marketplace are
  never eligible. Credits are applied chronologically by day, soonest-expiring
  first (declaration order breaks ties), then by sorted account and product
  code. A credit never exceeds its remaining balance or the eligible cost it is
  applied to, so two credits cannot use the same charge. The balance carries
  across billing periods. Only usage dated in ``[start, expires)`` is eligible.
* A **refund** is a one-off negative charge on a declared account and product
  code, dated inside the run. It reduces that key's tax base.
* **Tax** is a rate applied to the period's net charges per
  ``(account, product code, billing entity)``, after credits and refunds. Each
  tax entry taxes the same base independently; nothing compounds. A key whose
  net base is zero or negative produces no tax row.

This module is deliberately free of Polars/FOCUS/CUR vocabulary: renderers group
their own rows, hand the accumulator plain values, and render the resulting
records.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from curgen.timestamps import date_input_to_utc

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from curgen.scenario import ScenarioConfig

#: ``bill_billing_entity`` for AWS's own charges.
AWS_BILLING_ENTITY = "AWS"

#: ``bill_billing_entity`` for third-party Marketplace charges.
MARKETPLACE_BILLING_ENTITY = "AWS Marketplace"

#: The billing entities a tax entry may target.
BILLING_ENTITIES: tuple[str, ...] = (AWS_BILLING_ENTITY, MARKETPLACE_BILLING_ENTITY)

#: Adjustment amounts and base costs are rounded here, so every renderer's
#: output agrees to the last micro-dollar.
SIX_PLACES = Decimal("0.000001")

#: CUR 2.0 line-item types of the rows an adjustment renders as. They are also
#: what tests and consumers filter on to separate charges from adjustments.
ADJUSTMENT_LINE_ITEM_TYPES: tuple[str, ...] = ("Credit", "Refund", "Tax")

_HOUR = timedelta(hours=1)
#: A refund covers one hour, from midnight UTC on its date or the run start.
_REFUND_HOUR = time.min


class CreditConfig(BaseModel):
    """A credit declared under ``credits:``.

    Attributes:
        name: Unique name within the scenario, rendered as the credit's
            description.
        amount: USD balance the credit may apply, over the whole run.
        start: First day the credit applies to. Defaults to the run's start
            date. Usage before this date is not eligible.
        expires: Day the credit stops applying (exclusive). ``None`` keeps it
            live to the end of the run.
        account_ids: Only these accounts' charges are eligible. ``None`` means
            every account.
        product_codes: Only these product codes' charges are eligible (for
            example ``AmazonEC2``). ``None`` means every product code.
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1)
    amount: Decimal = Field(..., gt=0)
    start: date | None = None
    expires: date | None = None
    account_ids: list[str] | None = None
    product_codes: list[str] | None = None

    _utc_days = field_validator("start", "expires", mode="before")(date_input_to_utc)

    @field_validator("account_ids", "product_codes")
    @classmethod
    def reject_empty_entries(cls, v: list[str] | None) -> list[str] | None:
        """Reject a filter with a blank entry, which could never match anything."""
        if v is not None:
            if not v:
                raise ValueError("a filter list must name at least one value; omit it instead")
            if any(not entry.strip() for entry in v):
                raise ValueError("filter entries must be non-empty strings")
        return v


class RefundConfig(BaseModel):
    """A refund declared under ``refunds:``.

    Attributes:
        name: Unique name within the scenario, rendered as the refund's
            description.
        amount: USD refunded, emitted as a negative charge.
        date: Day of the refund. Must fall inside the run.
        account_id: The declared account the refund belongs to.
        product_code: The product code the refund is attributed to.
        resource_id: Optional resource billed to that account and product code
            during the run. When given it is validated against the run's
            resources and the run fails with a clear error if it never billed.
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1)
    amount: Decimal = Field(..., gt=0)
    date: date
    account_id: str = Field(..., min_length=1)
    product_code: str = Field(..., min_length=1)
    resource_id: str | None = Field(default=None, min_length=1)

    _utc_day = field_validator("date", mode="before")(date_input_to_utc)


class TaxConfig(BaseModel):
    """A tax entry declared under ``tax:``.

    Attributes:
        tax_type: The tax name, e.g. ``VAT``, ``USSalesTax`` or ``GST``. It is
            rendered as ``line_item_tax_type`` and in the row description.
        rate: The rate applied, as a fraction between 0 and 1 (``0.2`` is 20%).
        billing_entity: Which billing entity's charges are taxed:
            ``AWS`` (the default) or ``AWS Marketplace``.
        account_ids: Only these accounts are taxed. ``None`` means every
            account.
    """

    model_config = ConfigDict(extra="forbid")

    tax_type: str = Field(..., min_length=1)
    rate: Decimal = Field(..., gt=0, lt=1)
    billing_entity: Literal["AWS", "AWS Marketplace"] = "AWS"
    account_ids: list[str] | None = None

    @field_validator("account_ids")
    @classmethod
    def reject_empty_account_filter(cls, v: list[str] | None) -> list[str] | None:
        """Reject an empty or blank account filter."""
        if v is not None:
            if not v:
                raise ValueError("account_ids must name at least one account; omit it instead")
            if any(not entry.strip() for entry in v):
                raise ValueError("account_ids entries must be non-empty strings")
        return v


@dataclass(frozen=True)
class ResolvedCredit:
    """A credit with defaults filled and its window resolved to dates.

    Attributes:
        index: Position in the scenario's ``credits`` list, the tie-breaker
            after expiry.
        name: The scenario name.
        amount: Total USD balance.
        start: First eligible day (inclusive).
        expires: First ineligible day (exclusive), or ``None``.
        account_ids: Eligible accounts, or ``None`` for all.
        product_codes: Eligible product codes, or ``None`` for all.
    """

    index: int
    name: str
    amount: Decimal
    start: date
    expires: date | None
    account_ids: frozenset[str] | None
    product_codes: frozenset[str] | None

    def applies_on(self, day: date) -> bool:
        """Whether usage dated ``day`` is eligible for this credit."""
        return day >= self.start and (self.expires is None or day < self.expires)

    def matches(self, account_id: str, product_code: str) -> bool:
        """Whether this credit may apply to that account's and product's charges."""
        if self.account_ids is not None and account_id not in self.account_ids:
            return False
        return self.product_codes is None or product_code in self.product_codes

    @property
    def sort_key(self) -> tuple[bool, date, int]:
        """Soonest-expiring first, then declaration order."""
        return (self.expires is None, self.expires or date.max, self.index)


@dataclass(frozen=True)
class ResolvedRefund:
    """A refund with its date resolved to an instant.

    Attributes:
        index: Position in the scenario's ``refunds`` list.
        name: The scenario name.
        amount: USD refunded (positive here; rendered negative).
        at: Midnight UTC on the refund's date, or the run's start if that is later.
        account_id: The account refunded.
        product_code: The product code refunded.
        resource_id: Optional resource, validated against the run.
    """

    index: int
    name: str
    amount: Decimal
    at: datetime
    account_id: str
    product_code: str
    resource_id: str | None

    @property
    def usage_end(self) -> datetime:
        """End of the refund row's one-hour window."""
        return self.at + _HOUR


@dataclass(frozen=True)
class ResolvedTax:
    """A tax entry with its accounts resolved.

    Attributes:
        index: Position in the scenario's ``tax`` list.
        tax_type: The tax name.
        rate: The fraction applied to the net base.
        billing_entity: The entity whose charges are taxed.
        account_ids: Taxed accounts, or ``None`` for all.
    """

    index: int
    tax_type: str
    rate: Decimal
    billing_entity: str
    account_ids: frozenset[str] | None

    def matches(self, account_id: str) -> bool:
        """Whether this entry taxes that account."""
        return self.account_ids is None or account_id in self.account_ids


@dataclass(frozen=True)
class ResolvedAdjustments:
    """The scenario's resolved credits, refunds and tax entries.

    Attributes:
        credits: Credits in declaration order.
        refunds: Refunds in declaration order.
        taxes: Tax entries in declaration order.
    """

    credits: tuple[ResolvedCredit, ...] = ()
    refunds: tuple[ResolvedRefund, ...] = ()
    taxes: tuple[ResolvedTax, ...] = ()

    @property
    def is_empty(self) -> bool:
        """Whether the scenario declares no adjustment at all."""
        return not (self.credits or self.refunds or self.taxes)


#: The value a run without any declared adjustment uses, and the default every
#: observer takes: it takes each observer's untouched fast path.
EMPTY_ADJUSTMENTS = ResolvedAdjustments()


class AdjustmentCategory(StrEnum):
    """What an adjustment record is."""

    CREDIT = "credit"
    REFUND = "refund"
    TAX = "tax"


@dataclass(frozen=True)
class BaseCostKey:
    """How a charge is bucketed before adjustments are computed.

    Attributes:
        period_start: Start of the billing period the charge belongs to.
        account_id: The usage account.
        product_code: The CUR product code (``AmazonEC2``, a listing's code, ...).
        billing_entity: ``AWS`` or ``AWS Marketplace``.
        usage_date: The UTC day the charge is dated.
    """

    period_start: datetime
    account_id: str
    product_code: str
    billing_entity: str
    usage_date: date


@dataclass(frozen=True)
class BaseCost:
    """One bucket's charges.

    Attributes:
        charge: Every charge of the bucket, upfront fees included, before any
            adjustment.
        eligible: The part a credit may apply to: AWS-entity usage and
            recurring-fee rows, excluding upfront fees and Marketplace.
    """

    charge: Decimal
    eligible: Decimal


class BaseCostAccumulator:
    """Collects a renderer's own charges into adjustment-ready buckets.

    Every observer builds one of these while it streams its rows and hands the
    result to :func:`compute_adjustments`. Accumulating small buckets (one per
    period, account, product code, entity and day) keeps memory bounded: a run
    with hundreds of thousands of rows still produces only thousands of
    buckets.
    """

    def __init__(self) -> None:
        """Start with no buckets and no seen resources."""
        self.costs: dict[BaseCostKey, list[Decimal]] = {}
        #: ``(account_id, product_code, resource_id)`` triples that billed, so a
        #: refund naming a resource can be validated once the run is over.
        self.resources: set[tuple[str, str, str]] = set()

    def add(
        self,
        *,
        period_start: datetime,
        account_id: str,
        product_code: str,
        billing_entity: str,
        usage_date: date,
        amount: Decimal | float | int,
        eligible: Decimal | float | int = 0,
        resource_id: str | None = None,
    ) -> None:
        """Add one charge to its bucket.

        Args:
            period_start: Start of the charge's billing period.
            account_id: The usage account.
            product_code: The CUR product code.
            billing_entity: ``AWS`` or ``AWS Marketplace``.
            usage_date: The charge's UTC day.
            amount: The charge, in USD.
            eligible: The part of ``amount`` a credit may apply to.
            resource_id: The billed resource, when the row has one.
        """
        key = BaseCostKey(period_start, account_id, product_code, billing_entity, usage_date)
        bucket = self.costs.setdefault(key, [Decimal(0), Decimal(0)])
        bucket[0] += _decimal(amount)
        bucket[1] += _decimal(eligible)
        if resource_id:
            self.resources.add((account_id, product_code, resource_id))

    def note_resource(self, account_id: str, product_code: str, resource_id: str) -> None:
        """Record that a resource billed, for refund validation.

        Args:
            account_id: The account the resource billed to.
            product_code: The product code it billed under.
            resource_id: The resource's ID.
        """
        if resource_id:
            self.resources.add((account_id, product_code, resource_id))

    def merge(self, other: BaseCostAccumulator) -> None:
        """Fold another accumulator's buckets and billed resources into this one.

        Keys include ``period_start`` (and ``usage_date``), so per-period
        accumulators have disjoint keys: a missing bucket copies the other's
        exact ``Decimal`` charge and eligible values, and an existing one adds
        them with exact ``Decimal`` addition. Merging therefore yields the same
        totals as adding every charge directly to this accumulator, regardless
        of how the work was split across threads. Callers serialize merges into
        a shared accumulator (CUR 2.0 orders its period tails with events, so
        only one period touches the run-wide accumulator at a time); no lock is
        needed when that ordering holds.

        Args:
            other: The accumulator to merge from. Its dict and set are not
                modified, and its ``Decimal`` values are immutable, so copying
                them is safe.
        """
        for key, (charge, eligible) in other.costs.items():
            bucket = self.costs.get(key)
            if bucket is None:
                self.costs[key] = [charge, eligible]
            else:
                bucket[0] += charge
                bucket[1] += eligible
        self.resources.update(other.resources)


def validate_refund_resources(
    adjustments: ResolvedAdjustments, billed: Iterable[tuple[str, str, str]]
) -> None:
    """Reject a refund naming a resource that never billed as declared.

    A refund may name the resource it corrects. The renderers know which
    resources billed only once their rows are resolved, so this is called after
    that point -- before any adjustment is written, where the renderer can.

    Args:
        adjustments: The resolved adjustments to check.
        billed: ``(account_id, product_code, resource_id)`` triples that billed.

    Raises:
        ValueError: If a refund names a resource that never billed to its
            account and product code during the run.
    """
    seen = billed if isinstance(billed, set) else set(billed)
    for refund in adjustments.refunds:
        if refund.resource_id is None:
            continue
        if (refund.account_id, refund.product_code, refund.resource_id) not in seen:
            raise ValueError(
                f"Refund {refund.name!r} (refunds[{refund.index}]) names resource "
                f"{refund.resource_id!r}, which is not billed to account "
                f"{refund.account_id} under product code {refund.product_code!r} during the "
                "run. Remove resource_id, or name a resource that account bills under that "
                "product code."
            )


@dataclass(frozen=True)
class AdjustmentState:
    """Credit balances carried from one billing period to the next.

    Attributes:
        balances: Remaining USD balance per credit, in declaration order.
    """

    balances: tuple[Decimal, ...] = ()


def initial_state(adjustments: ResolvedAdjustments) -> AdjustmentState:
    """Return a state with every credit at its full declared balance."""
    return AdjustmentState(tuple(credit.amount for credit in adjustments.credits))


@dataclass(frozen=True)
class AdjustmentRecord:
    """One rendered adjustment line item.

    Attributes:
        category: Credit, refund or tax.
        name: The credit or refund name, or the tax type.
        period_start: Start of the billing period the record belongs to.
        period_end: End of that billing period.
        usage_start: Start of the usage the record covers: the refund's hour, or the
            billing period clipped to the run.
        usage_end: Exclusive end of that usage.
        account_id: The usage account.
        product_code: The CUR product code.
        billing_entity: ``AWS`` or ``AWS Marketplace``.
        amount: Signed USD amount: negative for credits and refunds, positive
            for tax.
        tax_type: The tax type on tax records, else ``None``.
        resource_id: The refunded resource on refund records that name one.
    """

    category: AdjustmentCategory
    name: str
    period_start: datetime
    period_end: datetime
    usage_start: datetime
    usage_end: datetime
    account_id: str
    product_code: str
    billing_entity: str
    amount: Decimal
    tax_type: str | None = None
    resource_id: str | None = None

    @property
    def charge_period(self) -> tuple[datetime, datetime]:
        """The billed row's ``(start, exclusive end)``, in CUR 2.0 and FOCUS alike.

        AWS bills a tax or refund over the whole billing period; a credit keeps the
        window it covers.
        """
        if self.category is AdjustmentCategory.CREDIT:
            return self.usage_start, self.usage_end
        return self.period_start, self.period_end

    @property
    def description(self) -> str:
        """The line item's human-readable description."""
        if self.category is AdjustmentCategory.TAX:
            return f"{self.tax_type} on {self.billing_entity} charges"
        return self.name


def _decimal(value: Decimal | float | int | str) -> Decimal:
    """Convert a value to an exact ``Decimal`` without binary float noise."""
    if isinstance(value, Decimal):
        return value
    if isinstance(value, float):
        return Decimal(f"{value:.10f}")
    return Decimal(value)


def _round(value: Decimal) -> Decimal:
    """Round to the shared six-decimal precision."""
    return value.quantize(SIX_PLACES, rounding=ROUND_HALF_UP)


def _as_datetime(day: date) -> datetime:
    """Midnight UTC on ``day``."""
    return datetime.combine(day, _REFUND_HOUR, tzinfo=UTC)


def _as_date(value: datetime) -> date:
    """The UTC day of ``value`` (naive values are read as UTC)."""
    return _utc(value).date()


def _utc(value: datetime) -> datetime:
    """Return ``value`` as aware UTC; naive values are read as UTC."""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def resolve_adjustments(scenario: ScenarioConfig) -> ResolvedAdjustments:
    """Resolve and validate the scenario's credits, refunds and tax entries.

    Dates are validated against the run window and account filters against the
    declared accounts, the same way :mod:`curgen.marketplace` validates its
    subscriptions. Refund resource IDs cannot be checked here -- no resource
    exists yet -- so the renderers check them once the run is over (see
    :func:`validate_refund_resources`).

    Args:
        scenario: The validated scenario.

    Returns:
        The resolved adjustments, each list in declaration order.

    Raises:
        ValueError: If an entry names an undeclared account, a duplicate name,
            a date outside the run, or an empty window.
    """
    accounts = scenario.simulation.accounts
    declared_accounts = {account.id for account in accounts}
    sim_start = _utc(scenario.simulation.start_date)
    sim_end = sim_start + timedelta(hours=scenario.simulation.duration_hours)
    first_day = sim_start.date()
    end_day = sim_end.date()

    # Ground truth steps whole hours from the run's start while CUR 2.0 and FOCUS
    # bill clock hours. Off the hour, the two disagree about which billing period
    # an hour falls in, so the tax base would differ between outputs.
    declared = scenario.credits or scenario.refunds or scenario.tax
    if declared and (sim_start.minute or sim_start.second or sim_start.microsecond):
        raise ValueError(
            "credits, refunds and tax need simulation.start_date on the hour, got "
            f"{sim_start.isoformat()}."
        )

    def _check_account(account_id: str, label: str) -> None:
        if account_id not in declared_accounts:
            raise ValueError(
                f"{label} names account {account_id!r}, which is not a declared account id. "
                f"Declared accounts: {', '.join(sorted(declared_accounts))}."
            )

    credits: list[ResolvedCredit] = []
    seen_credit_names: set[str] = set()
    for index, credit in enumerate(scenario.credits):
        label = f"Credit {credit.name!r} (credits[{index}])"
        if credit.name in seen_credit_names:
            raise ValueError(f"{label} reuses a name; credit names must be unique.")
        seen_credit_names.add(credit.name)
        start = credit.start or first_day
        if start < first_day or start >= end_day:
            raise ValueError(
                f"{label} starts on {start}, outside the run "
                f"({first_day} to {end_day}, end exclusive). Move it inside the run or "
                "change simulation.start_date/duration_hours."
            )
        if credit.expires is not None and credit.expires <= start:
            raise ValueError(
                f"{label} expires on {credit.expires}, at or before its start ({start}). "
                "The expiry is exclusive, so it must be a later date."
            )
        if credit.account_ids is not None:
            for account_id in credit.account_ids:
                _check_account(account_id, label)
        credits.append(
            ResolvedCredit(
                index=index,
                name=credit.name,
                amount=credit.amount,
                start=start,
                expires=credit.expires,
                account_ids=(
                    frozenset(credit.account_ids) if credit.account_ids is not None else None
                ),
                product_codes=(
                    frozenset(credit.product_codes) if credit.product_codes is not None else None
                ),
            )
        )

    refunds: list[ResolvedRefund] = []
    seen_refund_names: set[str] = set()
    for index, refund in enumerate(scenario.refunds):
        label = f"Refund {refund.name!r} (refunds[{index}])"
        if refund.name in seen_refund_names:
            raise ValueError(f"{label} reuses a name; refund names must be unique.")
        seen_refund_names.add(refund.name)
        _check_account(refund.account_id, label)
        # A run may start after midnight, so a refund dated on its first day is
        # billed from the run's start rather than from midnight.
        midnight = _as_datetime(refund.date)
        at = max(midnight, sim_start)
        if refund.date < first_day or midnight >= sim_end:
            raise ValueError(
                f"{label} is dated {refund.date}, outside the run "
                f"({sim_start.isoformat()} to {sim_end.isoformat()}, end exclusive). "
                "A refund must fall inside the run so its billing period exists."
            )
        refunds.append(
            ResolvedRefund(
                index=index,
                name=refund.name,
                amount=refund.amount,
                at=at,
                account_id=refund.account_id,
                product_code=refund.product_code,
                resource_id=refund.resource_id,
            )
        )

    taxes: list[ResolvedTax] = []
    for index, tax in enumerate(scenario.tax):
        label = f"Tax entry {tax.tax_type!r} (tax[{index}])"
        if tax.account_ids is not None:
            for account_id in tax.account_ids:
                _check_account(account_id, label)
        taxes.append(
            ResolvedTax(
                index=index,
                tax_type=tax.tax_type,
                rate=tax.rate,
                billing_entity=tax.billing_entity,
                account_ids=(frozenset(tax.account_ids) if tax.account_ids is not None else None),
            )
        )

    return ResolvedAdjustments(credits=tuple(credits), refunds=tuple(refunds), taxes=tuple(taxes))


def compute_adjustments(
    adjustments: ResolvedAdjustments,
    *,
    period_start: datetime,
    period_end: datetime,
    run_start: datetime,
    run_end: datetime,
    costs: Mapping[BaseCostKey, BaseCost] | Mapping[BaseCostKey, list[Decimal]],
    state: AdjustmentState,
) -> tuple[list[AdjustmentRecord], AdjustmentState]:
    """Compute one billing period's adjustment records from its base costs.

    This is the one implementation CUR 2.0, FOCUS and ground truth share. Feed
    it the same base costs and the same incoming state and it returns the same
    records, whatever renderer asked.

    Args:
        adjustments: The scenario's resolved adjustments.
        period_start: The billing period's start.
        period_end: The billing period's end (exclusive).
        run_start: The simulation window's start.
        run_end: The simulation window's end (exclusive).
        costs: Base costs for the whole run, as accumulated by
            :class:`BaseCostAccumulator`; entries outside ``period_start`` are
            ignored.
        state: Credit balances carried in from earlier periods.

    Returns:
        The period's records in a deterministic order (charge period, category,
        name, account, product code), and the outgoing state.
    """
    if adjustments.is_empty:
        return [], state

    period = _utc(period_start)
    period_finish = _utc(period_end)
    run_lo = _utc(run_start)
    run_hi = _utc(run_end)
    buckets = {
        key: _bucket_cost(value) for key, value in costs.items() if _utc(key.period_start) == period
    }
    balances = list(state.balances)
    if not balances:
        balances = [credit.amount for credit in adjustments.credits]

    # -- credits, chronologically by day -------------------------------------
    credit_totals: dict[tuple[int, str, str], Decimal] = {}
    if adjustments.credits:
        days = sorted({key.usage_date for key in buckets})
        for day in days:
            pools: dict[tuple[str, str], Decimal] = {}
            for key, cost in buckets.items():
                if key.usage_date != day or key.billing_entity != AWS_BILLING_ENTITY:
                    continue
                if cost.eligible <= 0:
                    continue
                pool_key = (key.account_id, key.product_code)
                pools[pool_key] = pools.get(pool_key, Decimal(0)) + cost.eligible
            if not pools:
                continue
            for credit in sorted(adjustments.credits, key=lambda c: c.sort_key):
                if balances[credit.index] <= 0 or not credit.applies_on(day):
                    continue
                for pool_key in sorted(pools):
                    available = pools[pool_key]
                    if available <= 0:
                        continue
                    if not credit.matches(*pool_key):
                        continue
                    take = min(balances[credit.index], available)
                    if take <= 0:
                        continue
                    record_key = (credit.index, pool_key[0], pool_key[1])
                    credit_totals[record_key] = credit_totals.get(record_key, Decimal(0)) + take
                    pools[pool_key] = available - take
                    balances[credit.index] -= take
                    if balances[credit.index] <= 0:
                        break

    # -- refunds dated in this period ----------------------------------------
    refund_records: list[AdjustmentRecord] = []
    refund_totals: dict[tuple[str, str], Decimal] = {}
    for refund in adjustments.refunds:
        if not period <= refund.at < period_finish:
            continue
        refund_totals[(refund.account_id, refund.product_code)] = (
            refund_totals.get((refund.account_id, refund.product_code), Decimal(0)) + refund.amount
        )
        refund_records.append(
            AdjustmentRecord(
                category=AdjustmentCategory.REFUND,
                name=refund.name,
                period_start=period,
                period_end=period_finish,
                usage_start=refund.at,
                usage_end=refund.usage_end,
                account_id=refund.account_id,
                product_code=refund.product_code,
                billing_entity=AWS_BILLING_ENTITY,
                amount=-_round(refund.amount),
                resource_id=refund.resource_id,
            )
        )

    # -- tax on the net base, per entry --------------------------------------
    credit_offsets: dict[tuple[str, str], Decimal] = {}
    for (_index, account_id, product_code), total in credit_totals.items():
        credit_offsets[(account_id, product_code)] = (
            credit_offsets.get((account_id, product_code), Decimal(0)) + total
        )
    tax_records: list[AdjustmentRecord] = []
    for tax in adjustments.taxes:
        bases: dict[tuple[str, str], Decimal] = {}
        for key, cost in buckets.items():
            if key.billing_entity != tax.billing_entity or not tax.matches(key.account_id):
                continue
            group = (key.account_id, key.product_code)
            bases[group] = bases.get(group, Decimal(0)) + cost.charge
        for group in sorted(bases):
            base = bases[group]
            if tax.billing_entity == AWS_BILLING_ENTITY:
                base -= credit_offsets.get(group, Decimal(0))
                base -= refund_totals.get(group, Decimal(0))
            base = _round(base)
            if base <= 0:
                continue
            tax_records.append(
                AdjustmentRecord(
                    category=AdjustmentCategory.TAX,
                    name=tax.tax_type,
                    period_start=period,
                    period_end=period_finish,
                    usage_start=max(period, run_lo),
                    usage_end=min(period_finish, run_hi),
                    account_id=group[0],
                    product_code=group[1],
                    billing_entity=tax.billing_entity,
                    amount=_round(base * tax.rate),
                    tax_type=tax.tax_type,
                )
            )

    # -- credit records, one per (credit, account, product code) -------------
    credit_records: list[AdjustmentRecord] = []
    for credit in adjustments.credits:
        keys = sorted(
            (account_id, product_code)
            for (index, account_id, product_code) in credit_totals
            if index == credit.index
        )
        for account_id, product_code in keys:
            total = _round(credit_totals[(credit.index, account_id, product_code)])
            if total <= 0:
                continue
            credit_records.append(
                AdjustmentRecord(
                    category=AdjustmentCategory.CREDIT,
                    name=credit.name,
                    period_start=period,
                    period_end=period_finish,
                    usage_start=max(period, run_lo),
                    usage_end=min(period_finish, run_hi),
                    account_id=account_id,
                    product_code=product_code,
                    billing_entity=AWS_BILLING_ENTITY,
                    amount=-total,
                )
            )

    records = [*credit_records, *refund_records, *tax_records]
    records.sort(
        key=lambda record: (
            record.usage_start,
            record.category.value,
            record.name,
            record.account_id,
            record.product_code,
        )
    )
    return records, AdjustmentState(tuple(balances))


def _bucket_cost(value: BaseCost | Iterable[Decimal]) -> BaseCost:
    """Read a bucket as :class:`BaseCost`, accepting the accumulator's list form."""
    if isinstance(value, BaseCost):
        return BaseCost(_round(value.charge), _round(value.eligible))
    charge, eligible = value
    return BaseCost(_round(charge), _round(eligible))
