"""Commitment pricing for CURGen.

This module turns a :class:`~curgen.commitments.models.ReservedInstanceCommitment`
or :class:`~curgen.commitments.models.SavingsPlanCommitment` into per-unit
hourly rates. Published AWS list rates come from the commitment rate files
(``pricing/commitments/``), which are read lazily on the first lookup so that
scenarios without commitments never touch them.

A commitment may instead carry a scenario override -- an explicit
``effective_rate`` or a ``discount_rate`` against on-demand -- and every
missing published rate is recorded as a fallback and warned about exactly
once, mirroring :class:`curgen.pricing.PricingLoader`.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterable
from dataclasses import dataclass, replace
from decimal import Decimal
from pathlib import Path
from typing import Any

import pyarrow as pa

from curgen.commitments import rate_files
from curgen.commitments.models import (
    CommitmentTerm,
    PaymentOption,
    ReservedInstanceCommitment,
    SavingsPlanCommitment,
)
from curgen.commitments.normalization import unit_normalization_factor
from curgen.data import COMMITMENTS_RATES_DIR

logger = logging.getLogger(__name__)

#: Columns that make up the artifact's natural primary key, in schema order.
_PRIMARY_KEY_FIELDS: tuple[str, ...] = (
    "commitment_family",
    "service",
    "region",
    "offering_type",
    "lease_contract_length",
    "purchase_option",
    "instance_type",
    "operating_system",
    "tenancy",
    "engine",
    "deployment_option",
    "usage_component",
)

#: Value columns stored per primary key in the in-memory lookup index.
_VALUE_FIELDS: tuple[str, ...] = (
    "effective_rate",
    "upfront_fee",
    "recurring_hourly_rate",
    "normalization_factor",
)

#: Key components in fallback log order; service and region are reported separately.
_FALLBACK_KEY_INDICES: tuple[int, ...] = (0, 3, 4, 5, 6, 7, 8, 9, 10, 11)

_ZERO = Decimal("0")
_ONE = Decimal("1")
_TWO = Decimal("2")
_HUNDRED = Decimal("100")


def _as_string(value: Any) -> str:
    """Render a rate-row value as a lookup key component, mapping NULL to ``""``."""
    if value is None:
        return ""
    return str(value)


def _as_decimal(value: Any) -> Decimal:
    """Convert a rate-row number to Decimal without binary float noise."""
    return Decimal(str(value))


def _discount_pct(od_rate: Decimal, effective_rate: Decimal) -> Decimal:
    """Return the effective discount as a percentage of on-demand."""
    if od_rate > 0:
        return (od_rate - effective_rate) / od_rate * _HUNDRED
    return _ZERO


@dataclass(frozen=True)
class CommitmentRates:
    """Per-unit hourly rates for a commitment.

    Attributes:
        od_rate: The on-demand rate the commitment is measured against.
        effective_rate: The amortized hourly rate the commitment pays.
        hourly_upfront_amortization: The upfront fee spread across the term.
        hourly_recurring_fee: The recurring hourly fee.
        total_upfront: The upfront fee for the whole term, or for what is left
            of it on a reservation that came out of an exchange.
        discount_pct: The percentage saved against on-demand.
        normalization_factor: AWS NormalizationSizeFactor for the covered
            instance type, when the offer publishes one.
    """

    od_rate: Decimal
    effective_rate: Decimal
    hourly_upfront_amortization: Decimal
    hourly_recurring_fee: Decimal
    total_upfront: Decimal
    discount_pct: Decimal
    normalization_factor: Decimal | None = None


@dataclass(frozen=True)
class SavingsPlanCommitmentSplit:
    """The plan-level fees of a Savings Plan, split by payment option.

    Attributes:
        hourly_commitment: The hourly spend the plan commits to.
        hourly_upfront_amortization: The upfront fee spread across the term.
        hourly_recurring_fee: The recurring hourly fee.
        total_upfront: The whole-term upfront fee.
    """

    hourly_commitment: Decimal
    hourly_upfront_amortization: Decimal
    hourly_recurring_fee: Decimal
    total_upfront: Decimal


def payment_option_split(
    effective_hourly: Decimal,
    term: CommitmentTerm,
    payment_option: PaymentOption,
) -> tuple[Decimal, Decimal, Decimal]:
    """Split an effective hourly rate into fees for a payment option.

    Args:
        effective_hourly: The amortized hourly rate over the whole term.
        term: The commitment lease length.
        payment_option: How the commitment is paid for.

    Returns:
        A ``(hourly_upfront_amortization, hourly_recurring_fee,
        total_upfront)`` tuple.
    """
    if payment_option is PaymentOption.ALL_UPFRONT:
        return (effective_hourly, _ZERO, effective_hourly * term.hours)
    if payment_option in (PaymentOption.PARTIAL_UPFRONT, PaymentOption.HEAVY_UTILIZATION):
        half = effective_hourly / _TWO
        return (half, effective_hourly - half, half * term.hours)
    return (_ZERO, effective_hourly, _ZERO)


def get_sp_commitment_split(sp: SavingsPlanCommitment) -> SavingsPlanCommitmentSplit:
    """Split a Savings Plan's hourly commitment into plan-level fees.

    Args:
        sp: The Savings Plan to price.

    Returns:
        The plan-level fee split for the plan's term and payment option.
    """
    upfront, recurring, total = payment_option_split(
        sp.hourly_commitment, sp.term, sp.payment_option
    )
    return SavingsPlanCommitmentSplit(
        hourly_commitment=sp.hourly_commitment,
        hourly_upfront_amortization=upfront,
        hourly_recurring_fee=recurring,
        total_upfront=total,
    )


class CommitmentPricingProvider:
    """Look up per-unit rates for Reserved Instances and Savings Plans.

    Rates are indexed by their natural primary key on the first lookup and
    cached for the lifetime of the provider. Constructing a provider never
    touches the filesystem.

    Attributes:
        fallbacks: Distinct ``(service, region, key)`` misses, in first-seen order.
        fallback_count: Number of distinct misses recorded so far.
    """

    def __init__(
        self,
        *,
        rates_dir: Path | None = None,
        table: pa.Table | None = None,
    ) -> None:
        """Initialize the provider without reading any pricing data.

        Args:
            rates_dir: Directory of commitment rate files. Defaults to the bundled
                ``pricing/commitments/`` at lookup time.
            table: An already-loaded rate table, for tests and callers that
                already hold the data.
        """
        self._rates_dir = rates_dir
        self._table = table
        self._index: dict[tuple[str, ...], tuple[Any, Any, Any, Any]] = {}
        self._loaded = False
        self._loaded_slices: set[tuple[str, str, str]] = set()
        self._load_lock = threading.Lock()
        self._fallback_lock = threading.Lock()
        self._fallback_seen: set[tuple[str, str, str]] = set()
        self._fallback_log: list[tuple[str, str, str]] = []

    def _ensure_slice_loaded(self, family: str, service: str, region: str) -> None:
        """Lazily load only the ``(family, service, region)`` slice needed.

        One file holds one family of one service, and only the region's column is converted,
        so a slice costs a few thousand rows instead of the full ~1M.
        """
        slice_key = (family, service, region)
        if self._table is not None:
            if self._loaded:
                return
            with self._load_lock:
                if not self._loaded:
                    self._index_rows(self._table.to_pylist())
                    self._loaded = True
            return

        if slice_key in self._loaded_slices:
            return
        with self._load_lock:
            if slice_key in self._loaded_slices:
                return
            directory = self._rates_dir or COMMITMENTS_RATES_DIR
            path = directory / rate_files.file_name(service, family)
            if path.is_file():
                self._index_rows(rate_files.read_rates(path, region))
            self._loaded_slices.add(slice_key)

    def _index_rows(self, rows: Iterable[dict[str, Any]]) -> None:
        """Index ``rows`` under their natural primary key, NULL rendered as ``""``."""
        for row in rows:
            key = tuple(_as_string(row.get(name)) for name in _PRIMARY_KEY_FIELDS)
            effective, upfront, recurring, factor = (row.get(name) for name in _VALUE_FIELDS)
            self._index[key] = (effective, upfront, recurring, factor)

    @property
    def fallbacks(self) -> list[tuple[str, str, str]]:
        """Distinct (service, region, key) fallbacks seen so far, in first-seen order."""
        with self._fallback_lock:
            return list(self._fallback_log)

    @property
    def fallback_count(self) -> int:
        """Number of distinct commitment pricing fallbacks recorded so far."""
        return len(self.fallbacks)

    def _record_fallback(self, service: str, region: str, key: str) -> None:
        """Record one fallback event, warning only the first time."""
        entry = (service, region, key)
        with self._fallback_lock:
            if entry in self._fallback_seen:
                return
            self._fallback_seen.add(entry)
            self._fallback_log.append(entry)
        logger.warning("Commitment pricing fallback: %s/%s/%s", service, region, key)

    @staticmethod
    def _fallback_key(key: tuple[str, ...]) -> str:
        """Render the non-service, non-region components of a lookup key."""
        return "|".join(key[index] for index in _FALLBACK_KEY_INDICES)

    def get_ri_rates(
        self,
        ri: ReservedInstanceCommitment,
        *,
        od_rate: Decimal,
    ) -> CommitmentRates:
        """Return per-unit hourly rates for a Reserved Instance.

        Args:
            ri: The Reserved Instance to price.
            od_rate: The on-demand hourly rate for one unit.

        Returns:
            The commitment's rates. Rates are per unit and are never
            multiplied by the commitment's count.
        """
        rates = self._whole_term_ri_rates(ri, od_rate=od_rate)
        if ri.exchange is None:
            return rates
        return replace(
            rates, total_upfront=rates.hourly_upfront_amortization * Decimal(ri.lease_hours)
        )

    def _whole_term_ri_rates(
        self, ri: ReservedInstanceCommitment, *, od_rate: Decimal
    ) -> CommitmentRates:
        """Return the rates of a reservation held for its whole term."""
        if ri.effective_rate is not None:
            effective = ri.effective_rate
            upfront, recurring, total_upfront = payment_option_split(
                effective, ri.term, ri.payment_option
            )
            return CommitmentRates(
                od_rate=od_rate,
                effective_rate=effective,
                hourly_upfront_amortization=upfront,
                hourly_recurring_fee=recurring,
                total_upfront=total_upfront,
                discount_pct=_discount_pct(od_rate, effective),
                normalization_factor=unit_normalization_factor(
                    ri.service,
                    ri.instance_type,
                    multi_az=(ri.deployment_option == "Multi-AZ"),
                ),
            )
        if ri.discount_rate is not None:
            effective = od_rate * (_ONE - ri.discount_rate)
            upfront, recurring, total_upfront = payment_option_split(
                effective, ri.term, ri.payment_option
            )
            return CommitmentRates(
                od_rate=od_rate,
                effective_rate=effective,
                hourly_upfront_amortization=upfront,
                hourly_recurring_fee=recurring,
                total_upfront=total_upfront,
                discount_pct=_discount_pct(od_rate, effective),
                normalization_factor=unit_normalization_factor(
                    ri.service,
                    ri.instance_type,
                    multi_az=(ri.deployment_option == "Multi-AZ"),
                ),
            )

        self._ensure_slice_loaded("reserved_instance", ri.service, ri.region)
        key = (
            "reserved_instance",
            ri.service,
            ri.region,
            ri.offering_class.value,
            ri.term.value,
            ri.payment_option.value,
            ri.instance_type,
            ri.operating_system or "",
            ri.tenancy or "",
            ri.engine or "",
            ri.deployment_option or "",
            "capacity_unit" if ri.service == "dynamodb" else "instance",
        )

        row = self._index.get(key)
        if row is None:
            self._record_fallback(ri.service, ri.region, self._fallback_key(key))
            upfront, recurring, total_upfront = payment_option_split(
                od_rate, ri.term, ri.payment_option
            )
            return CommitmentRates(
                od_rate=od_rate,
                effective_rate=od_rate,
                hourly_upfront_amortization=upfront,
                hourly_recurring_fee=recurring,
                total_upfront=total_upfront,
                discount_pct=_ZERO,
                normalization_factor=unit_normalization_factor(
                    ri.service,
                    ri.instance_type,
                    multi_az=(ri.deployment_option == "Multi-AZ"),
                ),
            )

        raw_effective, raw_upfront, raw_recurring, row_factor = row
        effective = _as_decimal(raw_effective)
        upfront_fee = _ZERO if raw_upfront is None else _as_decimal(raw_upfront)
        recurring_fee = _ZERO if raw_recurring is None else _as_decimal(raw_recurring)
        return CommitmentRates(
            od_rate=od_rate,
            effective_rate=effective,
            hourly_upfront_amortization=upfront_fee / Decimal(ri.term.hours),
            hourly_recurring_fee=recurring_fee,
            total_upfront=upfront_fee,
            discount_pct=_discount_pct(od_rate, effective),
            normalization_factor=None if row_factor is None else _as_decimal(row_factor),
        )

    def get_sp_rate(
        self,
        sp: SavingsPlanCommitment,
        *,
        service: str,
        region: str,
        usage_component: str,
        od_rate: Decimal,
        instance_type: str | None = None,
        operating_system: str | None = None,
        tenancy: str | None = None,
    ) -> CommitmentRates:
        """Return per-unit hourly rates for one Savings Plan usage component.

        Args:
            sp: The Savings Plan to price.
            service: The service the usage belongs to.
            region: The region the usage ran in.
            usage_component: The billed component, e.g. ``instance``.
            od_rate: The on-demand hourly rate for one unit.
            instance_type: The instance type, when the row is instance-scoped.
            operating_system: The operating system, when the row is scoped by it.
            tenancy: The tenancy, when the row is scoped by it.

        Returns:
            The commitment's rates. Per-usage Savings Plan rates carry no
            plan-level fees; those come from :func:`get_sp_commitment_split`.
        """
        if sp.effective_rate is not None:
            effective = sp.effective_rate
            return CommitmentRates(
                od_rate=od_rate,
                effective_rate=effective,
                hourly_upfront_amortization=_ZERO,
                hourly_recurring_fee=_ZERO,
                total_upfront=_ZERO,
                discount_pct=_discount_pct(od_rate, effective),
                normalization_factor=None,
            )
        if sp.discount_rate is not None:
            effective = od_rate * (_ONE - sp.discount_rate)
            return CommitmentRates(
                od_rate=od_rate,
                effective_rate=effective,
                hourly_upfront_amortization=_ZERO,
                hourly_recurring_fee=_ZERO,
                total_upfront=_ZERO,
                discount_pct=_discount_pct(od_rate, effective),
                normalization_factor=None,
            )

        self._ensure_slice_loaded("savings_plan", service, region)
        if service == "ec2":
            instance_type_value = instance_type or ""
            operating_system_value = operating_system or ""
            tenancy_value = tenancy or ""
        else:
            instance_type_value = ""
            operating_system_value = ""
            tenancy_value = ""
        key = (
            "savings_plan",
            service,
            region,
            sp.offering_type.value,
            sp.term.value,
            sp.payment_option.value,
            instance_type_value,
            operating_system_value,
            tenancy_value,
            "",
            "",
            usage_component,
        )

        row = self._index.get(key)
        if row is None:
            self._record_fallback(service, region, self._fallback_key(key))
            return CommitmentRates(
                od_rate=od_rate,
                effective_rate=od_rate,
                hourly_upfront_amortization=_ZERO,
                hourly_recurring_fee=_ZERO,
                total_upfront=_ZERO,
                discount_pct=_ZERO,
                normalization_factor=None,
            )
        raw_effective, _raw_upfront, _raw_recurring, row_factor = row
        effective = _as_decimal(raw_effective)
        return CommitmentRates(
            od_rate=od_rate,
            effective_rate=effective,
            hourly_upfront_amortization=_ZERO,
            hourly_recurring_fee=_ZERO,
            total_upfront=_ZERO,
            discount_pct=_discount_pct(od_rate, effective),
            normalization_factor=None if row_factor is None else _as_decimal(row_factor),
        )
