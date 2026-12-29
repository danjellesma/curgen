"""Focused coverage for CUR 2.0's column, identifier and manifest conventions.

The rules are driven by ``schemas/cur2_columns.json`` and applied in one
schema-driven pass when a CUR 2.0 table is assembled. These tests pin both the
declared schema conventions and the emitted Parquet, across usage, adjustment
and Marketplace rows, plus the per-period manifest contract.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import polars as pl
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from curgen.billing_interval import IntervalLedger
from curgen.billing_periods import invoice_id_for
from curgen.cur2_files import cur2_parquet_files, read_cur2_table
from curgen.director import FluxDirector
from curgen.focus_files import read_focus_table
from curgen.models import EC2Resource, ResourceState
from curgen.observers.cur2 import (
    CUR2Observer,
    _finish_cur2_table,
    _with_derived_product_columns,
)
from curgen.observers.focus import FocusObserver
from curgen.pricing import PricingLoader
from curgen.restated_bill import (
    CUR2_BUCKET_URI,
    RestatedSnapshot,
    build_manifest,
    execution_uuid,
    export_arn,
    manifest_columns,
)
from curgen.scenario import (
    AccountConfig,
    ScenarioConfig,
    load_scenario,
)
from curgen.schemas import (
    CUR2_COLUMNS_JSON,
    cur2_schema,
    focus_schema,
)
from curgen.world import WorldState

ACCOUNT = "123456789012"
PAYER = "999988887777"
REGION = "us-east-1"
JAN = datetime(2024, 1, 1, tzinfo=UTC)
FEB = datetime(2024, 2, 1, tzinfo=UTC)
T0 = datetime(2024, 1, 1)
NET_PREFIXES = ("line_item_net_", "reservation_net_", "savings_plan_net_")
BILLING_ADJUSTMENTS = (
    Path(__file__).parent.parent / "scenarios" / "teaching" / "billing_adjustments.yaml"
)
MARKETPLACE_SCENARIO = Path(__file__).parent.parent / "scenarios" / "teaching" / "marketplace.yaml"

NEVER_NULL = {
    "bill_bill_type",
    "bill_billing_entity",
    "bill_billing_period_end_date",
    "bill_billing_period_start_date",
    "bill_invoicing_entity",
    "identity_time_interval",
    "line_item_blended_cost",
    "line_item_currency_code",
    "line_item_line_item_type",
    "line_item_normalization_factor",
    "line_item_normalized_usage_amount",
    "line_item_unblended_cost",
    "line_item_usage_amount",
    "line_item_usage_end_date",
    "line_item_usage_start_date",
    "pricing_public_on_demand_cost",
    "reservation_amortized_upfront_cost_for_usage",
    "reservation_amortized_upfront_fee_for_billing_period",
    "reservation_effective_cost",
    "reservation_normalized_units_per_reservation",
    "reservation_number_of_reservations",
    "reservation_recurring_fee_for_usage",
    "reservation_total_reserved_normalized_units",
    "reservation_total_reserved_units",
    "reservation_units_per_reservation",
    "reservation_unused_amortized_upfront_fee_for_billing_period",
    "reservation_unused_normalized_unit_quantity",
    "reservation_unused_quantity",
    "reservation_unused_recurring_fee",
    "reservation_upfront_value",
    "savings_plan_amortized_upfront_commitment_for_billing_period",
    "savings_plan_recurring_commitment_for_billing_period",
    "savings_plan_savings_plan_effective_cost",
    "savings_plan_savings_plan_rate",
    "savings_plan_total_commitment_to_date",
    "savings_plan_used_commitment",
}
FIVE_BLANK_STRINGS = {
    "reservation_normalized_units_per_reservation",
    "reservation_number_of_reservations",
    "reservation_total_reserved_normalized_units",
    "reservation_total_reserved_units",
    "reservation_units_per_reservation",
}
RATE_CODE_PATTERN = re.compile(r"[A-Z0-9]{16}\.[A-Z0-9]{10}\.[A-Z0-9]{10}")
RATE_ID_PATTERN = re.compile(r"[1-9][0-9]{11}")
INVOICE_ID_PATTERN = re.compile(r"[1-9][0-9]{9}")
UUID_PATTERN = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
MANIFEST_KEYS = (
    "executionId",
    "exportArn",
    "columns",
    "dataFiles",
    "additionalOutputFiles",
    "additionalInfo",
)


def _scenario(
    seed: int = 42, *, accounts: list[AccountConfig] | None = None, **extra: Any
) -> ScenarioConfig:
    data: dict[str, Any] = {
        "company": "TestCo",
        "seed": seed,
        "simulation": {
            "start_date": T0,
            "duration_hours": 2,
            "accounts": [a.model_dump() for a in accounts]
            if accounts
            else [{"id": ACCOUNT, "name": "Production", "regions": [REGION]}],
        },
    }
    data.update(extra)
    return ScenarioConfig.model_validate(data)


def _run(
    tmp_path: Path,
    *,
    seed: int = 42,
    tags: dict[str, str] | None = None,
    focus_versions: list[str] | None = None,
    **extra: Any,
) -> Path:
    scenario = _scenario(seed, **extra)
    world = WorldState(seed=1)
    ledger = IntervalLedger()
    resource = EC2Resource(
        id="i-conv",
        account_id=ACCOUNT,
        region=REGION,
        state=ResourceState.RUNNING,
        created_at=T0,
        tags=tags or {},
        instance_type="m5.large",
        launch_time=T0,
    )
    world.add_resource(resource)
    ledger.record_change(resource, T0)
    ledger.close_all(T0 + timedelta(hours=2))
    pricing_loader = PricingLoader()
    CUR2Observer(tmp_path, world, pricing_loader, ledger, scenario).finalize()
    if focus_versions is not None:
        FocusObserver(
            tmp_path,
            world,
            pricing_loader,
            ledger,
            scenario,
            versions=focus_versions,
        ).finalize()
    return tmp_path


@pytest.fixture(scope="module")
def basic_run(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _run(tmp_path_factory.mktemp("basic"))


@pytest.fixture(scope="module")
def mixed_run(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Usage, Marketplace and credit/refund/tax rows in one run."""
    output = tmp_path_factory.mktemp("mixed")
    scenario = load_scenario(str(BILLING_ADJUSTMENTS))
    director = FluxDirector(scenario=scenario, output_dir=output)
    director.add_observer(
        CUR2Observer(
            output,
            director.world,
            director.pricing_loader,
            director.interval_ledger,
            scenario,
        )
    )
    director.add_observer(
        FocusObserver(
            output,
            director.world,
            director.pricing_loader,
            director.interval_ledger,
            scenario,
            versions=["1.5"],
        )
    )
    director.run()
    return output


