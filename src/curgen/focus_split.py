"""FOCUS split cost allocation: turn host charges into per-pod and per-task charges.

FOCUS (Data Generator-Calculated Split Cost Allocation Handling, v1.3 onwards)
replaces an *origin charge* with several *allocated charges*. Every dimension and
unit price of the origin is repeated on each allocated charge, and every summable
metric (costs and quantities) adds up to the origin's value. ``ResourceId`` therefore
stays the host and ``AllocatedResourceId`` names the pod or task. The cost of
capacity nobody used becomes one more allocated charge whose
``AllocatedResourceId`` is null.

This is unlike CUR 2.0, where the host's rows stay and zero-cost split rows are added
beside them. The shares are the same ones, though: both renderers build hosts and
workloads with :mod:`curgen.split_hosts` and divide them with
:func:`curgen.split_cost.allocate`. Here the allocator splits a host cost of 1, so
its ``split_cost`` figures are the ratios FOCUS publishes in
``AllocatedMethodDetails``, and one set of ratios splits every charge of the host
hour, whatever commitment or discount priced it.

Everything is integer arithmetic once the ratios are fixed: a value is split in
units of its own ten-decimal scale by the largest-remainder method, so the parts add
up to the whole exactly, not to within a tolerance.

Rows stream through: :meth:`FocusSplitAllocator.expand` yields tables of bounded
size, and only the workloads of the hour (or, for a daily rollup, the day) being
rendered are held.
"""

from __future__ import annotations

import heapq
import json
import math
from array import array
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any

import pyarrow as pa
import pyarrow.compute as pc

from curgen.focus_metadata import focus_service_info
from curgen.split_cost import Host, SplitRow, allocate, place_ecs_tasks, synthesize_eks_pods
from curgen.split_hosts import (
    SplitContext,
    container_host,
    ecs_cluster_tasks,
    hour_index_of,
    span_at,
)

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence
    from datetime import date, datetime

    from curgen.split_cost import HostKind, Seed

#: ``AllocatedMethodId`` of every allocated charge. The method it names is
#: documented in ``docs/OUTPUT_FORMAT_SPEC.md``; a change to how shares are computed
#: needs a new ID there.
ALLOCATED_METHOD_ID = "curgen-split-cost-v1"

#: ``UsageUnit`` of the two ``AllocatedMethodDetails`` elements, in order.
USAGE_UNITS = ("vCPU-Hours", "GB-Hours")

#: Ratios are published to twelve decimals, held as integers of this unit so the
#: ratios of one origin charge add up to exactly 1.
_RATIO_UNITS = 10**12
#: Scale the allocator's float shares are read at. A share below one ratio unit is
#: float noise from a fully used dimension, not idle capacity.
_SHARE_SCALE = 10**15
_SHARE_NOISE = _SHARE_SCALE // _RATIO_UNITS

#: Decimal places of the pinned FOCUS money and quantity type.
_DECIMAL_SCALE = 10
#: Decimals kept on ``UsageQuantity``; it is descriptive and never summed into cost.
_USAGE_DIGITS = 10

_HOUR = timedelta(hours=1)

#: The columns an allocated charge fills and every other charge leaves null.
ALLOCATED_COLUMNS = (
    "AllocatedMethodDetails",
    "AllocatedMethodId",
    "AllocatedResourceId",
    "AllocatedResourceName",
    "AllocatedServiceName",
    "AllocatedTags",
)

#: One hour of a rolled-up origin charge: its start and its ``PricingQuantity``.
HourWeight = tuple["datetime", Decimal]


def apportion(total: int, weights: Sequence[int]) -> list[int]:
    """Split ``total`` in proportion to ``weights`` so the parts sum to it exactly.

    Largest-remainder method: every part is floored, then the units left over go
    to the largest remainders, earliest first on a tie. No part is more than one
    unit away from its exact share.

    Args:
        total: The integer amount to split. May be negative.
        weights: Non-negative integer weights with a positive sum.

    Returns:
        One integer per weight.
    """
    if total < 0:
        return [-part for part in apportion(-total, weights)]
    weight_sum = sum(weights)
    parts: list[int] = []
    remainders: list[tuple[int, int]] = []
    for index, weight in enumerate(weights):
        part, remainder = divmod(total * weight, weight_sum)
        parts.append(part)
        remainders.append((-remainder, index))
    for _, index in heapq.nsmallest(total - sum(parts), remainders):
        parts[index] += 1
    return parts


