"""FOCUS v1.4 renderer observer.

Renders the billing-interval ledger into FOCUS v1.4-shaped Parquet
using the pinned schema built from ``schemas/focus_v1_4_columns.json``. FOCUS (FinOps Open Cost and Usage Specification) is a
vendor-neutral spec, not a reshuffling of CUR: this renderer must never
read ``usage_type`` or ``operation`` — those are AWS/CUR vocabulary. It gets
its per-interval data from :func:`curgen.expansion.get_interval_focus_metadata`,
a vendor-neutral resolver added alongside the existing CUR one, rather than
from :func:`curgen.expansion.get_interval_cur_metadata` (which returns
CUR-shaped fields including ``usage_type``).

FOCUS thinness: this simulator does
not model reservations, savings plans, or negotiated discounts. Every row
therefore has ``EffectiveCost == BilledCost == ContractedCost == ListCost``
and ``ChargeCategory == "Usage"``. This is intentional and conformant, not a
shortcut, but it means a green FOCUS validator does not by itself imply full
commitment-discount coverage. :func:`write_focus_thinness_readme` emits an
explicit caveat file alongside the Parquet output so this isn't left for the
data alone to imply.

Like :class:`~curgen.observers.cur2.CUR2Observer`, this observer is
ledger-driven: no per-event work, all rendering happens in :meth:`finalize`
from the director's closed, billable intervals.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any

import polars as pl
import pyarrow as pa

from curgen.billing_interval import BillingInterval, IntervalLedger
from curgen.expansion import (
    get_interval_focus_metadata,
    get_interval_line_items,
    hourly_expansion_anchor_expr,
)
from curgen.observers.base import Observer
from curgen.observers.cur2 import invoice_id_for
from curgen.parquet_writer import write_batches
from curgen.scenario import resolve_payer_account_ids
from curgen.schemas import focus_v1_4_schema

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from curgen.models import Resource, ResourceState
    from curgen.pricing import PricingLoader
    from curgen.scenario import ScenarioConfig
    from curgen.world import WorldState

_FOCUS_OUTPUT_DIRNAME = "focus"
_FOCUS_FILENAME = "curgen-focus-v1_4.parquet"
_FOCUS_README_FILENAME = "README.md"
_DEFAULT_CURRENCY = "USD"
_DEFAULT_BILLING_ACCOUNT_TYPE = "Standalone"
_DEFAULT_CHARGE_CATEGORY = "Usage"
_DEFAULT_CHARGE_FREQUENCY = "Usage-Based"
_DEFAULT_INVOICE_ISSUER = "Amazon Web Services, Inc."
_DEFAULT_SERVICE_PROVIDER = "AWS"

_FOCUS_THINNESS_README = """\
# FOCUS v1.4 output — thinness caveat

This dataset is a **thin but conformant** FOCUS v1.4 projection. CURGen does
not model reservations, savings plans, negotiated discounts, or amortized
prepaid commitments. As a direct consequence, on every row in this dataset:

- `EffectiveCost == BilledCost == ContractedCost == ListCost`
- `ChargeCategory == "Usage"`

A FOCUS validator passing against this data confirms schema and structural
conformance. It does **not** imply coverage of commitment-discount handling,
credits, refunds, taxes, or any other FOCUS charge category — those are out
of scope for this simulator today. Do not treat a green validator run alone
as evidence of full FOCUS feature coverage.

