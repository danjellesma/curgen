"""Unified hourly commitment allocation engine for CURGen.

This module composes the two pure allocators into the single pipeline a CUR 2.0
renderer or Ground Truth observer drives hour by hour:

Reserved Instances first, then Savings Plans, then public On-Demand for whatever
survives. The composition is what makes AWS's precedence observable in one
place: a ``DiscountedUsage`` hour can never be covered by a plan, and a plan can
never spend its commitment on usage an RI already paid for.

For each hour the engine also reports a :class:`HourCommitmentSummary` -- the
on-demand, amortized and billed totals, the savings, and the utilization and
coverage percentages FinOps dashboards read. The summary is accounting, not
billing: ``total_amortized_cost`` spreads every commitment fee across the hours
that consumed it (plus the unused remainder), while ``total_billed_cost`` is the
cash CUR reports. Their difference from ``total_on_demand_cost`` is the saving
the commitments actually delivered.

Both the per-hour and the window-level entry points are pure and deterministic:
they never read a clock, never mutate their inputs and never touch the pricing
artifact in the zero-commitment fast path. Money is accumulated in a 60-digit
:class:`decimal.Context`, so the summary identities hold exactly rather than
merely approximately.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Context, Decimal

from curgen.commitments.models import (
    CommitmentLedger,
    ReservedInstanceCommitment,
    SavingsPlanCommitment,
)
from curgen.commitments.pricing import CommitmentPricingProvider
from curgen.commitments.records import (
    AllocatedUsageRow,
    CommitmentFeeRow,
    HourlyUsageRow,
    RIHourTally,
    uncovered_to_allocated,
)
from curgen.commitments.ri_allocator import PeriodRIAccumulator, allocate_ris_for_hour
from curgen.commitments.sp_allocator import allocate_sps_for_hour

__all__ = [
    "HourAllocationResult",
    "HourCommitmentSummary",
    "WindowAllocationResult",
    "allocate_hour",
    "allocate_window",
]

_ZERO = Decimal("0")
_HUNDRED = Decimal("100")
_HOUR = timedelta(hours=1)

#: Wide context for money accumulators: summing per-row amounts never rounds.
_ACCUMULATOR = Context(prec=60)


@dataclass(frozen=True)
class HourCommitmentSummary:
    """Accounting summary for one UTC hour of commitment allocation.

    Attributes:
        usage_start: Start of the summarized hour (UTC).
        usage_end: End of the summarized hour (UTC), normally ``usage_start + 1h``.
        total_on_demand_cost: Public on-demand cost of the hour's input rows.
        total_amortized_cost: Effective cost of the hour: used usage plus every
            unused commitment slice, so commitments always reconcile.
        total_billed_cost: Cash CUR reports for the hour, including fee rows.
        commitment_savings: ``total_on_demand_cost - total_amortized_cost``.
        ri_covered_od_cost: On-demand cost the RIs covered.
        sp_covered_od_cost: On-demand cost the Savings Plans covered.
        uncovered_od_cost: On-demand cost billed at the public rate.
        ri_utilization_pct: Used normalized units as a percentage of reserved
            normalized units, or None when no instance reservation was active.
            DynamoDB reserved capacity has no normalized units and is left out.
        sp_utilization_pct: Commitment spent as a percentage of the hourly
            commitment, or None when no Savings Plan was active.
        ri_coverage_pct: Share of on-demand cost the RIs covered, or None when
            the hour had no on-demand cost.
        sp_coverage_pct: Share of on-demand cost the Savings Plans covered, or
            None when the hour had no on-demand cost.
    """

    usage_start: datetime
    usage_end: datetime
    total_on_demand_cost: Decimal
    total_amortized_cost: Decimal
    total_billed_cost: Decimal
    commitment_savings: Decimal
    ri_covered_od_cost: Decimal
    sp_covered_od_cost: Decimal
    uncovered_od_cost: Decimal
    ri_utilization_pct: Decimal | None
    sp_utilization_pct: Decimal | None
    ri_coverage_pct: Decimal | None
    sp_coverage_pct: Decimal | None


@dataclass(frozen=True)
class HourAllocationResult:
    """Everything one UTC hour of unified allocation produced.

    Attributes:
        allocated_rows: RI ``DiscountedUsage`` rows, Savings Plan covered and
            negation rows, and the On-Demand ``Usage`` remainder.
        sp_recurring_fee_rows: One ``SavingsPlanRecurringFee`` row per active
            plan, in plan precedence order.
        upfront_fee_rows: RI ``Fee`` and Savings Plan ``SavingsPlanUpfrontFee``
            rows for commitments purchased during the hour.
        ri_tallies: One utilization tally per active RI, in
            ``(start_time, commitment_id)`` order.
        summary: The hour's accounting summary.
    """

    allocated_rows: list[AllocatedUsageRow]
    sp_recurring_fee_rows: list[CommitmentFeeRow]
    upfront_fee_rows: list[CommitmentFeeRow]
    ri_tallies: list[RIHourTally]
    summary: HourCommitmentSummary


@dataclass(frozen=True)
class WindowAllocationResult:
    """Everything a multi-hour window of unified allocation produced.

    Attributes:
        allocated_rows: Every hour's allocated rows, in chronological order and
            in each hour's allocation order.
        sp_recurring_fee_rows: Every hour's ``SavingsPlanRecurringFee`` rows.
        upfront_fee_rows: Every hour's purchase fee rows.
        ri_tallies: Every hour's RI utilization tallies.
        hour_summaries: One summary per allocated hour, in chronological order.
            Hours with neither usage nor active commitments are omitted; an
            empty ledger produces no summaries at all.
    """

    allocated_rows: list[AllocatedUsageRow]
    sp_recurring_fee_rows: list[CommitmentFeeRow]
    upfront_fee_rows: list[CommitmentFeeRow]
    ri_tallies: list[RIHourTally]
    hour_summaries: list[HourCommitmentSummary]


def _add(values: Iterable[Decimal]) -> Decimal:
    """Sum Decimals in the wide accumulator so no addition rounds.

    Args:
        values: The amounts to sum.

    Returns:
        The exact sum, with ``Decimal("0")`` for an empty input.
    """
    total = _ZERO
    for value in values:
        total = _ACCUMULATOR.add(total, value)
    return total


def _percentage(numerator: Decimal, denominator: Decimal) -> Decimal:
    """Return ``numerator / denominator * 100`` in the wide context.

    Args:
        numerator: The measured amount.
        denominator: The reference amount.

    Returns:
        The percentage, exact to the accumulator's precision.

    Raises:
        ZeroDivisionError: If ``denominator`` is zero. Callers check first.
    """
    return _ACCUMULATOR.multiply(_ACCUMULATOR.divide(numerator, denominator), _HUNDRED)


def _to_utc(value: datetime) -> datetime:
    """Return ``value`` as an aware UTC datetime.

    Mirrors :func:`curgen.commitments.models._to_utc`: naive timestamps are
    treated as UTC and aware timestamps are converted.

    Args:
        value: The timestamp to normalize.

    Returns:
        The equivalent aware UTC datetime.
    """
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _build_summary(
    *,
    hour_start: datetime,
    hour_end: datetime,
    rows: Sequence[HourlyUsageRow],
    allocated_rows: Sequence[AllocatedUsageRow],
    sp_recurring_fee_rows: Sequence[CommitmentFeeRow],
    upfront_fee_rows: Sequence[CommitmentFeeRow],
    ri_tallies: Sequence[RIHourTally],
    sp_total_commitment: Decimal,
    sp_total_used_commitment: Decimal,
    sp_total_unused_commitment: Decimal,
    has_active_sps: bool,
) -> HourCommitmentSummary:
    """Build the accounting summary for one allocated hour.

    The same function serves the zero-commitment fast path: passing the
    On-Demand ``Usage`` rows as ``allocated_rows`` with empty fee and tally
    lists makes every commitment term collapse to zero.

    Args:
        hour_start: Start of the summarized hour (UTC).
        hour_end: End of the summarized hour (UTC).
        rows: The hour's input usage rows, before allocation.
        allocated_rows: The hour's post-allocation rows.
        sp_recurring_fee_rows: The hour's ``SavingsPlanRecurringFee`` rows.
        upfront_fee_rows: The hour's one-time purchase fee rows.
        ri_tallies: The hour's per-RI utilization tallies.
        sp_total_commitment: Sum of the active plans' hourly commitments.
        sp_total_used_commitment: Commitment the plans actually spent.
        sp_total_unused_commitment: ``sp_total_commitment -
            sp_total_used_commitment``.
        has_active_sps: Whether any Savings Plan was active in the hour.

    Returns:
        The frozen hour summary.
    """
    total_on_demand = _add(row.od_cost for row in rows)
    ri_covered = _add(
        row.public_on_demand_cost
        for row in allocated_rows
        if row.line_item_type == "DiscountedUsage"
    )
    sp_covered = _add(
        row.public_on_demand_cost
        for row in allocated_rows
        if row.line_item_type == "SavingsPlanCoveredUsage"
    )
    uncovered = _add(
        row.unblended_cost if row.is_spot else row.public_on_demand_cost
        for row in allocated_rows
        if row.line_item_type == "Usage"
    )

    unused_ri_fees = _add(
        _ACCUMULATOR.add(tally.unused_recurring_fee, tally.unused_amortized_upfront_fee)
        for tally in ri_tallies
    )
    total_amortized = _ACCUMULATOR.add(
        _add(row.effective_cost for row in allocated_rows),
        _ACCUMULATOR.add(unused_ri_fees, sp_total_unused_commitment),
    )

    total_billed = _ACCUMULATOR.add(
        _ACCUMULATOR.add(
            _add(row.unblended_cost for row in allocated_rows),
            _add(fee.unblended_cost for fee in sp_recurring_fee_rows),
        ),
        _ACCUMULATOR.add(
            _add(fee.unblended_cost for fee in upfront_fee_rows),
            _add(tally.total_recurring_fee for tally in ri_tallies),
        ),
    )

    ri_utilization: Decimal | None = None
    instance_tallies = [tally for tally in ri_tallies if not tally.capacity_units]
    if instance_tallies:
        reserved = _add(tally.reserved_normalized_units for tally in instance_tallies)
        if reserved != _ZERO:
            ri_utilization = _percentage(
                _add(tally.used_normalized_units for tally in instance_tallies), reserved
            )

    sp_utilization: Decimal | None = None
    if has_active_sps and sp_total_commitment != _ZERO:
        sp_utilization = _percentage(sp_total_used_commitment, sp_total_commitment)

    ri_coverage: Decimal | None = None
    sp_coverage: Decimal | None = None
    if total_on_demand != _ZERO:
        ri_coverage = _percentage(ri_covered, total_on_demand)
        sp_coverage = _percentage(sp_covered, total_on_demand)

    return HourCommitmentSummary(
        usage_start=hour_start,
        usage_end=hour_end,
        total_on_demand_cost=total_on_demand,
        total_amortized_cost=total_amortized,
        total_billed_cost=total_billed,
        commitment_savings=_ACCUMULATOR.subtract(total_on_demand, total_amortized),
        ri_covered_od_cost=ri_covered,
        sp_covered_od_cost=sp_covered,
        uncovered_od_cost=uncovered,
        ri_utilization_pct=ri_utilization,
        sp_utilization_pct=sp_utilization,
        ri_coverage_pct=ri_coverage,
        sp_coverage_pct=sp_coverage,
    )


def allocate_hour(
    rows: Sequence[HourlyUsageRow],
    ledger: CommitmentLedger,
    *,
    hour_start: datetime,
    hour_end: datetime,
    payer_account_ids: Mapping[str, str],
    pricing_provider: CommitmentPricingProvider,
    ri_od_rates: Mapping[str, Decimal] | None = None,
) -> HourAllocationResult:
    """Allocate one UTC hour through RIs, Savings Plans and On-Demand.

    Reserved Instances consume eligible usage first, the covered remainder flows
    to the Savings Plans in AWS precedence order, and whatever is left becomes
    public On-Demand ``Usage``. An empty ledger takes a fast path that never
    queries the ledger or the pricing provider and leaves the input rows
    economically untouched.

    Args:
        rows: Uncovered usage rows for the hour, in input order.
        ledger: The scenario's commitment ledger.
        hour_start: Start of the hour (UTC).
        hour_end: End of the hour (UTC), normally ``hour_start + 1h``.
        payer_account_ids: Map from account id to payer account id, used for
            cross-account commitment sharing.
        pricing_provider: Source of per-unit commitment rates.
        ri_od_rates: Optional per-RI on-demand rate overrides.

    Returns:
        The hour's allocated rows, fee rows, RI tallies and summary.

    Raises:
        ValueError: If ``hour_end`` is not after ``hour_start``.
    """
    if hour_end <= hour_start:
        raise ValueError("hour_end must be after hour_start")

    active_ris: list[ReservedInstanceCommitment] = []
    active_sps: list[SavingsPlanCommitment] = []
    if not ledger.is_empty:
        active_ris = ledger.active_ris_at(hour_start)
        active_sps = ledger.active_sps_at(hour_start)

    if not active_ris and not active_sps:
        allocated_rows = [uncovered_to_allocated(row) for row in rows]
        summary = _build_summary(
            hour_start=hour_start,
            hour_end=hour_end,
            rows=rows,
            allocated_rows=allocated_rows,
            sp_recurring_fee_rows=[],
            upfront_fee_rows=[],
            ri_tallies=[],
            sp_total_commitment=_ZERO,
            sp_total_used_commitment=_ZERO,
            sp_total_unused_commitment=_ZERO,
            has_active_sps=False,
        )
        return HourAllocationResult(
            allocated_rows=allocated_rows,
            sp_recurring_fee_rows=[],
            upfront_fee_rows=[],
            ri_tallies=[],
            summary=summary,
        )

    ri_result = allocate_ris_for_hour(
        rows,
        active_ris,
        hour_start=hour_start,
        hour_end=hour_end,
        payer_account_ids=payer_account_ids,
        pricing_provider=pricing_provider,
        ri_od_rates=ri_od_rates,
    )
    sp_result = allocate_sps_for_hour(
        ri_result.remaining_uncovered,
        active_sps,
        hour_start=hour_start,
        hour_end=hour_end,
        payer_account_ids=payer_account_ids,
        pricing_provider=pricing_provider,
    )

    uncovered_rows = [uncovered_to_allocated(row) for row in sp_result.remaining_uncovered]
    allocated_rows = [*ri_result.allocated_rows, *sp_result.allocated_rows, *uncovered_rows]
    upfront_fee_rows = [*ri_result.upfront_fee_rows, *sp_result.upfront_fee_rows]

    summary = _build_summary(
        hour_start=hour_start,
        hour_end=hour_end,
        rows=rows,
        allocated_rows=allocated_rows,
        sp_recurring_fee_rows=sp_result.recurring_fee_rows,
        upfront_fee_rows=upfront_fee_rows,
        ri_tallies=ri_result.ri_tallies,
        sp_total_commitment=sp_result.total_commitment,
        sp_total_used_commitment=sp_result.total_used_commitment,
        sp_total_unused_commitment=sp_result.total_unused_commitment,
        has_active_sps=bool(active_sps),
    )

    return HourAllocationResult(
        allocated_rows=allocated_rows,
        sp_recurring_fee_rows=sp_result.recurring_fee_rows,
        upfront_fee_rows=upfront_fee_rows,
        ri_tallies=ri_result.ri_tallies,
        summary=summary,
    )


def allocate_window(
    rows: Sequence[HourlyUsageRow],
    ledger: CommitmentLedger,
    *,
    window_start: datetime,
    window_end: datetime,
    payer_account_ids: Mapping[str, str],
    pricing_provider: CommitmentPricingProvider,
    ri_accumulator: PeriodRIAccumulator | None = None,
    ri_od_rates: Mapping[str, Decimal] | None = None,
) -> WindowAllocationResult:
    """Allocate every hour in ``[window_start, window_end)``.

    The window is stepped one hour at a time starting at ``window_start``, so
    both bounds are expected to be hour-aligned. An hour with active commitments
    but no usage is still allocated: its unused RI tallies and Savings Plan fees
    are exactly what the monthly ``RIFee`` and utilization metrics need.
    An hour with neither usage nor active commitments is skipped entirely.

    When ``ri_accumulator`` is supplied, each hour's tallies are recorded against
    their RI so a caller can ``finalize()`` one monthly ``RIFee`` per reservation
    after streaming a whole billing period.

    Args:
        rows: Usage rows anywhere in the window. Rows outside the half-open
            window raise before any allocation happens.
        ledger: The scenario's commitment ledger.
        window_start: First instant of the window, inclusive (UTC).
        window_end: End of the window, exclusive (UTC).
        payer_account_ids: Map from account id to payer account id.
        pricing_provider: Source of per-unit commitment rates.
        ri_accumulator: Optional billing-period accumulator for RI tallies.
        ri_od_rates: Optional per-RI on-demand rate overrides.

    Returns:
        Every allocated hour's rows, fee rows, tallies and summaries in
        chronological order. An empty ledger leaves the input rows as On-Demand
        ``Usage`` rows and produces no hour summaries.

    Raises:
        ValueError: If ``window_end`` is before ``window_start``, or if any row's
            start falls outside ``[window_start, window_end)``.
    """
    start = _to_utc(window_start)
    end = _to_utc(window_end)
    if end < start:
        raise ValueError("window_end must not be before window_start")

    rows_by_hour: dict[datetime, list[HourlyUsageRow]] = {}
    for row in rows:
        row_start = _to_utc(row.usage_start)
        if not start <= row_start < end:
            raise ValueError(
                f"row {row.resource_id!r} at {row.usage_start.isoformat()} "
                f"falls outside the window [{window_start.isoformat()}, {window_end.isoformat()})"
            )
        rows_by_hour.setdefault(row_start, []).append(row)

    if ledger.is_empty:
        return WindowAllocationResult(
            allocated_rows=[uncovered_to_allocated(row) for row in rows],
            sp_recurring_fee_rows=[],
            upfront_fee_rows=[],
            ri_tallies=[],
            hour_summaries=[],
        )

    allocated_rows: list[AllocatedUsageRow] = []
    sp_recurring_fee_rows: list[CommitmentFeeRow] = []
    upfront_fee_rows: list[CommitmentFeeRow] = []
    ri_tallies: list[RIHourTally] = []
    hour_summaries: list[HourCommitmentSummary] = []

    hour = start
    while hour < end:
        next_hour = hour + _HOUR
        hour_rows = rows_by_hour.get(hour, [])
        active_ris = ledger.active_ris_at(hour)
        active_sps = ledger.active_sps_at(hour)
        if not hour_rows and not active_ris and not active_sps:
            hour = next_hour
            continue

        hour_result = allocate_hour(
            hour_rows,
            ledger,
            hour_start=hour,
            hour_end=next_hour,
            payer_account_ids=payer_account_ids,
            pricing_provider=pricing_provider,
            ri_od_rates=ri_od_rates,
        )
        allocated_rows.extend(hour_result.allocated_rows)
        sp_recurring_fee_rows.extend(hour_result.sp_recurring_fee_rows)
        upfront_fee_rows.extend(hour_result.upfront_fee_rows)
        ri_tallies.extend(hour_result.ri_tallies)
        hour_summaries.append(hour_result.summary)

        if ri_accumulator is not None and hour_result.ri_tallies:
            by_id = {ri.commitment_id: ri for ri in active_ris}
            for tally in hour_result.ri_tallies:
                ri_accumulator.record(
                    by_id[tally.commitment_id],
                    tally,
                    total_upfront_per_unit=tally.total_upfront_per_unit,
                )

        hour = next_hour

    return WindowAllocationResult(
        allocated_rows=allocated_rows,
        sp_recurring_fee_rows=sp_recurring_fee_rows,
        upfront_fee_rows=upfront_fee_rows,
        ri_tallies=ri_tallies,
        hour_summaries=hour_summaries,
    )
