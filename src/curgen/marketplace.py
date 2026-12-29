"""AWS Marketplace subscriptions: the scenario model and the billing schedule.

A Marketplace subscription is third-party software bought through AWS. AWS bills it, but under
a different billing entity (``bill_billing_entity = "AWS Marketplace"``), with the seller as the
seller of record (``line_item_legal_entity``) and the listing's own product code. Its charges are
never eligible for Reserved Instances, Savings Plans or other AWS discounts.

CURGen models a subscription as a flat fee declared in the scenario, either per hour (rendered
as ``Usage`` rows, one per active hour) or per month (rendered as one ``Fee`` row when the
subscription starts and one at the start of every later calendar month it is active). The
subscription is not a world resource: no scripted action targets it and it draws nothing from
the simulation's random generators, so declaring one never changes any other output.

Every renderer resolves the same :class:`MarketplaceSubscription` records through
:func:`resolve_marketplace_subscriptions`, so CUR 2.0, FOCUS and ground truth agree on IDs,
times and amounts.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

if TYPE_CHECKING:
    from curgen.scenario import ScenarioConfig

#: ``bill_billing_entity`` for every Marketplace line item.
MARKETPLACE_BILLING_ENTITY = "AWS Marketplace"

#: Service code carried by Marketplace rows inside CURGen. It is never a commitment-eligible
#: service, and it is how the renderers tell Marketplace rows from AWS usage.
MARKETPLACE_SERVICE = "marketplace"

#: Default ``line_item_usage_type`` per pricing model. CURGen's own spelling: sellers name
#: their dimensions freely, so real usage types vary by listing. Override per subscription
#: with ``usage_type``.
DEFAULT_HOURLY_USAGE_TYPE = "MP:SoftwareUsage-Hrs"
DEFAULT_MONTHLY_USAGE_TYPE = "MP:MonthlySubscription"

_PRODUCT_CODE_LENGTH = 25
_AGREEMENT_ID_LENGTH = 25
_BASE36 = "0123456789abcdefghijklmnopqrstuvwxyz"
_HOUR = timedelta(hours=1)


class MarketplacePricing(StrEnum):
    """How a subscription is charged."""

    HOURLY = "hourly"
    MONTHLY = "monthly"


class MarketplaceSubscriptionConfig(BaseModel):
    """A Marketplace subscription declared under ``marketplace_subscriptions:``.

    Attributes:
        name: Unique name within the scenario; also the source of the agreement ID.
        product_name: The listing's title, e.g. ``"Acme Observability Pro"``.
        seller: The seller of record, rendered as ``line_item_legal_entity``.
        product_code: The listing's product code. Defaults to a stable 25-character code
            derived from ``seller`` and ``product_name``.
        account_id: The subscribing account. Defaults to the first declared account.
        region: Region the charge is attributed to. Defaults to the subscribing account's
            first region.
        hourly_fee: USD charged for every hour the subscription is active.
        monthly_fee: USD charged when the subscription starts and at the start of every
            later calendar month it is active. Exactly one of the two fees is required.
        usage_type: Override for ``line_item_usage_type``.
        start_hour: Simulation hour the subscription starts.
        end_hour: Simulation hour it is cancelled (exclusive). ``None`` keeps it active to
            the end of the run.
        tags: Customer tags on the subscription's line items.
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1)
    product_name: str = Field(..., min_length=1)
    seller: str = Field(..., min_length=1)
    product_code: str | None = Field(default=None, pattern=r"^[A-Za-z0-9-]{1,64}$")
    account_id: str | None = None
    region: str | None = None
    hourly_fee: Decimal | None = Field(default=None, gt=0)
    monthly_fee: Decimal | None = Field(default=None, gt=0)
    usage_type: str | None = Field(default=None, min_length=1)
    start_hour: int = Field(default=0, ge=0)
    end_hour: int | None = Field(default=None, gt=0)
    tags: dict[str, str] = Field(default_factory=dict)

    @field_validator("product_code")
    @classmethod
    def reject_aws_product_code(cls, v: str | None) -> str | None:
        """Reject a product code that would pass for AWS's own service codes."""
        if v is not None and v.startswith(("Amazon", "AWS")):
            raise ValueError(
                f"product_code {v!r} looks like an AWS service code; Marketplace listings "
                "have their own codes"
            )
        return v

    @model_validator(mode="after")
    def validate_fee_and_window(self) -> MarketplaceSubscriptionConfig:
        """Require exactly one fee and an end after the start."""
        if (self.hourly_fee is None) == (self.monthly_fee is None):
            raise ValueError("set exactly one of hourly_fee and monthly_fee")
        if self.end_hour is not None and self.end_hour <= self.start_hour:
            raise ValueError(
                f"end_hour ({self.end_hour}) must be after start_hour ({self.start_hour})"
            )
        return self


