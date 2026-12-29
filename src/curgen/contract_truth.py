"""Contract-level ground truth: ``ground_truth/contract_truth.json``.

The hourly checkpoints in ``ground_truth_*.jsonl`` record each hour's cost,
utilization and coverage. A consumer reconciling a bill to them still has to
know the scenario's contract facts (discounts, commitments, credits, refunds,
tax, support and Marketplace subscriptions) and has to choose a period
aggregation. This module publishes both in one deterministic JSON document,
written at finalize only when ground truth is enabled and the run declares at
least one contract feature.

Commitment utilization and coverage are accumulated hour by hour from the
allocations the observer already computes, so the allocation engine is never
run a second time. Percentages in the document are ratios of period sums, never
means of hourly percentages, and are ``null`` when their denominator is zero.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Context, Decimal
from pathlib import Path
from typing import TYPE_CHECKING

import pyarrow.parquet as pq

from curgen.adjustments import ResolvedAdjustments
from curgen.billing_periods import calendar_billing_periods
from curgen.commitments.models import (
    Commitment,
    ReservedInstanceCommitment,
    SavingsPlanCommitment,
)
from curgen.commitments.pricing import CommitmentPricingProvider, get_sp_commitment_split
from curgen.cur2_files import cur2_parquet_files
from curgen.discounts import DISCOUNT_EXEMPT_LINE_ITEM_TYPES, DiscountPolicy
from curgen.marketplace import MarketplaceSubscription
from curgen.support import SupportPlanSchedule, SupportPolicy

if TYPE_CHECKING:
    from curgen.commitments.engine import HourAllocationResult

_ZERO = Decimal("0")
_HUNDRED = Decimal("100")
_WIDE = Context(prec=60)
#: Sums read from Parquet are rounded here so hourly and daily CUR layouts
#: (whose float row values differ in the last bits) produce the same document.
_CUR_SUM_QUANTUM = Decimal("0.0000001")


def _rounded_cur_sum(value: float) -> float:
    """Round a float CUR sum to seven decimal places."""
    return float(Decimal(str(value)).quantize(_CUR_SUM_QUANTUM, rounding=ROUND_HALF_UP))


def _as_utc(value: datetime) -> datetime:
    """Return ``value`` as an aware UTC datetime, naive values read as UTC."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _format_ts(value: datetime) -> str:
    """Format an instant as UTC ISO 8601 with a trailing ``Z``."""
    return _as_utc(value).strftime("%Y-%m-%dT%H:%M:%SZ")


def _percentage(numerator: Decimal, denominator: Decimal) -> float | None:
    """Return ``numerator / denominator * 100``, or ``None`` when denominator is zero."""
    if denominator == _ZERO:
        return None
    return float(_WIDE.multiply(_WIDE.divide(numerator, denominator), _HUNDRED))


@dataclass
class PeriodMetrics:
    """One billing period's running commitment metrics."""

    eligible_on_demand_cost: Decimal = _ZERO
    savings_plan_commitment: Decimal = _ZERO
    savings_plan_used: Decimal = _ZERO
    savings_plan_covered_on_demand_cost: Decimal = _ZERO
    ri_reserved_normalized_unit_hours: Decimal = _ZERO
    ri_used_normalized_unit_hours: Decimal = _ZERO
    dynamodb_reserved_capacity_unit_hours: Decimal = _ZERO
    dynamodb_used_capacity_unit_hours: Decimal = _ZERO
    ri_covered_on_demand_cost: Decimal = _ZERO