@pytest.fixture(scope="module")
def marketplace_contract_run(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The Marketplace teaching listing in CUR 2.0 and FOCUS, with both sellers."""
    output = tmp_path_factory.mktemp("marketplace_contract")
    scenario = load_scenario(str(MARKETPLACE_SCENARIO))
    director = FluxDirector(scenario=scenario, output_dir=output)
    director.add_observer(
        CUR2Observer(
            output,
            director.world,
            director.pricing_loader,
            director.interval_ledger,
            scenario,
            commitment_ledger=director.commitment_ledger,
        )
    )
    director.add_observer(
        FocusObserver(
            output,
            director.world,
            director.pricing_loader,
            director.interval_ledger,
            scenario,
            commitment_ledger=director.commitment_ledger,
            versions=["1.5"],
        )
    )
    director.run()
    return output


def test_columns_are_alphabetical_lowercase_and_renamed() -> None:
    columns: list[dict[str, Any]] = json.loads(CUR2_COLUMNS_JSON.read_text(encoding="utf-8"))
    names = [column["column_name"] for column in columns]
    assert len(names) == 131
    assert names == sorted(names)
    assert all(name == name.lower() for name in names)
    assert "product_instancesku" in names
    assert "product_instanceSKU" not in names
    assert cur2_schema().names == names


def test_never_null_columns_match_the_pinned_schema() -> None:
    columns = json.loads(CUR2_COLUMNS_JSON.read_text(encoding="utf-8"))
    declared = {c["column_name"] for c in columns if not c["nullable"]}
    assert declared == NEVER_NULL
    schema = cur2_schema()
    for name in NEVER_NULL:
        assert schema.field(name).nullable is False
    assert {
        name for name in NEVER_NULL if pa.types.is_string(schema.field(name).type)
    } - FIVE_BLANK_STRINGS


def test_cur2_timestamps_are_naive_utc_and_focus_keeps_utc_tz() -> None:
    cur2 = cur2_schema()
    timestamps = [field for field in cur2 if pa.types.is_timestamp(field.type)]
    assert [field.name for field in timestamps] == [
        "bill_billing_period_end_date",
        "bill_billing_period_start_date",
        "line_item_usage_end_date",
        "line_item_usage_start_date",
    ]
    for field in timestamps:
        assert field.type == pa.timestamp("us")
        assert field.type.tz is None

    for version in ("1.2", "1.4", "1.5"):
        focus = focus_schema(version)
        for field in focus:
            if pa.types.is_timestamp(field.type):
                assert field.type.tz == "UTC", (version, field.name)


def test_finish_step_applies_nullability_string_and_map_conventions() -> None:
    schema = cur2_schema()
    rows = 2
    data: dict[str, pa.Array[Any]] = {}
    for field in schema:
        if pa.types.is_timestamp(field.type):
            data[field.name] = pa.array([T0, T0 + timedelta(hours=1)], type=field.type)
        elif pa.types.is_map(field.type):
            data[field.name] = pa.nulls(rows, type=field.type)
        elif field.nullable and pa.types.is_string(field.type):
            data[field.name] = pa.array(["", None], type=field.type)
        else:
            # Non-nullable values start null, as a renderer could leave them.
            data[field.name] = pa.nulls(rows, type=field.type)
    table = _finish_cur2_table(pa.Table.from_pydict(data, schema=schema))

    for field in schema:
        column = table.column(field.name)
        if pa.types.is_map(field.type):
            assert column.null_count == 0
            assert column.to_pylist() == [[], []]
        elif pa.types.is_timestamp(field.type):
            assert column.to_pylist() == [T0, T0 + timedelta(hours=1)]
            assert field.nullable is False
        elif not field.nullable:
            assert column.null_count == 0
            if pa.types.is_string(field.type):
                assert column.to_pylist() == ["", ""]
            elif pa.types.is_floating(field.type) or pa.types.is_integer(field.type):
                assert column.to_pylist() == [0.0, 0.0]
        elif pa.types.is_string(field.type):
            assert column.to_pylist() == [None, None]


def test_finish_step_does_not_copy_columns_that_need_no_change() -> None:
    """A copy of every column would hold each rendered chunk in memory twice."""
    schema = cur2_schema()
    values = {"string": "x", "double": 1.0, "timestamp[us]": T0}
    data = {
        field.name: pa.array(
            [[("k", values[str(field.type.item_type)])]]
            if pa.types.is_map(field.type)
            else [values[str(field.type)]],
            type=field.type,
        )
        for field in schema
    }
    table = pa.Table.from_pydict(data, schema=schema)
    finished = _finish_cur2_table(table)

    def addresses(source: pa.Table, name: str) -> list[int | None]:
        return [b.address if b else None for b in source.column(name).chunk(0).buffers()]

    copied = [name for name in schema.names if addresses(finished, name) != addresses(table, name)]
    assert not copied


def test_emitted_table_follows_schema_conventions(basic_run: Path) -> None:
    table = read_cur2_table(basic_run)
    schema = cur2_schema()
    assert table.schema.equals(schema, check_metadata=False)
    for field in schema:
        column = table.column(field.name)
        if pa.types.is_map(field.type) or not field.nullable:
            assert column.null_count == 0, field.name
        elif pa.types.is_string(field.type):
            assert all(value != "" for value in column.to_pylist()), field.name

    row = table.to_pylist()[0]
    assert row["reservation_effective_cost"] == 0.0
    assert row["reservation_unused_normalized_unit_quantity"] == 0.0
    for name in FIVE_BLANK_STRINGS:
        assert row[name] == ""
    for name in ("product_instancesku", "product_pricing_unit"):
        assert table.column(name).null_count == table.num_rows
    assert row["cost_category"] == []
    assert row["discount"] == []
    assert row["resource_tags"] == []
    assert row["tags"] == []
    assert row["line_item_usage_start_date"] == T0
    assert row["line_item_usage_end_date"] == T0 + timedelta(hours=1)
    assert row["bill_billing_period_start_date"] == T0
    assert row["bill_billing_period_end_date"] == datetime(2024, 2, 1)

    (parquet_path,) = cur2_parquet_files(basic_run)
    parquet_schema = pq.ParquetFile(parquet_path).schema_arrow
    for name in NEVER_NULL:
        assert parquet_schema.field(name).nullable is False, name


def test_identifier_columns_have_the_documented_shapes(basic_run: Path) -> None:
    table = read_cur2_table(basic_run)
    for row in table.to_pylist():
        code = row["pricing_rate_code"]
        assert RATE_CODE_PATTERN.fullmatch(code)
        assert code.startswith(row["product_sku"] + ".")
        assert code.split(".")[1] == "JRTCKXETXF"
        assert RATE_ID_PATTERN.fullmatch(row["pricing_rate_id"])
        assert INVOICE_ID_PATTERN.fullmatch(row["bill_invoice_id"])
        assert row["bill_invoice_id"] == invoice_id_for(42, JAN)
        assert row["bill_invoicing_entity"] == "Amazon Web Services, Inc."


def test_offer_term_codes_and_rate_ids_stay_separate_and_stable() -> None:
    frame = pl.DataFrame(
        {
            "resource_id": ["i-1", "i-2", "i-3"],
            "product_code": ["AmazonEC2"] * 3,
            "usage_type": [
                "BoxUsage:m5.large",
                "BoxUsage:m5.large",
                "SpotUsage:m5.large",
            ],
            "operation": ["RunInstances", "RunInstances", "RunInstances:SV001"],
            "region": [REGION] * 3,
            "instance_type": ["m5.large"] * 3,
            "volume_type": [""] * 3,
            "billing_mode": [""] * 3,
            "lb_type": [""] * 3,
            "memory_size": [""] * 3,
            "operating_system": ["Linux"] * 3,
            "tenancy": ["Shared"] * 3,
            "multi_az": [False] * 3,
            "pricing_unit": ["Hrs"] * 3,
            "pricing_term": ["OnDemand", "Reserved", "Spot"],
        }
    )
    rates = pa.array(["0.0960000000", "0.0960000000", "0.0340000000"])
    first = _with_derived_product_columns(frame, rates)
    second = _with_derived_product_columns(frame, rates)
    assert first["pricing_rate_code"].to_list() == second["pricing_rate_code"].to_list()
    assert first["pricing_rate_id"].to_list() == second["pricing_rate_id"].to_list()

    codes = first["pricing_rate_code"].to_list()
    ids = first["pricing_rate_id"].to_list()
    skus = first["product_sku"].to_list()
    for code, rate_id, sku in zip(codes, ids, skus, strict=True):
        assert RATE_CODE_PATTERN.fullmatch(code)
        assert RATE_ID_PATTERN.fullmatch(rate_id)
        assert code.startswith(sku + ".")

    on_demand, reserved, spot = (code.split(".") for code in codes)
    assert on_demand[1] == "JRTCKXETXF"
    assert reserved[1] != on_demand[1]
    assert spot[1] not in {on_demand[1], reserved[1]}
    # Same SKU, rate and unit: same rate hash and same rate ID, different offer term.
    assert on_demand[0] == reserved[0] == skus[0]
    assert on_demand[2] == reserved[2]
    assert ids[0] == ids[1]
    assert skus[2] != skus[0]
    assert ids[2] != ids[0]


def test_net_columns_are_null_without_a_discount_and_scaled_with_one(
    basic_run: Path, tmp_path: Path
) -> None:
    plain = read_cur2_table(basic_run)
    for name in cur2_schema().names:
        if name.startswith(NET_PREFIXES):
            assert plain.column(name).null_count == plain.num_rows, name

    discounted_run = _run(tmp_path, discount={"type": "edp", "percent": 10}, tags={"team": "a"})
    discounted = read_cur2_table(discounted_run).to_pylist()
    usage = [row for row in discounted if row["line_item_line_item_type"] == "Usage"]
    discount_rows = [row for row in discounted if row["line_item_line_item_type"] == "EdpDiscount"]
    assert usage and discount_rows
    for row in usage:
        assert row["line_item_net_unblended_cost"] == pytest.approx(
            row["line_item_unblended_cost"] * 0.9
        )
        assert row["line_item_net_unblended_rate"] == (
            f"{float(row['line_item_unblended_rate']) * 0.9:.10f}"
        )
    for row in discount_rows:
        assert row["line_item_net_unblended_cost"] == 0.0
        assert row["line_item_net_unblended_rate"] is None


def test_invoice_id_is_digits_only_and_matches_focus(basic_run: Path, mixed_run: Path) -> None:
    assert INVOICE_ID_PATTERN.fullmatch(invoice_id_for(42, JAN))
    assert invoice_id_for(42, JAN) == invoice_id_for(42, T0)
    assert invoice_id_for(42, JAN) != invoice_id_for(42, FEB)
    assert invoice_id_for(42, JAN) != invoice_id_for(43, JAN)

    for run_dir in (basic_run, mixed_run):
        table = read_cur2_table(run_dir)
        assert set(table.column("bill_invoicing_entity").to_pylist()) == {
            "Amazon Web Services, Inc."
        }
        for value in set(table.column("bill_invoice_id").to_pylist()):
            assert INVOICE_ID_PATTERN.fullmatch(value)


def test_mixed_row_builders_keep_the_column_conventions(mixed_run: Path) -> None:
    table = read_cur2_table(mixed_run)
    rows = table.to_pylist()
    assert {"Usage", "Credit", "Refund", "Tax"} <= {row["line_item_line_item_type"] for row in rows}
    assert all(row["bill_invoicing_entity"] == "Amazon Web Services, Inc." for row in rows)
    for row in rows:
        if row["pricing_rate_code"] is not None:
            assert RATE_CODE_PATTERN.fullmatch(row["pricing_rate_code"])
            assert row["pricing_rate_code"].startswith(row["product_sku"] + ".")
        if row["pricing_rate_id"] is not None:
            assert RATE_ID_PATTERN.fullmatch(row["pricing_rate_id"])
        assert row["product_instancesku"] is None
        assert row["product_pricing_unit"] is None
        assert row["cost_category"] == []
    for name in cur2_schema().names:
        if name.startswith(NET_PREFIXES):
            assert table.column(name).null_count == table.num_rows, name


def test_tax_rows_span_the_calendar_period_and_blank_pricing_and_product(
    mixed_run: Path,
) -> None:
    """Tax rows cover the whole calendar month and carry no rate or product detail."""
    rows = [
        row
        for row in read_cur2_table(mixed_run).to_pylist()
        if row["line_item_line_item_type"] == "Tax"
    ]
    assert rows
    schema = cur2_schema()
    flat_product_columns = [field.name for field in schema if field.name.startswith("product_")]
    assert "product_servicecode" in flat_product_columns
    for row in rows:
        period_start = row["bill_billing_period_start_date"]
        period_end = row["bill_billing_period_end_date"]
        assert row["line_item_usage_start_date"] == period_start
        assert row["line_item_usage_end_date"] == period_end
        assert row["line_item_usage_amount"] == 1.0
        assert row["line_item_availability_zone"] is None
        for name in (
            "line_item_unblended_rate",
            "line_item_blended_rate",
            "line_item_net_unblended_rate",
        ):
            assert row[name] is None, name
        for field in schema:
            if field.name.startswith("pricing_") and pa.types.is_string(field.type):
                assert row[field.name] is None, field.name
        for name in flat_product_columns:
            assert row[name] is None, name
        assert [key for key, _ in row["product"]] == ["product_name"]
        assert row["product"][0][1]
        assert row["line_item_line_item_description"] == (
            f"Tax for product code {row['line_item_product_code']}"
        )


def test_multiple_tax_entries_keep_separate_rows_and_identities(tmp_path: Path) -> None:
    """Several tax entries on one key each get a row, told apart by tax type."""
    output = _run(
        tmp_path,
        tax=[
            {"tax_type": "StateTax", "rate": "0.05"},
            {"tax_type": "CountyTax", "rate": "0.025"},
        ],
    )
    rows = [
        row
        for row in read_cur2_table(output).to_pylist()
        if row["line_item_line_item_type"] == "Tax"
    ]
    assert len(rows) == 2
    assert {(row["line_item_tax_type"], row["line_item_product_code"]) for row in rows} == {
        ("StateTax", "AmazonEC2"),
        ("CountyTax", "AmazonEC2"),
    }
    assert len({row["identity_line_item_id"] for row in rows}) == 2
    assert len({row["identity_time_interval"] for row in rows}) == 1


def test_credit_rows_have_zero_usage_and_keep_the_negative_text_rate(
    mixed_run: Path,
) -> None:
    """Credits keep their clipped interval and negative rate text, with blank identifiers."""
    rows = [
        row
        for row in read_cur2_table(mixed_run).to_pylist()
        if row["line_item_line_item_type"] == "Credit"
    ]
    assert rows
    for row in rows:
        assert row["line_item_usage_amount"] == 0.0
        amount = row["line_item_unblended_cost"]
        assert row["line_item_unblended_rate"] == f"{amount:.10f}"
        assert row["line_item_blended_rate"] == row["line_item_unblended_rate"]
        assert row["line_item_resource_id"] is None
        assert row["pricing_rate_code"] is None
        assert row["pricing_rate_id"] is None
        assert row["pricing_public_on_demand_rate"] is None
        assert row["pricing_term"] == "OnDemand"
    assert {
        (row["line_item_usage_start_date"], row["line_item_usage_end_date"]) for row in rows
    } == {
        (datetime(2024, 1, 30, 6), datetime(2024, 2, 1)),
        (datetime(2024, 2, 1), datetime(2024, 2, 3, 6)),
    }


def test_refund_rows_span_the_calendar_period_and_blank_their_rates(
    mixed_run: Path,
) -> None:
    """A refund bills no rate and covers the whole calendar month it falls in."""
    rows = [
        row
        for row in read_cur2_table(mixed_run).to_pylist()
        if row["line_item_line_item_type"] == "Refund"
    ]
    (row,) = rows
    assert (row["line_item_usage_start_date"], row["line_item_usage_end_date"]) == (
        datetime(2024, 1, 1),
        datetime(2024, 2, 1),
    )
    assert row["line_item_usage_amount"] == 0.0
    for name in (
        "line_item_unblended_rate",
        "line_item_blended_rate",
        "line_item_net_unblended_rate",
    ):
        assert row[name] is None, name
    assert row["line_item_resource_id"] is None
    assert row["pricing_rate_code"] is None
    assert row["pricing_public_on_demand_rate"] is None
    assert row["pricing_term"] == "OnDemand"
    assert row["bill_bill_type"] == "Refund"


def test_refund_resource_stays_in_focus_but_not_on_the_cur_row(tmp_path: Path) -> None:
    """The declared refund resource is validated and kept for FOCUS, not written to CUR."""
    output = _run(
        tmp_path,
        focus_versions=["1.5"],
        refunds=[
            {
                "name": "resource-refund",
                "amount": "0.40",
                "date": "2024-01-01",
                "account_id": ACCOUNT,
                "product_code": "AmazonEC2",
                "resource_id": "i-conv",
            }
        ],
    )
    cur = [
        row
        for row in read_cur2_table(output).to_pylist()
        if row["line_item_line_item_type"] == "Refund"
    ]
    (refund,) = cur
    assert refund["line_item_resource_id"] is None
    focus = [
        row for row in read_focus_table(output).to_pylist() if row["ChargeCategory"] == "Adjustment"
    ]
    (focus_refund,) = focus
    assert focus_refund["ResourceId"] == "i-conv"


def test_support_row_spans_the_calendar_month_and_blanks_operation(tmp_path: Path) -> None:
    """Support bills the whole calendar month and leaves both operation columns blank."""
    output = _run(tmp_path, support={"plan": "developer"})
    rows = [
        row
        for row in read_cur2_table(output).to_pylist()
        if str(row["line_item_product_code"]).startswith("AWSSupport")
    ]
    (row,) = rows
    assert row["line_item_usage_start_date"] == datetime(2024, 1, 1)
    assert row["line_item_usage_end_date"] == datetime(2024, 1, 31, 23, 59, 59)
    assert row["line_item_operation"] is None
    assert row["product_operation"] is None
    assert row["line_item_unblended_cost"] == 29.0


def test_marketplace_monthly_fee_follows_purchase_conventions(
    marketplace_contract_run: Path,
) -> None:
    """Monthly Marketplace fees are flat purchases; hourly usage rows are unchanged."""
    rows = [
        row
        for row in read_cur2_table(marketplace_contract_run).to_pylist()
        if row["bill_billing_entity"] == "AWS Marketplace"
    ]
    fees = [
        row
        for row in rows
        if row["line_item_line_item_type"] == "Fee"
        and row["line_item_usage_type"] == "MP:MonthlySubscription"
    ]
    usages = [row for row in rows if row["line_item_line_item_type"] == "Usage"]
    assert len(fees) == 2
    assert usages
    assert [
        (row["line_item_usage_start_date"], row["line_item_usage_end_date"]) for row in fees
    ] == [
        (datetime(2024, 1, 30, 12), datetime(2024, 2, 1)),
        (datetime(2024, 2, 1), datetime(2024, 3, 1)),
    ]
    for row in fees:
        assert row["line_item_unblended_cost"] == 1200.0
        assert row["bill_bill_type"] == "Purchase"
        assert row["line_item_usage_amount"] == 0.0
        assert row["pricing_unit"] == "Months"
        assert row["pricing_term"] == "OnDemand"
        for name in (
            "line_item_unblended_rate",
            "line_item_blended_rate",
            "line_item_net_unblended_rate",
            "pricing_public_on_demand_rate",
        ):
            assert row[name] is None, name
        assert row["pricing_public_on_demand_cost"] == 0.0
        assert row["pricing_rate_code"] is None
        for name in (
            "product_region_code",
            "product_location",
            "product_location_type",
            "product_servicecode",
            "product_usagetype",
            "product_product_family",
            "product_instance_family",
        ):
            assert row[name] is None, name
        assert [key for key, _ in row["product"]] == ["product_name"]
    for row in usages:
        assert row["bill_bill_type"] == "Anniversary"
        assert row["pricing_unit"] == "Hrs"
        assert row["line_item_usage_amount"] == 1.0
        assert row["line_item_unblended_rate"] is not None
        assert row["pricing_term"] == "OnDemand"
        assert row["product_servicecode"] == row["line_item_product_code"]
        assert row["product_region_code"] == REGION
        assert set(dict(row["product"])) == {"product_name", "region"}


def test_invoice_id_combinations_are_distinct_and_stable() -> None:
    """An invoice is identified by period, bill type, billing entity and seller."""
    plain = invoice_id_for(42, JAN)
    assert invoice_id_for(42, JAN, "Anniversary", "AWS", None) == plain
    variants = {
        plain,
        invoice_id_for(42, JAN, bill_type="Refund"),
        invoice_id_for(42, JAN, billing_entity="AWS Marketplace", seller="Seller A"),
        invoice_id_for(42, JAN, billing_entity="AWS Marketplace", seller="Seller B"),
        invoice_id_for(
            42, JAN, bill_type="Purchase", billing_entity="AWS Marketplace", seller="Seller A"
        ),
    }
    assert len(variants) == 5
    for value in variants:
        assert INVOICE_ID_PATTERN.fullmatch(value)
    assert invoice_id_for(42, JAN, bill_type="Refund") == invoice_id_for(
        42, JAN, "Refund", "AWS", None
    )
    assert invoice_id_for(42, JAN, bill_type="Refund") != invoice_id_for(
        42, FEB, bill_type="Refund"
    )


def test_cur_and_focus_use_the_same_per_invoice_ids(mixed_run: Path) -> None:
    """Refund, Marketplace and Marketplace tax invoices match across CUR and FOCUS."""
    cur = read_cur2_table(mixed_run).to_pylist()
    for row in cur:
        period_start = (
            datetime(2024, 1, 1)
            if row["bill_billing_period_start_date"] == datetime(2024, 1, 1)
            else datetime(2024, 2, 1)
        )
        entity = row["bill_billing_entity"]
        seller = row["line_item_legal_entity"] if entity == "AWS Marketplace" else None
        assert row["bill_invoice_id"] == invoice_id_for(
            42,
            period_start,
            bill_type=row["bill_bill_type"],
            billing_entity=entity,
            seller=seller,
        )
    focus = read_focus_table(mixed_run).to_pylist()
    for row in focus:
        if row["ChargeCategory"] not in {"Credit", "Adjustment", "Tax"}:
            continue
        period_start = (
            datetime(2024, 1, 1)
            if row["BillingPeriodStart"].replace(tzinfo=None) == datetime(2024, 1, 1)
            else datetime(2024, 2, 1)
        )
        seller = row["ServiceProviderName"] if row["ServiceProviderName"] != "AWS" else None
        assert row["InvoiceId"] == invoice_id_for(
            42,
            period_start,
            bill_type="Refund" if row["ChargeCategory"] == "Adjustment" else "Anniversary",
            billing_entity="AWS Marketplace" if seller else "AWS",
            seller=seller,
        )
    details = [row["InvoiceDetailId"] for row in focus]
    assert len(details) == len(set(details))


def test_marketplace_invoice_ids_match_between_cur_and_focus(
    marketplace_contract_run: Path,
) -> None:
    """Marketplace usage, monthly fees and their FOCUS rows share their invoice IDs."""
    cur = read_cur2_table(marketplace_contract_run).to_pylist()
    for row in cur:
        if row["bill_billing_entity"] != "AWS Marketplace":
            continue
        period_start = (
            datetime(2024, 1, 1)
            if row["bill_billing_period_start_date"] == datetime(2024, 1, 1)
            else datetime(2024, 2, 1)
        )
        assert row["bill_invoice_id"] == invoice_id_for(
            42,
            period_start,
            bill_type=row["bill_bill_type"],
            billing_entity="AWS Marketplace",
            seller=row["line_item_legal_entity"],
        )
    cur_marketplace_invoices = {
        row["bill_invoice_id"] for row in cur if row["bill_billing_entity"] == "AWS Marketplace"
    }
    focus = read_focus_table(marketplace_contract_run).to_pylist()
    focus_marketplace = [row for row in focus if row["ServiceProviderName"] != "AWS"]
    assert focus_marketplace
    for row in focus_marketplace:
        period_start = (
            datetime(2024, 1, 1)
            if row["BillingPeriodStart"].replace(tzinfo=None) == datetime(2024, 1, 1)
            else datetime(2024, 2, 1)
        )
        bill_type = "Purchase" if row["ChargeCategory"] == "Purchase" else "Anniversary"
        assert row["InvoiceId"] == invoice_id_for(
            42,
            period_start,
            bill_type=bill_type,
            billing_entity="AWS Marketplace",
            seller=row["ServiceProviderName"],
        )
        assert row["InvoiceId"] in cur_marketplace_invoices
    details = [row["InvoiceDetailId"] for row in focus]
    assert len(details) == len(set(details))


def _split_scenario(*, discount: dict[str, Any] | None = None) -> ScenarioConfig:
    data: dict[str, Any] = {
        "scenario_name": "Split conventions",
        "version": "1.0",
        "company": "Split Co",
        "seed": 7,
        "simulation": {
            "start_date": "2026-01-05T00:00:00",
            "duration_hours": 2,
            "accounts": [{"id": ACCOUNT, "name": "split", "regions": [REGION]}],
        },
        "output": {"split_cost_allocation": True},
        "baseline": {
            "resources": [
                {
                    "service": "ec2",
                    "account_id": ACCOUNT,
                    "count": 1,
                    "instance_type": "m5.xlarge",
                    "age_days": 30,
                    "tags": {"team": "platform", "ecs-cluster": "conv"},
                }
            ]
        },
        "scripted_events": [
            {
                "hour": 0,
                "action": "create_ecs_clusters",
                "account_id": ACCOUNT,
                "count": 1,
                "cluster_name": "conv",
                "tags": {"team": "platform"},
            },
            {
                "hour": 0,
                "action": "create_ecs_services",
                "account_id": ACCOUNT,
                "count": 1,
                "cluster_name": "conv",
                "service_name": "web",
                "launch_type": "EC2",
                "desired_size": 2,
                "cpu": "256",
                "memory": "512",
                "tags": {"team": "platform"},
            },
        ],
    }
    if discount is not None:
        data["discount"] = discount
    return ScenarioConfig.model_validate(data)


def test_split_net_columns_are_null_without_a_discount_and_filled_with_one(
    tmp_path: Path,
) -> None:
    """Both split net columns follow the general net-column rule."""
    plain_out = tmp_path / "plain"
    plain_out.mkdir()
    plain_scenario = _split_scenario()
    plain_director = FluxDirector(scenario=plain_scenario, output_dir=plain_out)
    plain_director.add_observer(
        CUR2Observer(
            plain_out,
            plain_director.world,
            plain_director.pricing_loader,
            plain_director.interval_ledger,
            plain_scenario,
        )
    )
    plain_director.run()
    plain = read_cur2_table(plain_out)
    split_parents = plain.column("split_line_item_parent_resource_id").to_pylist()
    assert any(split_parents)
    for name in (
        "split_line_item_net_split_cost",
        "split_line_item_net_unused_cost",
    ):
        assert plain.column(name).null_count == plain.num_rows, name
    discounted_out = tmp_path / "discounted"
    discounted_out.mkdir()
    discounted_scenario = _split_scenario(discount={"type": "edp", "percent": 10})
    discounted_director = FluxDirector(scenario=discounted_scenario, output_dir=discounted_out)
    discounted_director.add_observer(
        CUR2Observer(
            discounted_out,
            discounted_director.world,
            discounted_director.pricing_loader,
            discounted_director.interval_ledger,
            discounted_scenario,
        )
    )
    discounted_director.run()
    discounted = read_cur2_table(discounted_out)
    discounted_parents = discounted.column("split_line_item_parent_resource_id").to_pylist()
    for name in (
        "split_line_item_net_split_cost",
        "split_line_item_net_unused_cost",
    ):
        values = discounted.column(name).to_pylist()
        assert any(
            value is not None
            for value, parent in zip(values, discounted_parents, strict=True)
            if parent
        ), name


def test_manifest_contract_and_determinism(tmp_path: Path) -> None:
    first = _run(tmp_path / "first")
    second = _run(tmp_path / "second")
    other_seed = _run(tmp_path / "other", seed=43)

    manifest_path = (
        first / "cur2" / "metadata" / "BILLING_PERIOD=2024-01" / "curgen-cur2-Manifest.json"
    )
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert list(manifest) == list(MANIFEST_KEYS)
    assert set(manifest) == set(MANIFEST_KEYS)
    assert UUID_PATTERN.fullmatch(manifest["executionId"])
    assert manifest["executionId"] == execution_uuid(42, JAN)
    assert manifest["exportArn"] == export_arn(42, ACCOUNT)
    assert manifest["exportArn"].startswith(
        f"arn:aws:bcm-data-exports:us-east-1:{ACCOUNT}:export/curgen-cur2-"
    )
    assert manifest["additionalOutputFiles"] == []
    table = read_cur2_table(first)
    assert manifest["additionalInfo"] == {"rowCount": table.num_rows}
    assert "billingPeriod" not in manifest
    assert [c["name"] for c in manifest["columns"]] == cur2_schema().names
    assert {c["type"] for c in manifest["columns"]} <= {
        "string",
        "double",
        "timestamp",
        "map",
    }
    assert manifest["columns"] == manifest_columns(cur2_schema())
    (uri,) = manifest["dataFiles"]
    assert uri.startswith(f"{CUR2_BUCKET_URI}/")
    relative_after_export = uri.split("curgen-cur2/", 1)[1]
    assert (first / "cur2" / relative_after_export).is_file()
    assert relative_after_export == "data/BILLING_PERIOD=2024-01/curgen-cur2-00001.zstd.parquet"
    assert cur2_parquet_files(first) == [first / "cur2" / relative_after_export]

    second_manifest = json.loads(
        (
            second / "cur2" / "metadata" / "BILLING_PERIOD=2024-01" / "curgen-cur2-Manifest.json"
        ).read_text(encoding="utf-8")
    )
    assert second_manifest == manifest
    other_manifest = json.loads(
        (
            other_seed
            / "cur2"
            / "metadata"
            / "BILLING_PERIOD=2024-01"
            / "curgen-cur2-Manifest.json"
        ).read_text(encoding="utf-8")
    )
    assert other_manifest["executionId"] != manifest["executionId"]
    assert other_manifest["exportArn"] != manifest["exportArn"]


def test_manifest_export_arn_uses_the_first_declared_accounts_payer(tmp_path: Path) -> None:
    accounts = [
        AccountConfig(
            id="111122223333",
            name="Member",
            payer_account_id=PAYER,
            regions=[REGION],
        ),
        AccountConfig(id=PAYER, name="Management", regions=[REGION]),
    ]
    scenario = _scenario(42, accounts=accounts)
    world = WorldState(seed=1)
    ledger = IntervalLedger()
    CUR2Observer(tmp_path, world, PricingLoader(), ledger, scenario).finalize()
    manifest = json.loads(
        (
            tmp_path / "cur2" / "metadata" / "BILLING_PERIOD=2024-01" / "curgen-cur2-Manifest.json"
        ).read_text(encoding="utf-8")
    )
    assert manifest["exportArn"].startswith(
        f"arn:aws:bcm-data-exports:us-east-1:{PAYER}:export/curgen-cur2-"
    )
    export_uuid = manifest["exportArn"].rsplit("/", 1)[1].removeprefix("curgen-cur2-")
    assert UUID_PATTERN.fullmatch(export_uuid)


def test_restated_manifest_uses_the_same_keys_plus_snapshot_fields() -> None:
    snapshot = RestatedSnapshot(
        index=2,
        time=datetime(2024, 2, 1, tzinfo=UTC),
        final=True,
        invoiced=True,
        execution_id="abcd1234",
    )
    data_file = (
        "data/BILLING_PERIOD=2024-01/20240201T000000Z-abcd1234/curgen-cur2-00001.zstd.parquet"
    )
    manifest = build_manifest(
        (JAN, FEB),
        cur2_schema(),
        snapshot,
        [data_file],
        row_count=5,
        seed=42,
        payer_account_id=ACCOUNT,
    )
    assert list(manifest) == [
        *MANIFEST_KEYS,
        "snapshotTime",
        "final",
        "invoiced",
    ]
    assert UUID_PATTERN.fullmatch(manifest["executionId"])
    assert manifest["executionId"] == execution_uuid(42, JAN, snapshot_index=2)
    assert manifest["exportArn"] == export_arn(42, ACCOUNT)
    assert manifest["dataFiles"] == [f"{CUR2_BUCKET_URI}/{data_file}"]
    assert manifest["additionalOutputFiles"] == []
    assert manifest["additionalInfo"] == {"rowCount": 5}
    assert manifest["snapshotTime"] == "2024-02-01T00:00:00Z"
    assert manifest["final"] is True
    assert manifest["invoiced"] is True
    assert "billingPeriod" not in manifest