@dataclass(frozen=True)
class MarketplaceCharge:
    """One Marketplace line item: an hour of ``Usage`` or a monthly ``Fee``.

    Attributes:
        subscription: The subscription charged.
        start: Charge start (aware UTC, on the hour).
        end: Exclusive charge end: one hour after ``start`` for ``Usage``, the start of
            the next calendar month for a monthly ``Fee``.
        amount: USD charged.
    """

    subscription: MarketplaceSubscription
    start: datetime
    end: datetime
    amount: Decimal


@dataclass(frozen=True)
class MarketplaceSubscription:
    """A resolved subscription: defaults filled, times absolute and clamped to the run.

    Attributes:
        agreement_id: Stable identifier (``agmt-...``), used by ground truth.
        name: The scenario name.
        product_name: The listing's title.
        seller: The seller of record.
        product_code: The listing's product code.
        account_id: The subscribing account.
        region: Region the charge is attributed to.
        pricing: Hourly or monthly.
        fee: USD per hour or per month.
        usage_type: ``line_item_usage_type``.
        start_time: First active hour (aware UTC).
        end_time: Exclusive end (aware UTC), at most the end of the run.
        tags: Sorted customer tags.
    """

    agreement_id: str
    name: str
    product_name: str
    seller: str
    product_code: str
    account_id: str
    region: str
    pricing: MarketplacePricing
    fee: Decimal
    usage_type: str
    start_time: datetime
    end_time: datetime
    tags: tuple[tuple[str, str], ...]

    @property
    def line_item_type(self) -> str:
        """``Usage`` for hourly subscriptions, ``Fee`` for monthly ones."""
        return "Usage" if self.pricing is MarketplacePricing.HOURLY else "Fee"

    @property
    def operation(self) -> str:
        """``line_item_operation``."""
        return "Usage" if self.pricing is MarketplacePricing.HOURLY else "Subscription"

    @property
    def pricing_unit(self) -> str:
        """``pricing_unit``: ``Hrs`` or ``Mo``."""
        return "Hrs" if self.pricing is MarketplacePricing.HOURLY else "Mo"

    def hourly_cost(self, hour_start: datetime) -> Decimal:
        """Run-rate cost of the hour starting at ``hour_start``.

        Monthly fees are one-off charges, not a run rate, so they contribute nothing here;
        see :meth:`charges`.
        """
        if self.pricing is not MarketplacePricing.HOURLY:
            return Decimal(0)
        hour_start = _utc(hour_start)
        return self.fee if self.start_time <= hour_start < self.end_time else Decimal(0)

    def charge_times(self) -> list[datetime]:
        """Start of every charge: each active hour, or each monthly fee."""
        if self.pricing is MarketplacePricing.HOURLY:
            hours = int((self.end_time - self.start_time) / _HOUR)
            return [self.start_time + _HOUR * index for index in range(hours)]
        times = [self.start_time]
        month = _next_month_start(self.start_time)
        while month < self.end_time:
            times.append(month)
            month = _next_month_start(month)
        return times

    def charges(self) -> Iterator[MarketplaceCharge]:
        """Every line item this subscription bills during the run, in time order."""
        for start in self.charge_times():
            end = (
                start + _HOUR
                if self.pricing is MarketplacePricing.HOURLY
                else _next_month_start(start)
            )
            yield MarketplaceCharge(self, start, end, self.fee)