@dataclass(frozen=True)
class _Target:
    """What a share of a host hour is allocated to: a pod, a task, or nothing.

    The unallocated remainder is the target with no resource ID.
    """

    resource_id: str | None
    name: str | None
    tags: Mapping[str, str]


_UNALLOCATED = _Target(resource_id=None, name=None, tags={})


@dataclass(frozen=True)
class _HostHour:
    """One host hour's shares, one position per target.

    Attributes:
        kind: ``"eks"`` or ``"ecs"``.
        targets: The workloads in resource-ID order, then the unallocated
            remainder when the hour has one.
        ratios: Shares in :data:`_RATIO_UNITS`, vCPU then memory for each target.
            They sum to exactly :data:`_RATIO_UNITS`.
        usage: vCPU- and GB-hours behind each share, in the same layout.
    """

    kind: HostKind
    targets: tuple[_Target, ...]
    ratios: array[int]
    usage: array[float]


@dataclass(frozen=True)
class _Allocation:
    """The rendered split of one origin charge, reusable for its host's other charges."""

    service_name: str
    targets: tuple[_Target, ...]
    weights: tuple[int, ...]
    details: tuple[str, ...]


def _display_name(kind: HostKind, resource_id: str) -> str:
    """Return the pod's own name, or the task ARN: an ECS task has no name.

    FOCUS lets ``AllocatedResourceName`` repeat the ID when there is no separate
    display name.
    """
    parts = resource_id.split("/")
    return parts[-2] if kind == "eks" and len(parts) > 2 else resource_id


def _method_details(ratios: Sequence[int], usage: Sequence[float]) -> str:
    """Render one ``AllocatedMethodDetails`` object, one element per dimension."""
    elements = [
        {
            "AllocatedRatio": ratio / _RATIO_UNITS,
            "UsageQuantity": round(quantity, _USAGE_DIGITS),
            "UsageUnit": unit,
        }
        for ratio, quantity, unit in zip(ratios, usage, USAGE_UNITS, strict=True)
    ]
    return json.dumps({"Elements": elements}, separators=(",", ":"))


def _to_units(value: Decimal) -> int:
    """Return a ten-decimal value as an integer of its last decimal place."""
    return int(value.scaleb(_DECIMAL_SCALE))


def _from_units(units: int) -> Decimal:
    """Invert :func:`_to_units`."""
    return Decimal(units).scaleb(-_DECIMAL_SCALE)