class ContractTruthTracker:
    """Accumulates per-billing-period commitment metrics hour by hour."""

    def __init__(self) -> None:
        """Start with no periods or observed hours."""
        self._periods: dict[datetime, PeriodMetrics] = {}
        self._observed_start: datetime | None = None
        self._observed_end: datetime | None = None

    @staticmethod
    def _period_start(hour_start: datetime) -> datetime:
        """Calendar-month start of the month ``hour_start`` falls in."""
        moment = _as_utc(hour_start)
        return moment.replace(day=1, hour=0, minute=0, second=0, microsecond=0)

    def _metrics_for(self, hour_start: datetime) -> PeriodMetrics:
        """Return the metrics bucket for the month ``hour_start`` starts in."""
        key = self._period_start(hour_start)
        metrics = self._periods.get(key)
        if metrics is None:
            metrics = PeriodMetrics()
            self._periods[key] = metrics
        return metrics

    def _observe(self, hour_start: datetime, hour_end: datetime) -> None:
        """Record the run's observed hour bounds."""
        start = _as_utc(hour_start)
        end = _as_utc(hour_end)
        if self._observed_start is None or start < self._observed_start:
            self._observed_start = start
        if self._observed_end is None or end > self._observed_end:
            self._observed_end = end

    def record_plain_hour(
        self, hour_start: datetime, hour_end: datetime, on_demand_cost: float
    ) -> None:
        """Record one hour of a run with an empty commitment ledger.

        Args:
            hour_start: Start of the hour (UTC).
            hour_end: End of the hour (UTC).
            on_demand_cost: The hour's public on-demand cost, excluding Marketplace.
        """
        metrics = self._metrics_for(hour_start)
        metrics.eligible_on_demand_cost += Decimal(str(on_demand_cost))
        self._observe(hour_start, hour_end)

    def record_allocation(self, allocation: HourAllocationResult) -> None:
        """Record one hour from the allocation the observer already computed.

        Args:
            allocation: The hour's unified commitment allocation result.
        """
        summary = allocation.summary
        hour_start = summary.usage_start
        metrics = self._metrics_for(hour_start)
        metrics.eligible_on_demand_cost += summary.total_on_demand_cost
        for fee in allocation.sp_recurring_fee_rows:
            commitment = fee.sp_total_commitment_to_date
            if commitment is not None:
                metrics.savings_plan_commitment += commitment
            used = fee.sp_used_commitment
            if used is not None:
                metrics.savings_plan_used += used
        metrics.savings_plan_covered_on_demand_cost += summary.sp_covered_od_cost
        for tally in allocation.ri_tallies:
            if tally.capacity_units:
                metrics.dynamodb_reserved_capacity_unit_hours += tally.reserved_units
                metrics.dynamodb_used_capacity_unit_hours += (
                    tally.reserved_units - tally.unused_units
                )
                continue
            metrics.ri_reserved_normalized_unit_hours += tally.reserved_normalized_units
            metrics.ri_used_normalized_unit_hours += tally.used_normalized_units
        metrics.ri_covered_on_demand_cost += summary.ri_covered_od_cost
        self._observe(hour_start, summary.usage_end)

    @property
    def observed_start(self) -> datetime | None:
        """Earliest observed hour start, or ``None`` when no hour was recorded."""
        return self._observed_start

    @property
    def observed_end(self) -> datetime | None:
        """Latest observed hour end, or ``None`` when no hour was recorded."""
        return self._observed_end

    def metrics_for(self, period_start: datetime) -> PeriodMetrics:
        """Return the accumulated metrics for a billing period (zeros when none)."""
        return self._periods.get(self._period_start(period_start), PeriodMetrics())

    def periods(self) -> list[tuple[datetime, datetime]]:
        """Calendar billing periods covered by the observed hours."""
        if self._observed_start is None or self._observed_end is None:
            return []
        return calendar_billing_periods(self._observed_start, self._observed_end)


def has_contract_feature(
    *,
    discount: DiscountPolicy | None,
    adjustments: ResolvedAdjustments,
    support: SupportPolicy | None,
    marketplace: Sequence[MarketplaceSubscription],
    commitments: Sequence[Commitment],
) -> bool:
    """Whether a run has any contract fact worth publishing.

    Args:
        discount: The resolved discount, or ``None``.
        adjustments: The resolved credits, refunds and tax entries.
        support: The resolved support policy, or ``None``.
        marketplace: The resolved Marketplace subscriptions.
        commitments: The commitments in the ledger at finalize.

    Returns:
        True when at least one contract feature is present.
    """
    return (
        discount is not None
        or not adjustments.is_empty
        or support is not None
        or bool(marketplace)
        or bool(commitments)
    )


def _serialize_discount(discount: DiscountPolicy) -> dict[str, object]:
    """Serialize the resolved discount policy."""
    return {
        "kind": discount.kind,
        "line_item_type": discount.line_item_type,
        "description": discount.description,
        "default_rate": float(discount.default_rate),
        "service_rates": {
            service: float(discount.service_rates[service])
            for service in sorted(discount.service_rates)
        },
        "include_marketplace": discount.include_marketplace,
        "exempt_line_item_types": list(DISCOUNT_EXEMPT_LINE_ITEM_TYPES),
    }


def _optional_sorted(values: frozenset[str] | None) -> list[str] | None:
    """Return a sorted list for an optional frozenset filter."""
    return None if values is None else sorted(values)