"""

_INTERVAL_USAGE_DTYPE: dict[str, Any] = {
    "resource_id": pl.String,
    "account_id": pl.String,
    "region": pl.String,
    "start_time": pl.Datetime("us", "UTC"),
    "end_time": pl.Datetime("us", "UTC"),
    "service_name": pl.String,
    "service_category": pl.String,
    "service_subcategory": pl.String,
    "resource_type": pl.String,
    "quantity": pl.Float64,
    "rate": pl.Float64,
    "hourly_cost": pl.Float64,
    "consumed_unit": pl.String,
    "pricing_unit": pl.String,
    "interval_idx": pl.Int64,
}


@dataclass(frozen=True)
class _IntervalUsage:
    """Resolved vendor-neutral FOCUS attributes and hourly cost for one interval.

    Attributes:
        resource_id: Unique identifier of the resource.
        account_id: AWS account ID owning the resource.
        region: AWS region of the resource.
        start_time: Interval start (UTC), equal to the event timestamp.
        end_time: Interval end (UTC), exclusive.
        service_name: FOCUS ``ServiceName`` (vendor-neutral service identity).
        service_category: FOCUS ``ServiceCategory``.
        service_subcategory: FOCUS ``ServiceSubcategory``.
        resource_type: Simulator's internal resource type (e.g. ``ec2``).
        quantity: Real usage quantity for this line item (FOCUS
            ``ConsumedQuantity``/``PricingQuantity`` -- this simulator does
            not distinguish the two).
        rate: Per-unit rate for this line item (FOCUS ``ListUnitPrice``).
            ``hourly_cost == quantity * rate``.
        hourly_cost: Cost for one hour of this line item's usage.
        consumed_unit: FOCUS ``ConsumedUnit``, from the line item's real unit
            (e.g. ``GB-Mo``), not a hardcoded ``"Hours"``.
        pricing_unit: FOCUS ``PricingUnit``, same source as ``consumed_unit``.
        interval_idx: Position of the source interval in the finalize-time
            ``intervals`` list, threaded through the Polars expansion so each
            hourly row can be traced back to the interval's tags (see
            :mod:`curgen.observers.cur2` for why a resource-id lookup is
            wrong: one resource can carry different tags across intervals).
    """

    resource_id: str
    account_id: str
    region: str
    start_time: datetime
    end_time: datetime
    service_name: str
    service_category: str
    service_subcategory: str
    resource_type: str
    quantity: float
    rate: float
    hourly_cost: float
    consumed_unit: str
    pricing_unit: str
    interval_idx: int


def _ensure_utc(timestamp: datetime) -> datetime:
    """Return the timestamp as an aware UTC datetime.

    Naive timestamps (scenario YAMLs without an explicit offset) are
    interpreted as UTC, matching the director's simulation clock.

    Args:
        timestamp: The timestamp to normalize.

    Returns:
        An equivalent timezone-aware UTC datetime.
    """
    if timestamp.tzinfo is None:
        return timestamp.replace(tzinfo=UTC)
    return timestamp.astimezone(UTC)


def _interval_usage_items(
    interval: BillingInterval, pricing_loader: PricingLoader, interval_idx: int
) -> list[_IntervalUsage]:
    """Resolve one FOCUS usage row per decomposed line item for an interval.

    Uses :func:`curgen.expansion.get_interval_focus_metadata` for the
    vendor-neutral descriptive attributes (constant across an interval's line
    items) and :func:`curgen.expansion.get_interval_line_items` for the
    priced side (real quantity/unit/rate per component). By design,
    this only ever reads a :class:`~curgen.pricing.LineItem`'s ``unit``,
    ``quantity`` and ``cost`` -- never its ``usage_type``/``operation``,
    which are AWS/CUR vocabulary that must not leak into FOCUS output.

    Args:
        interval: The closed billing interval to resolve.
        pricing_loader: Loader for AWS pricing data.
        interval_idx: This interval's position in the finalize-time
            ``intervals`` list, threaded through so hourly rows can be traced
            back to the interval's tags after expansion.

    Returns:
        One resolved per-interval usage record per line item, in UTC.
    """
    meta = get_interval_focus_metadata(interval, pricing_loader)
    line_items = get_interval_line_items(interval, pricing_loader)
    start_time = _ensure_utc(interval.start_time)
    end_time = _ensure_utc(interval.end_time)
    return [
        _IntervalUsage(
            resource_id=interval.resource_id,
            account_id=interval.account_id,
            region=interval.region,
            start_time=start_time,
            end_time=end_time,
            service_name=meta.service_name,
            service_category=meta.service_category,
            service_subcategory=meta.service_subcategory,
            resource_type=meta.resource_type,
            quantity=float(item.quantity),
            rate=float(item.rate),
            hourly_cost=float(item.cost),
            consumed_unit=item.unit,
            pricing_unit=item.unit,
            interval_idx=interval_idx,
        )
        for item in line_items
    ]


def _expand_to_hourly(usage: Sequence[_IntervalUsage]) -> pl.DataFrame:
    """Expand resolved intervals into hourly rows via Polars.

    Follows the same expansion as the CUR 2.0 renderer: each interval covers
    ``[start_time, end_time)`` and is split into ``[usage_start, usage_end)``
    hourly rows with ``closed="left"`` ranges anchored at the first hour
    boundary at or after ``start_time``
    (:func:`curgen.expansion.hourly_expansion_anchor_expr`). This used to
    truncate instead, so FOCUS billed the partial hour a resource launched in
    while CUR and ground truth did not: one extra row per launch.

    Args:
        usage: Resolved interval usage records (billable ones only).

    Returns:
        A deterministic-sorted Polars DataFrame with one row per hour.
    """
    billable = [u for u in usage if u.start_time < u.end_time]
    df = pl.DataFrame([asdict(u) for u in billable], schema=_INTERVAL_USAGE_DTYPE)
    expanded = (
        df.with_columns(start_hour=hourly_expansion_anchor_expr())
        .with_columns(
            usage_start=pl.datetime_ranges(
                "start_hour",
                "end_time",
                interval="1h",
                closed="left",
            )
        )
        .explode("usage_start", empty_as_null=False)
        .drop_nulls("usage_start")
        .with_columns(usage_end=pl.col("usage_start") + pl.duration(hours=1))
    )
    return expanded.sort(["usage_start", "resource_id", "service_name"])


def _build_focus_table(
    hourly: pl.DataFrame,
    *,
    tags_by_interval: Mapping[int, tuple[tuple[str, str], ...]],
    payer_account_ids: Mapping[str, str],
    seed: int,
) -> pa.Table:
    """Assemble the hourly rows into a pyarrow table with the pinned FOCUS schema.

    Every row's ``EffectiveCost``/``ContractedCost``/
    ``ListCost`` equal ``BilledCost`` and ``ChargeCategory`` is always
    ``"Usage"``, since no commitments/discounts are modeled.

    Args:
        hourly: Hourly rows produced by :func:`_expand_to_hourly`.
        tags_by_interval: Filtered, sorted customer tags keyed by
            ``interval_idx`` -- the interval each row was expanded from, so a
            resource's ``Tags`` reflect what was in force during that
            specific hour rather than the resource's final tags.
        payer_account_ids: Effective payer account ID keyed by member
            account ID (see :func:`curgen.scenario.resolve_payer_account_ids`).
        seed: The scenario seed, for the per-month ``InvoiceId``.

    Returns:
        A pyarrow table with exactly the pinned FOCUS v1.4 schema; columns
        this renderer does not populate are null.
    """
    n = hourly.height
    hourly_costs = hourly["hourly_cost"].to_list()
    costs = [Decimal(f"{value:.10f}") for value in hourly_costs]
    quantities = [Decimal(f"{value:.10f}") for value in hourly["quantity"].to_list()]
    rates = [Decimal(f"{value:.10f}") for value in hourly["rate"].to_list()]
    starts = hourly["usage_start"].to_list()
    ends = hourly["usage_end"].to_list()
    interval_idxs = hourly["interval_idx"].to_list()
    account_ids = [str(v) for v in hourly["account_id"].to_list()]
    billing_account_ids = [payer_account_ids.get(v, v) for v in account_ids]
    resource_ids = [str(v) for v in hourly["resource_id"].to_list()]
    resource_types = [str(v) for v in hourly["resource_type"].to_list()]
    region_codes = [str(v) for v in hourly["region"].to_list()]
    service_names = [str(v) for v in hourly["service_name"].to_list()]
    service_categories = [str(v) for v in hourly["service_category"].to_list()]
    service_subcategories = [str(v) for v in hourly["service_subcategory"].to_list()]
    consumed_units = [str(v) for v in hourly["consumed_unit"].to_list()]
    pricing_units = [str(v) for v in hourly["pricing_unit"].to_list()]
    # Billing period and invoice are the calendar month the charge starts in,
    # exactly as in CUR 2.0 (``curgen.observers.cur2.calendar_billing_periods``).
    periods = hourly.select(
        start=pl.col("usage_start").dt.truncate("1mo"),
        end=pl.col("usage_start").dt.truncate("1mo").dt.offset_by("1mo"),
    )
    period_starts = periods["start"].to_list()
    period_ends = periods["end"].to_list()
    invoice_by_month = {start: invoice_id_for(seed, start) for start in set(period_starts)}

    data: dict[str, Any] = {
        "BilledCost": costs,
        "BillingAccountId": billing_account_ids,
        "BillingAccountType": [_DEFAULT_BILLING_ACCOUNT_TYPE] * n,
        "BillingCurrency": [_DEFAULT_CURRENCY] * n,
        "BillingPeriodEnd": period_ends,
        "BillingPeriodStart": period_starts,
        "ChargeCategory": [_DEFAULT_CHARGE_CATEGORY] * n,
        "ChargeFrequency": [_DEFAULT_CHARGE_FREQUENCY] * n,
        "ChargePeriodEnd": ends,
        "ChargePeriodStart": starts,
        "ConsumedQuantity": quantities,
        "ConsumedUnit": consumed_units,
        "ContractedCost": costs,
        "EffectiveCost": costs,
        "InvoiceId": [invoice_by_month[start] for start in period_starts],
        "InvoiceIssuerName": [_DEFAULT_INVOICE_ISSUER] * n,
        "ListCost": costs,
        "ListUnitPrice": rates,
        "PricingCurrency": [_DEFAULT_CURRENCY] * n,
        "PricingCurrencyEffectiveCost": costs,
        "PricingQuantity": quantities,
        "PricingUnit": pricing_units,
        "RegionId": region_codes,
        "RegionName": region_codes,
        "ResourceId": resource_ids,
        "ResourceType": resource_types,
        "ServiceCategory": service_categories,
        "ServiceName": service_names,
        "ServiceProviderName": [_DEFAULT_SERVICE_PROVIDER] * n,
        "ServiceSubcategory": service_subcategories,
        "SubAccountId": account_ids,
        "Tags": [
            json.dumps(dict(tags_by_interval[idx]), sort_keys=True)
            if tags_by_interval.get(idx)
            else None
            for idx in interval_idxs
        ],
    }
    schema = focus_v1_4_schema()
    for field in schema:
        if field.name not in data:
            data[field.name] = pa.nulls(n, type=field.type)
    return pa.Table.from_pydict(data, schema=schema)


def write_focus_thinness_readme(output_dir: Path) -> Path:
    """Write the D-E thinness caveat statement alongside the FOCUS output.

    Args:
        output_dir: The FOCUS output directory (``<run>/focus``).

    Returns:
        The path of the written README file.
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    path = output_dir / _FOCUS_README_FILENAME
    path.write_text(_FOCUS_THINNESS_README, encoding="utf-8")
    return path