class FocusSplitAllocator:
    """Splits rendered FOCUS host charges into allocated charges.

    Args:
        context: The run's container hosts and tasks.
        seed: The scenario seed, so workloads match CUR 2.0's.
        additive_columns: FOCUS columns that are sums and so get divided. Every
            other column is copied from the origin charge.
        daily: Whether charges arrive rolled up to a day. It only sets how long an
            hour's shares are kept.
        max_rows: Origin charges stop being added to an output table once it holds
            this many rows.
    """

    def __init__(
        self,
        context: SplitContext,
        seed: Seed,
        *,
        additive_columns: Sequence[str],
        daily: bool,
        max_rows: int,
    ) -> None:
        self._context = context
        self._seed = seed
        self._additive_columns = tuple(additive_columns)
        self._daily = daily
        self._max_rows = max_rows
        self.host_ids: tuple[str, ...] = tuple(
            sorted({*context.eks_hosts, *context.ecs_cluster_of})
        )
        self._host_id_array = pa.array(self.host_ids, type=pa.string())
        # Charges arrive in time order, so only the current hour's (or day's)
        # shares can be asked for again.
        self._period: datetime | date | None = None
        self._hours: dict[tuple[str, datetime], _HostHour | None] = {}
        self._allocations: dict[tuple[str, tuple[tuple[datetime, int], ...]], _Allocation] = {}

    def is_allocated(self, resource_id: str, hour: datetime) -> bool:
        """Whether a host's charges in ``hour`` are split.

        ``False`` for an ECS instance hour with no task on it: like CUR 2.0, that
        hour stays on the host's own row.
        """
        return self._host_hour(resource_id, hour) is not None

    def expand(
        self, table: pa.Table, hours: Sequence[Sequence[HourWeight] | None] | None = None
    ) -> Iterator[pa.Table]:
        """Replace every host charge in ``table`` with its allocated charges.

        An allocated charge takes its origin's place in the row order, workloads in
        resource-ID order and the unallocated remainder last. Other rows pass
        through unchanged. ``InvoiceDetailId`` is copied like any other column, so
        the caller must renumber it.

        Args:
            table: Rendered charges ordered by ``ChargePeriodStart``.
            hours: For a rolled-up table, each row's billed hours with their
                ``PricingQuantity``, or ``None`` for a row that is not split. Hours
                with no workload must not be merged with hours that have one. Omit
                it when each row is one hour.

        Yields:
            Tables with ``table``'s schema, none much larger than ``max_rows``
            plus one origin charge's rows.
        """
        table = table.combine_chunks()
        if hours is None:
            hours = self._hourly_weights(table)
        split_rows = [index for index, weights in enumerate(hours) if weights]
        if not split_rows:
            if table.num_rows:
                yield table
            return

        picked = pa.array(split_rows, type=pa.int64())
        resource_ids = table.column("ResourceId").take(picked).to_pylist()
        host_tags = table.column("Tags").take(picked).to_pylist()
        metrics = {
            name: table.column(name).take(picked).to_pylist() for name in self._additive_columns
        }

        batch = _Batch(table, self._additive_columns)
        cursor = 0
        for position, row in enumerate(split_rows):
            row_hours = hours[row]
            assert row_hours is not None
            resource_id = str(resource_ids[position])
            if not self.is_allocated(resource_id, row_hours[0][0]):
                continue  # Nothing ran on the host: a later copy picks the row up.
            while cursor < row:
                stop = min(row, cursor + max(self._max_rows - batch.row_count, 1))
                batch.add_unchanged(cursor, stop)
                cursor = stop
                if batch.row_count >= self._max_rows:
                    yield batch.build()
                    batch = _Batch(table, self._additive_columns)
            batch.add_allocated(
                row,
                self._allocation(resource_id, row_hours),
                {name: values[position] for name, values in metrics.items()},
                host_tags[position],
            )
            cursor = row + 1
            if batch.row_count >= self._max_rows:
                yield batch.build()
                batch = _Batch(table, self._additive_columns)
        if cursor < table.num_rows:
            batch.add_unchanged(cursor, table.num_rows)
        if batch.row_count:
            yield batch.build()

    def _hourly_weights(self, table: pa.Table) -> list[list[HourWeight] | None]:
        """Return each host charge's one billed hour, or ``None`` for any other row."""
        hours: list[list[HourWeight] | None] = [None] * table.num_rows
        rows = pc.indices_nonzero(
            pc.is_in(table.column("ResourceId"), value_set=self._host_id_array)
        )
        candidates = table.select(
            ["ChargeCategory", "ResourceId", "ChargePeriodStart", "ChargePeriodEnd"]
        ).take(rows)
        for row, charge in zip(rows.to_pylist(), candidates.to_pylist(), strict=True):
            start = charge["ChargePeriodStart"]
            if (
                row is not None
                and charge["ChargeCategory"] == "Usage"
                and charge["ChargePeriodEnd"] - start <= _HOUR
            ):
                hours[row] = [(start, Decimal(1))]
        return hours

    def _allocation(self, resource_id: str, hours: Sequence[HourWeight]) -> _Allocation:
        """Return the split of one origin charge over the hours it covers.

        A rolled-up charge weighs each hour's ratios by the quantity that hour
        billed, which is how the hour's costs entered the day's total.
        """
        quantities: dict[datetime, int] = {}
        for hour, billed in hours:
            quantities[hour] = quantities.get(hour, 0) + _to_units(billed)
        if not any(quantities.values()):
            quantities = dict.fromkeys(quantities, 1)
        key = (resource_id, tuple(sorted(quantities.items())))
        self._host_hour(resource_id, key[1][0][0])  # evicts the previous period
        cached = self._allocations.get(key)
        if cached is not None:
            return cached

        # Merge the hours by workload; the unallocated remainder is keyed None.
        targets: dict[str | None, _Target] = {}
        ratios: dict[str | None, list[int]] = {}
        usage: dict[str | None, list[array[float]]] = {}
        kind: HostKind = "eks"
        for hour, quantity in key[1]:
            shares = self._host_hour(resource_id, hour)
            assert shares is not None, f"{resource_id} is not split in {hour}"
            kind = shares.kind
            for position, target in enumerate(shares.targets):
                name = target.resource_id
                targets.setdefault(name, target)
                totals = ratios.setdefault(name, [0, 0])
                totals[0] += quantity * shares.ratios[2 * position]
                totals[1] += quantity * shares.ratios[2 * position + 1]
                usage.setdefault(name, []).append(shares.usage[2 * position : 2 * position + 2])

        names = sorted(targets, key=lambda name: (name is None, name or ""))
        published = apportion(_RATIO_UNITS, [part for name in names for part in ratios[name]])
        allocation = _Allocation(
            service_name=focus_service_info("AmazonEKS" if kind == "eks" else "AmazonECS").name,
            targets=tuple(targets[name] for name in names),
            weights=tuple(sum(ratios[name]) for name in names),
            details=tuple(
                _method_details(
                    published[2 * index : 2 * index + 2],
                    [math.fsum(column) for column in zip(*usage[name], strict=True)],
                )
                for index, name in enumerate(names)
            ),
        )
        self._allocations[key] = allocation
        return allocation

    def _host_hour(self, resource_id: str, hour: datetime) -> _HostHour | None:
        """Return a host hour's shares, or ``None`` when nothing ran on the host."""
        period: datetime | date = hour.date() if self._daily else hour
        if period != self._period:
            self._period = period
            self._hours.clear()
            self._allocations.clear()
        key = (resource_id, hour)
        if key not in self._hours:
            cluster_key = self._context.ecs_cluster_of.get(resource_id)
            if cluster_key is not None:
                # Tasks are packed over the whole cluster, so its hosts resolve together.
                self._resolve_cluster_hour(cluster_key, hour)
            else:
                self._resolve_node_group_hour(resource_id, hour)
        return self._hours.setdefault(key, None)

    def _resolve_node_group_hour(self, resource_id: str, hour: datetime) -> None:
        """Compute one EKS node group hour's shares."""
        span = span_at(self._context.eks_hosts.get(resource_id, ()), hour)
        if span is None:
            return
        host = container_host(
            resource_id, span, effective_cost=1.0, net_cost=1.0, public_on_demand_cost=1.0
        )
        pods = synthesize_eks_pods(self._seed, host, hour_index_of(self._context.sim_start, hour))
        self._hours[(resource_id, hour)] = self._shares(host, allocate(host, pods))

    def _resolve_cluster_hour(self, cluster_key: tuple[str, str, str], hour: datetime) -> None:
        """Compute the shares of every instance of one ECS cluster in one hour."""
        hosts: list[Host] = []
        for resource_id, spans in self._context.ecs_hosts.get(cluster_key, {}).items():
            span = span_at(spans, hour)
            if span is not None:
                hosts.append(
                    container_host(
                        resource_id,
                        span,
                        effective_cost=1.0,
                        net_cost=1.0,
                        public_on_demand_cost=1.0,
                    )
                )
        tasks = ecs_cluster_tasks(self._context, self._seed, cluster_key, hour)
        placed = place_ecs_tasks(tasks, hosts)
        for host in hosts:
            self._hours[(host.resource_id, hour)] = self._shares(
                host, allocate(host, placed[host.resource_id])
            )

    def _shares(self, host: Host, rows: Sequence[SplitRow]) -> _HostHour | None:
        """Turn the allocator's rows for a host of cost 1 into exact shares.

        Args:
            host: The host, with every cost set to 1.
            rows: Its split rows: vCPU then memory for each workload.

        Returns:
            The host hour's shares, or ``None`` with no workloads or no capacity.
        """
        shares = [round(row.split_cost * _SHARE_SCALE) for row in rows]
        idle = [
            round(math.fsum(row.unused_cost for row in rows[d::2]) * _SHARE_SCALE) for d in (0, 1)
        ]
        idle = [share if share > _SHARE_NOISE else 0 for share in idle]
        if not any(shares):
            return None
        targets = [
            _Target(row.resource_id, _display_name(host.kind, row.resource_id), row.tags)
            for row in rows[::2]
        ]
        usage = [row.split_usage for row in rows]
        if any(idle):
            targets.append(_UNALLOCATED)
            shares += idle
            for dimension, capacity in enumerate((host.vcpu, host.memory_gib)):
                used = math.fsum(row.split_usage for row in rows[dimension::2])
                usage.append(max(capacity - used, 0.0))
        return _HostHour(
            kind=host.kind,
            targets=tuple(targets),
            ratios=array("q", apportion(_RATIO_UNITS, shares)),
            usage=array("d", usage),
        )