def _serialize_credits(adjustments: ResolvedAdjustments) -> list[dict[str, object]]:
    """Serialize the resolved credits in declaration order."""
    return [
        {
            "index": credit.index,
            "name": credit.name,
            "amount": float(credit.amount),
            "start": credit.start.isoformat(),
            "expires": None if credit.expires is None else credit.expires.isoformat(),
            "account_ids": _optional_sorted(credit.account_ids),
            "product_codes": _optional_sorted(credit.product_codes),
        }
        for credit in adjustments.credits
    ]


def _serialize_refunds(adjustments: ResolvedAdjustments) -> list[dict[str, object]]:
    """Serialize the resolved refunds in declaration order."""
    return [
        {
            "index": refund.index,
            "name": refund.name,
            "amount": float(refund.amount),
            "at": _format_ts(refund.at),
            "account_id": refund.account_id,
            "product_code": refund.product_code,
            "resource_id": refund.resource_id,
        }
        for refund in adjustments.refunds
    ]


def _serialize_taxes(adjustments: ResolvedAdjustments) -> list[dict[str, object]]:
    """Serialize the resolved tax entries in declaration order."""
    return [
        {
            "index": tax.index,
            "tax_type": tax.tax_type,
            "rate": float(tax.rate),
            "billing_entity": tax.billing_entity,
            "account_ids": _optional_sorted(tax.account_ids),
        }
        for tax in adjustments.taxes
    ]


def _serialize_support_schedule(schedule: SupportPlanSchedule) -> dict[str, object]:
    """Serialize a support plan's price schedule."""
    return {
        "plan": schedule.plan.value,
        "minimum_fee": float(schedule.minimum_fee),
        "tiers": [
            {
                "lower": float(tier.lower),
                "upper": None if tier.upper is None else float(tier.upper),
                "rate": float(tier.rate),
            }
            for tier in schedule.tiers
        ],
        "aggregated": schedule.aggregated,
        "product_code": schedule.product_code,
        "product_name": schedule.product_name,
    }


def _serialize_support(support: SupportPolicy) -> dict[str, object]:
    """Serialize the resolved support policy."""
    return {
        "plan": support.plan.value,
        "schedule": _serialize_support_schedule(support.schedule),
        "billing_account": support.billing_account,
        "include_marketplace": support.include_marketplace,
        "include_credits": support.include_credits,
        "scope_accounts": sorted(support.scope_accounts),
    }


def _serialize_marketplace(
    subscriptions: Sequence[MarketplaceSubscription],
) -> list[dict[str, object]]:
    """Serialize the resolved Marketplace subscriptions in declaration order."""
    return [
        {
            "agreement_id": subscription.agreement_id,
            "name": subscription.name,
            "product_name": subscription.product_name,
            "seller": subscription.seller,
            "product_code": subscription.product_code,
            "account_id": subscription.account_id,
            "region": subscription.region,
            "pricing": subscription.pricing.value,
            "fee": float(subscription.fee),
            "usage_type": subscription.usage_type,
            "start_time": _format_ts(subscription.start_time),
            "end_time": _format_ts(subscription.end_time),
            "tags": dict(sorted(subscription.tags)),
        }
        for subscription in subscriptions
    ]


