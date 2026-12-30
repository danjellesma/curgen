"""FOCUS 1.2 the way AWS Data Exports writes it (the ``FOCUS_1_2_AWS`` table).

CURGen's other FOCUS versions follow the plain specification. FOCUS 1.2 is the
version AWS exports, so CURGen writes AWS's table for it: the 57 specification
columns, three AWS columns (``x_Discounts``, ``x_Operation``, ``x_ServiceCode``)
and AWS's data types, all pinned in ``schemas/focus_v1_2_columns.json``.

The renderer builds every row once, against the newest specification version. It
adds the :data:`CARRIER_FIELDS` to that table so the AWS-only values reach this
module; no other version's projection selects them, so AWS vocabulary never
reaches another version's file.

What differs from the newer versions:

- ``ProviderName`` and ``PublisherName`` replace ``ServiceProviderName`` and
  ``HostProviderName``. This is not a rename: FOCUS 1.2 names the *cloud* as the
  provider of a marketplace purchase and the seller as its publisher
  (specification appendix, Origination of Cost Data).
- A Savings Plan's charges are named ``Savings Plans for AWS Compute usage``. Its
  hourly fee and unused commitment are priced per hour and carry their own amount
  as list and contracted cost, where the other versions price them in dollars and
  leave both costs at zero (see :func:`_savings_plan_columns`).
- ``SkuMeter`` is the AWS usage type, where the other versions name the meter in
  vendor-neutral words.
- Costs, prices and quantities are ``double``, ``Tags`` and ``SkuPriceDetails``
  are string maps, and timestamps have millisecond precision.
- Split cost allocation does not exist: the table has no ``Allocated*`` columns
  and AWS offers no such configuration, so a host's charge stays one row.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, cast

import pyarrow as pa
import pyarrow.compute as pc

from curgen.schemas import focus_schema

if TYPE_CHECKING:
    from collections.abc import Callable

#: The FOCUS version written as AWS's own export table.
AWS_FOCUS_VERSION = "1.2"

#: Internal column holding what a declared discount took off ``BilledCost``.
#: Negative, and null on a charge no discount changed. It is a sum, like a cost.
DISCOUNT_AMOUNT = "x_DiscountAmount"
SERVICE_CODE = "x_ServiceCode"
OPERATION = "x_Operation"
#: Internal columns set only on a Savings Plan's hourly fee and unused commitment:
#: the amount before any discount, and the hours it covers. Both are sums, so a
#: daily row holds the day's amount and hours.
PLAN_AMOUNT = "x_SavingsPlanAmount"
PLAN_HOURS = "x_SavingsPlanHours"
#: Internal column holding the AWS usage type, which this table writes as ``SkuMeter``.
USAGE_TYPE = "x_UsageType"

#: Internal columns the renderer adds to every rendered table for this module.
CARRIER_FIELDS: tuple[pa.Field[Any], ...] = (
    pa.field(DISCOUNT_AMOUNT, pa.decimal128(20, 10)),
    pa.field(OPERATION, pa.string()),
    pa.field(PLAN_AMOUNT, pa.decimal128(20, 10)),
    pa.field(PLAN_HOURS, pa.decimal128(20, 10)),
    pa.field(SERVICE_CODE, pa.string()),
    pa.field(USAGE_TYPE, pa.string()),
)

#: ``ProviderName`` on every row: AWS makes each charge available for purchase,
#: AWS Marketplace listings included. AWS's export uses this spelling, not its
#: legal entity name.
_PROVIDER_NAME = "AWS"
#: ``ServiceName`` of every Savings Plan charge, by AWS's product code for them.
_SAVINGS_PLAN_PRODUCT_CODE = "ComputeSavingsPlans"
_SAVINGS_PLAN_SERVICE_NAME = "Savings Plans for AWS Compute usage"
_STRING_MAP = pa.map_(pa.string(), pa.string())
_DISCOUNT_MAP = pa.map_(pa.string(), pa.float64())


def to_aws_table(table: pa.Table, *, discount_key: str | None) -> pa.Table:
    """Convert one rendered table into AWS's FOCUS 1.2 table.

    Args:
        table: A table with the renderer's schema, :data:`CARRIER_FIELDS`
            included. Host charges must not have been split.
        discount_key: ``x_Discounts`` key of the run's discount, e.g.
            ``edp_discount``, or ``None`` when the scenario declares none.

    Returns:
        A table with exactly the pinned FOCUS 1.2 schema, in the same row order.
    """
    rows = table.num_rows
    columns: dict[str, pa.ChunkedArray[Any] | pa.Array[Any]] = {
        "ProviderName": pa.array([_PROVIDER_NAME]).take(pa.array([0] * rows, type=pa.int32())),
        "PublisherName": _publisher_names(table),
        "SkuMeter": table.column(USAGE_TYPE),
        "SkuPriceDetails": _string_maps(table.column("SkuPriceDetails")),
        "Tags": _string_maps(table.column("Tags")),
        "x_Discounts": _discount_maps(table.column(DISCOUNT_AMOUNT), discount_key),
        **_savings_plan_columns(table),
    }
    schema = focus_schema(AWS_FOCUS_VERSION)
    arrays = []
    for field in schema:
        column = columns.get(field.name)
        if column is None:
            column = table.column(field.name)
            if pa.types.is_decimal(column.type) and pa.types.is_floating(field.type):
                column = _to_double(column)
        arrays.append(column.cast(field.type))
    return pa.Table.from_arrays(arrays, schema=schema)


def _publisher_names(table: pa.Table) -> pa.ChunkedArray[Any]:
    """Return who produced each charge's service: AWS's legal entity, or the seller.

    A charge for AWS's own service is published by the entity that invoices it. A
    Marketplace charge carries the seller in ``ServiceProviderName``.
    """
    provider = table.column("ServiceProviderName")
    return cast(
        "pa.ChunkedArray[Any]",
        pc.if_else(
            pc.equal(provider, pa.scalar(_PROVIDER_NAME)),
            table.column("InvoiceIssuerName"),
            provider,
        ),
    )


def _savings_plan_columns(table: pa.Table) -> dict[str, pa.ChunkedArray[Any]]:
    """Return the columns AWS fills differently on a Savings Plan's own charges.

    The hourly fee and the unused commitment are one hour each at that hour's
    amount. A daily row adds up its hours, so its unit price is their average.
    Every other row keeps its rendered values.
    """
    hours = table.column(PLAN_HOURS)
    is_hourly = pc.is_valid(hours)

    def on_plan_rows(column: str, value: Any) -> pa.ChunkedArray[Any]:
        rendered: Any = table.column(column)
        if pa.types.is_decimal(rendered.type):
            rendered = _to_double(rendered)
        return cast("pa.ChunkedArray[Any]", pc.if_else(is_hourly, value, rendered))

    hour_count = _to_double(hours)
    listed = _to_double(table.column(PLAN_AMOUNT))
    # The fee is all billed and the unused commitment all effective, so their sum is
    # either row's amount after the discount.
    net_amount: Any = pc.add(table.column("BilledCost"), table.column("EffectiveCost"))
    contracted = _to_double(net_amount)
    list_price = pc.divide(listed, hour_count)
    contracted_price = pc.divide(contracted, hour_count)
    # ``is_in`` is false, not null, on a row without a product code.
    is_plan = pc.is_in(table.column(SERVICE_CODE), value_set=pa.array([_SAVINGS_PLAN_PRODUCT_CODE]))
    return {
        "CommitmentDiscountStatus": on_plan_rows(
            "CommitmentDiscountStatus",
            pc.coalesce(table.column("CommitmentDiscountStatus"), pa.scalar("Used")),
        ),
        "ContractedCost": on_plan_rows("ContractedCost", contracted),
        "ContractedUnitPrice": on_plan_rows("ContractedUnitPrice", contracted_price),
        "ListCost": on_plan_rows("ListCost", listed),
        "ListUnitPrice": on_plan_rows("ListUnitPrice", list_price),
        "PricingCurrencyContractedUnitPrice": on_plan_rows(
            "PricingCurrencyContractedUnitPrice", contracted_price
        ),
        "PricingCurrencyListUnitPrice": on_plan_rows("PricingCurrencyListUnitPrice", list_price),
        "PricingQuantity": on_plan_rows("PricingQuantity", hour_count),
        "PricingUnit": on_plan_rows("PricingUnit", pa.scalar("Hours")),
        "ServiceName": pc.if_else(
            is_plan, pa.scalar(_SAVINGS_PLAN_SERVICE_NAME), table.column("ServiceName")
        ),
    }


def _map_distinct(
    column: pa.ChunkedArray[Any], convert: Callable[[pa.Array[Any]], pa.Array[Any]]
) -> pa.Array[Any]:
    """Apply ``convert`` to a column's distinct values and spread the results back.

    These columns repeat a few values over many rows, so converting each value
    once keeps the conversion's cost independent of the row count.
    """
    encoded = column.combine_chunks().dictionary_encode()
    if isinstance(encoded, pa.ChunkedArray):
        encoded = encoded.unify_dictionaries().combine_chunks()
    return convert(encoded.dictionary).take(encoded.indices)


def _to_double(column: pa.ChunkedArray[Any]) -> pa.Array[Any]:
    """Convert exact decimals to the nearest double.

    Arrow's direct decimal cast is off by one unit in the last place for some
    values (``0.05005`` becomes ``0.050050000000000004``). Parsing the decimal's
    text rounds correctly, so the output reads like the price list.
    """
    return _map_distinct(column, lambda values: values.cast(pa.string()).cast(pa.float64()))


def _string_maps(column: pa.ChunkedArray[Any]) -> pa.Array[Any]:
    """Convert JSON object text into ``map<string, string>``, null where null."""

    def convert(values: pa.Array[Any]) -> pa.Array[Any]:
        return pa.array(
            [
                [(key, str(value)) for key, value in json.loads(text).items()]
                for text in cast("list[str]", values.to_pylist())
            ],
            type=_STRING_MAP,
        )

    return _map_distinct(column, convert)


def _discount_maps(column: pa.ChunkedArray[Any], key: str | None) -> pa.Array[Any]:
    """Build ``x_Discounts``: ``{key: amount}`` on discounted rows, null elsewhere."""
    if key is None or column.null_count == len(column):
        return pa.nulls(len(column), type=_DISCOUNT_MAP)
    amounts = _to_double(column).to_pylist()
    return pa.array(
        [None if amount is None else [(key, amount)] for amount in amounts], type=_DISCOUNT_MAP
    )