class FocusObserver(Observer):
    """Observer that renders the billing-interval ledger into FOCUS v1.4 Parquet.

    Ledger-driven like :class:`~curgen.observers.cur2.CUR2Observer`: no
    per-event work, all rendering happens in :meth:`finalize` from the
    director's closed, billable intervals. Must never read ``usage_type`` or
    ``operation`` — see :func:`curgen.expansion.get_interval_focus_metadata`.

    Attributes:
        output_dir: Directory where the FOCUS output will be written.
        world_state: Reference to the shared WorldState container.
        pricing_loader: Loader for AWS pricing data.
        interval_ledger: The interval ledger holding closed billing intervals.
    """

    def __init__(
        self,
        output_dir: Path,
        world_state: WorldState,
        pricing_loader: PricingLoader,
        interval_ledger: IntervalLedger,
        scenario: ScenarioConfig,
    ) -> None:
        """Initialize the FOCUS observer.

        Args:
            output_dir: Directory where FOCUS Parquet will be written.
            world_state: Reference to the shared WorldState container.
            pricing_loader: Loader for AWS pricing data.
            interval_ledger: The director's interval ledger to render from.
            scenario: The scenario being simulated; supplies the seed and the
                account hierarchy. Billing periods are calendar months, taken
                from each row's charge start.
        """
        super().__init__(output_dir, world_state)
        self.pricing_loader = pricing_loader
        self.interval_ledger = interval_ledger
        self._seed = scenario.seed
        self._payer_account_ids: dict[str, str] = resolve_payer_account_ids(
            scenario.simulation.accounts
        )

    def invoice_id(self, period_start: datetime) -> str:
        """Deterministic invoice ID for one billing period, the same one CUR 2.0 uses.

        Args:
            period_start: Start of the billing period (first of the month).

        Returns:
            ``curgen-<seed>-<YYYYMM>``.
        """
        return invoice_id_for(self._seed, period_start)

    def on_state_change(
        self,
        resource: Resource,  # noqa: ARG002 - observer protocol argument
        old_state: ResourceState,  # noqa: ARG002 - observer protocol argument
        new_state: ResourceState,  # noqa: ARG002 - observer protocol argument
        timestamp: datetime,  # noqa: ARG002 - observer protocol argument
    ) -> None:
        """Handle a resource state change event.

        Rendering is ledger-driven and happens at finalize; state changes are
        already reflected in the interval ledger by the director, so this is
        a no-op.
        """

    def on_hour_boundary(
        self,
        hour: int,  # noqa: ARG002 - observer protocol argument
        timestamp: datetime,  # noqa: ARG002 - observer protocol argument
    ) -> None:
        """Handle an hour boundary event.

        No per-hour work is needed: intervals are expanded to hourly rows at
        finalize time from the ledger.
        """

    def on_tag_change(
        self,
        resource: Resource,  # noqa: ARG002 - observer protocol argument
        old_tags: dict[str, str],  # noqa: ARG002 - observer protocol argument
        new_tags: dict[str, str],  # noqa: ARG002 - observer protocol argument
        timestamp: datetime,  # noqa: ARG002 - observer protocol argument
    ) -> None:
        """Handle a resource tag change event.

        No-op here: the director records tag changes against the interval
        ledger itself (``FluxDirector._notify_tag_change``), closing and
        reopening the active interval with the new tags. Rendering at
        finalize reads tags off each closed interval into the ``Tags``
        column, so this observer needs no per-event bookkeeping of its own.
        """

    def finalize(self) -> None:
        """Render all closed billable intervals and write the FOCUS Parquet file.

        Expands the ledger's closed intervals into hourly rows, decorates
        them with bill/charge/service columns, writes a single Parquet file
        with the full pinned FOCUS v1.4 schema, and emits the D-E thinness
        caveat README alongside it.
        """
        intervals = [
            interval for interval in self.interval_ledger.closed_intervals if interval.is_billable
        ]
        usage = [
            item
            for idx, interval in enumerate(intervals)
            for item in _interval_usage_items(interval, self.pricing_loader, idx)
        ]
        hourly = _expand_to_hourly(usage)

        # Tags come from the interval itself (the tags in force during that
        # interval), never from current world state -- a resource's tags can
        # differ across its own intervals after a modify_tags mutation.
        tags_by_interval: dict[int, tuple[tuple[str, str], ...]] = {
            idx: interval.tags for idx, interval in enumerate(intervals)
        }

        table = _build_focus_table(
            hourly,
            tags_by_interval=tags_by_interval,
            payer_account_ids=self._payer_account_ids,
            seed=self._seed,
        )
        self._write_table(table)
        write_focus_thinness_readme(self.output_dir / _FOCUS_OUTPUT_DIRNAME)

    def _write_table(self, table: pa.Table) -> Path:
        """Write the rendered table to Parquet via the streaming writer seam.

        Args:
            table: The table with the full pinned FOCUS v1.4 schema.

        Returns:
            The path of the written Parquet file.
        """
        output_dir = self.output_dir / _FOCUS_OUTPUT_DIRNAME
        output_dir.mkdir(parents=True, exist_ok=True)
        path = output_dir / _FOCUS_FILENAME
        write_batches([table], path, schema=table.schema, mkdir=False)
        return path