def _serialize_commitment(
    commitment: Commitment,
    pricing_provider: CommitmentPricingProvider,
    ri_od_rates: Mapping[str, Decimal],
) -> dict[str, object]:
    """Serialize one commitment with its provider-priced fee components."""
    if isinstance(commitment, ReservedInstanceCommitment):
        rates = pricing_provider.get_ri_rates(
            commitment, od_rate=ri_od_rates.get(commitment.commitment_id, _ZERO)
        )
        upfront_amount = rates.total_upfront * Decimal(commitment.count)
        recurring_hourly_amount = rates.hourly_recurring_fee * Decimal(commitment.count)
        kind = "reserved_instance"
        service: str | None = commitment.service
        offering_type: str | None = None
        offering_class: str | None = commitment.offering_class.value
        availability_zone: str | None = commitment.availability_zone
        instance_type: str | None = commitment.instance_type
        instance_type_family: str | None = commitment.instance_family
        operating_system: str | None = commitment.operating_system
        tenancy: str | None = commitment.tenancy
        engine: str | None = commitment.engine
        deployment_option: str | None = commitment.deployment_option
        scope: str | None = commitment.scope.value
        count: int | None = commitment.count
        hourly_commitment: float | None = None
        exchanged_from = (
            None if commitment.exchange is None else list(commitment.exchange.source_commitment_ids)
        )
        exchanged_for = commitment.exchanged_for
        true_up = None if commitment.exchange is None else float(commitment.exchange.true_up)
    elif isinstance(commitment, SavingsPlanCommitment):
        split = get_sp_commitment_split(commitment)
        upfront_amount = split.total_upfront
        recurring_hourly_amount = split.hourly_recurring_fee
        kind = "savings_plan"
        service = None
        offering_type = commitment.offering_type.value
        offering_class = None
        availability_zone = None
        instance_type = None
        instance_type_family = commitment.instance_type_family
        operating_system = None
        tenancy = None
        engine = None
        deployment_option = None
        scope = None
        count = None
        hourly_commitment = float(commitment.hourly_commitment)
        exchanged_from = None
        exchanged_for = None
        true_up = None
    else:  # pragma: no cover - the Commitment union has only two members
        raise TypeError(f"Unsupported commitment type: {type(commitment)!r}")

    return {
        "kind": kind,
        "commitment_id": commitment.commitment_id,
        "arn": commitment.arn,
        "name": commitment.name,
        "owner_account_id": commitment.owner_account_id,
        "service": service,
        "offering_type": offering_type,
        "offering_class": offering_class,
        "term": commitment.term.value,
        "payment_option": commitment.payment_option.value,
        "start": _format_ts(commitment.start_time),
        "end": _format_ts(commitment.end_time),
        "sharing_enabled": commitment.sharing_enabled,
        "purchased_during_run": not commitment.is_baseline,
        "region": commitment.region,
        "availability_zone": availability_zone,
        "instance_type": instance_type,
        "instance_type_family": instance_type_family,
        "operating_system": operating_system,
        "tenancy": tenancy,
        "engine": engine,
        "deployment_option": deployment_option,
        "scope": scope,
        "count": count,
        "hourly_commitment": hourly_commitment,
        "upfront_amount": float(upfront_amount),
        "recurring_hourly_amount": float(recurring_hourly_amount),
        "exchanged_from": exchanged_from,
        "exchanged_for": exchanged_for,
        "true_up": true_up,
        "discount_rate": (
            None if commitment.discount_rate is None else float(commitment.discount_rate)
        ),
        "effective_rate": (
            None if commitment.effective_rate is None else float(commitment.effective_rate)
        ),
    }


def _cur_billing_totals(
    output_dir: Path,
) -> tuple[dict[str, dict[str, float]] | None, dict[str, float] | None]:
    """Sum the final CUR 2.0 files by billing period and line-item type.

    Reads only the columns needed, one file at a time, and sums them in Arrow so
    a run with millions of rows never becomes Python objects. The sum is single
    threaded because float addition order must not vary between runs. Returns
    ``(None, None)`` when the run wrote no CUR 2.0 files, so the caller can emit
    ``null`` for both fields.
    """
    files = cur2_parquet_files(output_dir)
    if not files:
        return None, None
    period_column = "bill_billing_period_start_date"
    type_column = "line_item_line_item_type"
    cost_column = "line_item_unblended_cost"
    totals: dict[str, dict[str, float]] = {}
    for path in files:
        table = pq.read_table(
            path, columns=[period_column, type_column, cost_column], partitioning=None
        )
        grouped = table.group_by([period_column, type_column], use_threads=False).aggregate(
            [(cost_column, "sum")]
        )
        for row in grouped.to_pylist():
            by_type = totals.setdefault(_as_utc(row[period_column]).strftime("%Y-%m"), {})
            line_item_type = str(row[type_column] or "")
            by_type[line_item_type] = by_type.get(line_item_type, 0.0) + float(
                row[f"{cost_column}_sum"] or 0.0
            )
    by_period = {
        month: {name: _rounded_cur_sum(cost) for name, cost in sorted(by_type.items())}
        for month, by_type in sorted(totals.items())
    }
    invoices = {
        month: _rounded_cur_sum(math.fsum(by_type.values())) for month, by_type in by_period.items()
    }
    return by_period, invoices