def _utc(value: datetime) -> datetime:
    """Return ``value`` as aware UTC; naive values are read as UTC."""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _next_month_start(value: datetime) -> datetime:
    """Midnight UTC on the first day of the month after ``value``'s month."""
    year, month = (value.year + 1, 1) if value.month == 12 else (value.year, value.month + 1)
    return datetime(year, month, 1, tzinfo=UTC)


def _base36_digest(text: str, length: int) -> str:
    """A stable lowercase alphanumeric digest of ``text``."""
    number = int.from_bytes(hashlib.sha256(text.encode()).digest(), "big")
    chars: list[str] = []
    while len(chars) < length:
        number, remainder = divmod(number, 36)
        chars.append(_BASE36[remainder])
    return "".join(chars)


def default_product_code(seller: str, product_name: str) -> str:
    """The product code CURGen assigns a listing that does not declare one."""
    return _base36_digest(f"product\x00{seller}\x00{product_name}", _PRODUCT_CODE_LENGTH)


def resolve_marketplace_subscriptions(
    scenario: ScenarioConfig,
) -> tuple[MarketplaceSubscription, ...]:
    """Resolve the scenario's subscriptions, in declaration order.

    Subscriptions that would bill nothing inside the run are kept: ground truth and the
    renderers simply find no charges for them.

    Args:
        scenario: The validated scenario.

    Returns:
        One resolved subscription per ``marketplace_subscriptions`` entry.
    """
    accounts = scenario.simulation.accounts
    sim_start = _utc(scenario.simulation.start_date)
    sim_end = sim_start + timedelta(hours=scenario.simulation.duration_hours)
    regions_by_account = {account.id: account.regions for account in accounts}
    resolved: list[MarketplaceSubscription] = []
    for config in scenario.marketplace_subscriptions:
        account_id = config.account_id or accounts[0].id
        region = config.region or regions_by_account[account_id][0]
        pricing = (
            MarketplacePricing.HOURLY
            if config.hourly_fee is not None
            else MarketplacePricing.MONTHLY
        )
        fee = config.hourly_fee if config.hourly_fee is not None else config.monthly_fee
        assert fee is not None  # guaranteed by MarketplaceSubscriptionConfig
        start_time = min(sim_start + _HOUR * config.start_hour, sim_end)
        end_time = (
            sim_end
            if config.end_hour is None
            else min(sim_start + _HOUR * config.end_hour, sim_end)
        )
        resolved.append(
            MarketplaceSubscription(
                agreement_id="agmt-"
                + _base36_digest(
                    f"agreement\x00{account_id}\x00{config.name}", _AGREEMENT_ID_LENGTH
                ),
                name=config.name,
                product_name=config.product_name,
                seller=config.seller,
                product_code=config.product_code
                or default_product_code(config.seller, config.product_name),
                account_id=account_id,
                region=region,
                pricing=pricing,
                fee=fee,
                usage_type=config.usage_type
                or (
                    DEFAULT_HOURLY_USAGE_TYPE
                    if pricing is MarketplacePricing.HOURLY
                    else DEFAULT_MONTHLY_USAGE_TYPE
                ),
                start_time=start_time,
                end_time=end_time,
                tags=tuple(sorted(config.tags.items())),
            )
        )
    return tuple(resolved)


def marketplace_charges(
    subscriptions: tuple[MarketplaceSubscription, ...] | list[MarketplaceSubscription],
    start: datetime,
    end: datetime,
) -> list[MarketplaceCharge]:
    """Every charge starting in ``[start, end)``, ordered by time then subscription order.

    Args:
        subscriptions: Resolved subscriptions.
        start: Window start.
        end: Exclusive window end.

    Returns:
        The charges in the window.
    """
    lo, hi = _utc(start), _utc(end)
    charges = [
        charge
        for subscription in subscriptions
        for charge in subscription.charges()
        if lo <= charge.start < hi
    ]
    order = {subscription.agreement_id: index for index, subscription in enumerate(subscriptions)}
    charges.sort(key=lambda charge: (charge.start, order[charge.subscription.agreement_id]))
    return charges
