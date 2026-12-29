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
from curgen.models import EC2Resource, ResourceState
from curgen.observers.cur2 import (
    CUR2Observer,
    _finish_cur2_table,
    _with_derived_product_columns,
)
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
    tmp_path: Path, *, seed: int = 42, tags: dict[str, str] | None = None, **extra: Any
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
    CUR2Observer(tmp_path, world, PricingLoader(), ledger, scenario).finalize()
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