class _Batch:
    """Collects output rows as source row numbers plus the values that differ."""

    def __init__(self, table: pa.Table, additive_columns: Sequence[str]) -> None:
        self._table = table
        self._source_rows: list[int] = []
        self._allocated: list[bool] = []
        self._values: dict[str, list[Any]] = {
            name: [] for name in (*additive_columns, *ALLOCATED_COLUMNS)
        }
        self._additive_columns = tuple(additive_columns)
        self.row_count = 0

    def add_unchanged(self, start: int, stop: int) -> None:
        """Copy source rows ``[start, stop)``."""
        self._source_rows.extend(range(start, stop))
        self._allocated.extend([False] * (stop - start))
        self.row_count += stop - start

    def add_allocated(
        self,
        row: int,
        allocation: _Allocation,
        metrics: Mapping[str, Decimal | None],
        host_tags: str | None,
    ) -> None:
        """Replace source row ``row`` with one row per allocation target."""
        count = len(allocation.targets)
        self._source_rows.extend([row] * count)
        self._allocated.extend([True] * count)
        self.row_count += count

        # Most metrics of a charge share a value, so each value is split once.
        parts: dict[Decimal | None, list[Decimal | None]] = {None: [None] * count}
        for name in self._additive_columns:
            value = metrics[name]
            if value not in parts:
                assert value is not None
                parts[value] = [
                    _from_units(part) for part in apportion(_to_units(value), allocation.weights)
                ]
            self._values[name].extend(parts[value])

        host_keys = json.loads(host_tags).keys() if host_tags else ()
        values = self._values
        values["AllocatedMethodDetails"].extend(allocation.details)
        values["AllocatedMethodId"].extend([ALLOCATED_METHOD_ID] * count)
        values["AllocatedServiceName"].extend([allocation.service_name] * count)
        for target in allocation.targets:
            values["AllocatedResourceId"].append(target.resource_id)
            values["AllocatedResourceName"].append(target.name)
            # FOCUS: AllocatedTags must not repeat a tag already in Tags.
            own = {key: value for key, value in target.tags.items() if key not in host_keys}
            values["AllocatedTags"].append(json.dumps(own, sort_keys=True) if own else None)

    def build(self) -> pa.Table:
        """Assemble the collected rows into one table with the source schema."""
        table = self._table.take(pa.array(self._source_rows, type=pa.int64())).combine_chunks()
        mask = pa.array(self._allocated, type=pa.bool_())
        for name, values in self._values.items():
            index = table.schema.get_field_index(name)
            field = table.schema.field(index)
            column = pc.replace_with_mask(
                table.column(index), mask, pa.array(values, type=field.type)
            )
            table = table.set_column(index, field, column)
        return table