def build_contract_truth_document(
    *,
    output_dir: Path,
    discount: DiscountPolicy | None,
    commitments: Sequence[Commitment],
    commitment_pricing: CommitmentPricingProvider | None,
    ri_od_rates: Mapping[str, Decimal],
    adjustments: ResolvedAdjustments,
    support: SupportPolicy | None,
    marketplace: Sequence[MarketplaceSubscription],
    periods: Sequence[tuple[datetime, datetime]],
    run_start: datetime | None,
    run_end: datetime | None,
    tracker: ContractTruthTracker,
) -> dict[str, object]:
    """Build the complete ``contract_truth.json`` document for a run."""
    ordered_commitments = sorted(
        commitments, key=lambda commitment: (commitment.start_time, commitment.commitment_id)
    )
    if ordered_commitments:
        provider = commitment_pricing or CommitmentPricingProvider()
        commitment_entries = [
            _serialize_commitment(commitment, provider, ri_od_rates)
            for commitment in ordered_commitments
        ]
    else:
        commitment_entries = []

    billed_by_period, invoice_by_period = _cur_billing_totals(output_dir)
    start = _as_utc(run_start) if run_start is not None else None
    end = _as_utc(run_end) if run_end is not None else None

    period_entries: list[dict[str, object]] = []
    for month_start, month_end in periods:
        month_start_utc = _as_utc(month_start)
        month_end_utc = _as_utc(month_end)
        simulated_start = max(month_start_utc, start) if start is not None else month_start_utc
        simulated_end = min(month_end_utc, end) if end is not None else month_end_utc
        month_key = month_start_utc.strftime("%Y-%m")
        if billed_by_period is None or invoice_by_period is None:
            billed_by_type: dict[str, float] | None = None
            billed_invoice: float | None = None
        else:
            billed_by_type = billed_by_period.get(month_key, {})
            billed_invoice = invoice_by_period.get(month_key, 0.0)

        metrics = tracker.metrics_for(month_start_utc)
        eligible = metrics.eligible_on_demand_cost
        period_entries.append(
            {
                "billing_period": month_key,
                "start": _format_ts(simulated_start),
                "end": _format_ts(simulated_end),
                "billed_by_line_item_type": billed_by_type,
                "billed_invoice": billed_invoice,
                "savings_plans": {
                    "commitment_usd": float(metrics.savings_plan_commitment),
                    "used_usd": float(metrics.savings_plan_used),
                    "utilization_pct": _percentage(
                        metrics.savings_plan_used, metrics.savings_plan_commitment
                    ),
                    "covered_on_demand_cost": float(metrics.savings_plan_covered_on_demand_cost),
                    "coverage_pct": _percentage(
                        metrics.savings_plan_covered_on_demand_cost, eligible
                    ),
                },
                "reserved_instances": {
                    "reserved_normalized_unit_hours": float(
                        metrics.ri_reserved_normalized_unit_hours
                    ),
                    "used_normalized_unit_hours": float(metrics.ri_used_normalized_unit_hours),
                    "utilization_pct": _percentage(
                        metrics.ri_used_normalized_unit_hours,
                        metrics.ri_reserved_normalized_unit_hours,
                    ),
                    "covered_on_demand_cost": float(metrics.ri_covered_on_demand_cost),
                    "dynamodb_reserved_capacity_unit_hours": float(
                        metrics.dynamodb_reserved_capacity_unit_hours
                    ),
                    "dynamodb_used_capacity_unit_hours": float(
                        metrics.dynamodb_used_capacity_unit_hours
                    ),
                    "dynamodb_utilization_pct": _percentage(
                        metrics.dynamodb_used_capacity_unit_hours,
                        metrics.dynamodb_reserved_capacity_unit_hours,
                    ),
                    "coverage_pct": _percentage(metrics.ri_covered_on_demand_cost, eligible),
                },
                "eligible_on_demand_cost": float(eligible),
            }
        )

    return {
        "schema_version": 1,
        "currency": "USD",
        "discount": None if discount is None else _serialize_discount(discount),
        "commitments": commitment_entries,
        "credits": _serialize_credits(adjustments),
        "refunds": _serialize_refunds(adjustments),
        "tax": _serialize_taxes(adjustments),
        "marketplace_subscriptions": _serialize_marketplace(marketplace),
        "support": None if support is None else _serialize_support(support),
        "billing_periods": period_entries,
    }


def billing_periods_for_run(
    tracker: ContractTruthTracker,
    periods: Sequence[tuple[datetime, datetime]],
) -> list[tuple[datetime, datetime]]:
    """Use the observer's calendar periods, else those spanned by observed hours."""
    if periods:
        return list(periods)
    return tracker.periods()
