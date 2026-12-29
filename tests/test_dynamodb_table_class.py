"""DynamoDB Standard-IA tables: their usage types, rates and products in every output."""

from __future__ import annotations

import json
from collections import defaultdict
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from curgen.pricing import PricingLoader
from curgen.usage_types import regional
from tests.bill_run_helpers import (
    BillRun,
    assert_deltas_add_up,
    assert_outputs_agree,
    run_bill,
    teaching_scenario,
)
from tests.service_helpers import assert_line_items

ACCOUNT = "100000000000"
MILLION = 1_000_000
BUNDLED: dict[str, Any] = json.loads(
    (Path(__file__).parent.parent / "pricing" / "aws_pricing.json").read_text()
)
REGIONS = sorted(BUNDLED["services"]["dynamodb"])

#: AWS's published us-east-1 Standard-IA rates, one row per usage type.
PROVISIONED = {
    "IA-ReadCapacityUnit-Hrs": 0.00016,
    "IA-WriteCapacityUnit-Hrs": 0.00081,
    "IA-TimedStorage-ByteHrs": 0.10,
}
ON_DEMAND = {
    "IA-ReadRequestUnits": 0.155 / MILLION,
    "IA-WriteRequestUnits": 0.78 / MILLION,
    "IA-TimedStorage-ByteHrs": 0.10,
}
STORAGE_PRODUCT = ("Database Storage", None, "Amazon DynamoDB - Indexed DataStore - IA")
PRODUCTS = {
    "IA-ReadCapacityUnit-Hrs": ("Provisioned IOPS", "DDB-ReadUnitsIA", None),
    "IA-WriteCapacityUnit-Hrs": ("Provisioned IOPS", "DDB-WriteUnitsIA", None),
    "IA-ReadRequestUnits": ("Amazon DynamoDB PayPerRequest Throughput", "DDB-ReadUnitsIA", None),
    "IA-WriteRequestUnits": ("Amazon DynamoDB PayPerRequest Throughput", "DDB-WriteUnitsIA", None),
    "IA-TimedStorage-ByteHrs": STORAGE_PRODUCT,
}


def config(*tables: dict[str, Any], region: str = "us-east-1", **blocks: Any) -> dict[str, Any]:
    """A 24-hour run of ``tables`` with demand off."""
    return {
        "scenario_name": "table classes",
        "version": "1.0",
        "company": "Test Corp",
        "seed": 42,
        "simulation": {
            "start_date": "2024-01-01T00:00:00",
            "duration_hours": 24,
            "accounts": [{"id": ACCOUNT, "name": "Payer", "regions": [region]}],
        },
        "demand": {"enabled": False},
        "baseline": {
            "resources": [
                {
                    "service": "dynamodb",
                    "billing_mode": "PROVISIONED",
                    "table_class": "STANDARD_IA",
                    "read_capacity_units": 100,
                    "write_capacity_units": 100,
                    "storage_gb": 100,
                    **table,
                }
                for table in tables
            ]
        },
        **blocks,
    }


@pytest.mark.parametrize("region", REGIONS)
def test_every_region_has_its_own_ia_rates(region: str) -> None:
    """No region falls back, and each line item has the rate the snapshot publishes."""
    loader = PricingLoader()
    rate = BUNDLED["services"]["dynamodb"][region]["standard_ia"]
    storage = (
        regional("IA-TimedStorage-ByteHrs", region),
        "GB-Mo",
        20 / 730,
        rate["storage"]["gb_month_price"],
    )
    assert_line_items(
        loader.price_dynamodb("PROVISIONED", 100, 50, 20.0, region, "STANDARD_IA"),
        [
            (
                regional("IA-ReadCapacityUnit-Hrs", region),
                "ReadCapacityUnit-Hrs",
                100,
                rate["provisioned"]["read_capacity_unit_per_hour"],
            ),
            (
                regional("IA-WriteCapacityUnit-Hrs", region),
                "WriteCapacityUnit-Hrs",
                50,
                rate["provisioned"]["write_capacity_unit_per_hour"],
            ),
            storage,
        ],
    )
    assert_line_items(
        loader.price_dynamodb("PAY_PER_REQUEST", MILLION, 2 * MILLION, 20.0, region, "STANDARD_IA"),
        [
            (
                regional("IA-ReadRequestUnits", region),
                "ReadRequestUnits",
                MILLION,
                rate["on_demand"]["read_request_per_million"] / MILLION,
            ),
            (
                regional("IA-WriteRequestUnits", region),
                "WriteRequestUnits",
                2 * MILLION,
                rate["on_demand"]["write_request_per_million"] / MILLION,
            ),
            storage,
        ],
    )
    assert loader.fallbacks == []


@pytest.mark.parametrize("billing_mode", ["PROVISIONED", "PAY_PER_REQUEST"])
def test_only_the_usage_type_and_rate_differ_from_standard(billing_mode: str) -> None:
    loader = PricingLoader()
    standard = loader.price_dynamodb(billing_mode, 10, 20, 30.0)
    infrequent = loader.price_dynamodb(billing_mode, 10, 20, 30.0, table_class="STANDARD_IA")
    assert [f"IA-{item.usage_type}" for item in standard] == [i.usage_type for i in infrequent]
    for a, b in zip(standard, infrequent, strict=True):
        assert (a.operation, a.unit, a.quantity, a.meter) == (
            b.operation,
            b.unit,
            b.quantity,
            b.meter,
        )
        assert a.rate != b.rate


@pytest.mark.parametrize("billing_mode", ["PROVISIONED", "PAY_PER_REQUEST"])
def test_a_missing_ia_rate_falls_back_to_us_east_1_and_is_recorded(billing_mode: str) -> None:
    loader = PricingLoader()
    published = loader.price_dynamodb(billing_mode, 1, 1, 1.0, "us-east-1", "STANDARD_IA")
    del loader.pricing_data["services"]["dynamodb"]["us-west-2"]["standard_ia"]
    items = loader.price_dynamodb(billing_mode, 1, 1, 1.0, "us-west-2", "STANDARD_IA")
    assert [item.rate for item in items] == [item.rate for item in published]
    assert len(loader.fallbacks) == 3
    assert all(path.startswith("standard_ia.") for _service, _region, path in loader.fallbacks)


def test_an_invalid_ia_rate_keeps_the_ia_usage_types() -> None:
    loader = PricingLoader()
    block = loader.pricing_data["services"]["dynamodb"]["us-east-1"]["standard_ia"]
    block["storage"]["gb_month_price"] = "n/a"
    items = loader.price_dynamodb("PROVISIONED", 1, 1, 1.0, table_class="STANDARD_IA")
    assert {item.usage_type: float(item.rate) for item in items} == PROVISIONED
    assert loader.fallbacks == [("dynamodb", "us-east-1", "standard_ia.storage.gb_month_price")]


@pytest.mark.parametrize(
    ("billing_mode", "units", "rates"),
    [("PROVISIONED", 100, PROVISIONED), ("PAY_PER_REQUEST", MILLION, ON_DEMAND)],
)
def test_a_day_of_one_table(
    tmp_path: Path, billing_mode: str, units: int, rates: dict[str, float]
) -> None:
    """The scenario of issue 172, and the same table on demand."""
    table = {
        "billing_mode": billing_mode,
        "read_capacity_units": units,
        "write_capacity_units": units,
    }
    run = run_bill(config(table), tmp_path)
    assert run.director.pricing_loader.fallbacks == []
    assert_outputs_agree(run)

    quantity = {usage_type: 100 / 730 if "Storage" in usage_type else units for usage_type in rates}
    hourly = sum(quantity[usage_type] * rate for usage_type, rate in rates.items())

    assert len(run.cur) == 24 * 3
    for row in run.cur:
        usage_type = row["line_item_usage_type"]
        rate = rates[usage_type]
        assert float(row["line_item_unblended_rate"]) == pytest.approx(rate, rel=1e-12)
        assert float(row["pricing_public_on_demand_rate"]) == pytest.approx(rate, rel=1e-12)
        assert row["line_item_usage_amount"] == pytest.approx(quantity[usage_type])
        assert row["line_item_unblended_cost"] == pytest.approx(quantity[usage_type] * rate)
        assert row["product_usagetype"] == usage_type
        assert " IA " in row["line_item_line_item_description"]
        product = dict(row["product"])
        assert (
            row["product_product_family"],
            product.get("group"),
            product.get("volume_type"),
        ) == PRODUCTS[usage_type]
        if "group" in product:
            assert product["group_description"].endswith(" IA")
    assert {row["line_item_usage_type"] for row in run.cur} == set(rates)

    assert len(run.focus) == 24 * 3
    for row in run.focus:
        assert row["ServiceName"] == "Amazon DynamoDB"
        assert json.loads(row["SkuPriceDetails"])["x_TableClass"] == "STANDARD_IA"
    prices = sorted({float(row["ListUnitPrice"]) for row in run.focus})
    assert prices == pytest.approx(sorted(rates.values()))

    checkpoints = run.checkpoints()
    assert checkpoints
    for record in checkpoints.values():
        assert record["total_expected_cost"] == pytest.approx(hourly)


def test_the_two_classes_are_different_skus(tmp_path: Path) -> None:
    """Same table twice, one per class: no SKU or price ID is shared in CUR 2.0 or FOCUS."""
    run = run_bill(config({}, {"table_class": "STANDARD"}), tmp_path)
    assert_outputs_agree(run)
    by_class: dict[str, defaultdict[bool, set[str]]] = {
        column: defaultdict(set) for column in ("product_sku", "pricing_rate_code")
    }
    for row in run.cur:
        for column, seen in by_class.items():
            seen[row["line_item_usage_type"].startswith("IA-")].add(row[column])
    for seen in by_class.values():
        assert len(seen[True]) == len(seen[False]) == 3
        assert not seen[True] & seen[False]
    for column in ("SkuId", "SkuPriceId"):
        assert len({row[column] for row in run.focus}) == 6


def test_the_region_prefix_comes_before_ia(tmp_path: Path) -> None:
    run = run_bill(config({}, region="eu-west-1"), tmp_path)
    assert {row["line_item_usage_type"] for row in run.cur} == {
        f"EU-{usage_type}" for usage_type in PROVISIONED
    }
    assert {dict(row["product"]).get("volume_type") for row in run.cur} == {
        None,
        "Amazon DynamoDB - Indexed DataStore - IA",
    }
    assert_outputs_agree(run)


@pytest.mark.parametrize("demand", [False, True], ids=["flat", "demand"])
def test_ground_truth_prices_changes_at_ia_rates(tmp_path: Path, demand: bool) -> None:
    """A table created, resized and deleted mid-run moves ground truth by its IA cost."""
    events = [
        {
            "hour": 2,
            "action": "create_tables",
            "count": 1,
            "billing_mode": "PROVISIONED",
            "table_class": "STANDARD_IA",
            "rcu": 100,
            "wcu": 100,
            "storage_gb": 100,
            "tags": {"role": "new"},
        },
        {"hour": 6, "action": "update_table_capacity", "selector": "tag:role=new", "rcu": 300},
        {"hour": 12, "action": "delete_tables", "selector": "table_class=STANDARD_IA"},
    ]
    base = config({"table_class": "STANDARD"}, scripted_events=events)
    base["demand"] = {"enabled": demand}
    run = run_bill(base, tmp_path)
    assert run.warnings() == []
    assert_outputs_agree(run)
    assert_deltas_add_up(run)

    changes = [r for r in run.changes() if r["resource_type"] == "dynamodb"]
    assert {r["table_class"] for r in changes} >= {"STANDARD_IA"}
    if not demand:
        deltas = [r["cost_delta"] for r in changes if r["cost_delta"]]
        created = 100 * 0.00016 + 100 * 0.00081 + 100 * 0.1 / 730
        resized = 200 * 0.00016
        assert deltas == pytest.approx([created, resized, -(created + resized)])


@pytest.fixture(scope="module")
def teaching_run(tmp_path_factory: pytest.TempPathFactory) -> BillRun:
    return run_bill(teaching_scenario("dynamodb_table_classes"), tmp_path_factory.mktemp("classes"))


def test_teaching_scenario_matches_its_comments(teaching_run: BillRun) -> None:
    assert_outputs_agree(teaching_run)
    assert_deltas_add_up(teaching_run)
    assert teaching_run.warnings() == []
    costs: defaultdict[tuple[str, bool, int], float] = defaultdict(float)
    for row in teaching_run.cur:
        if row["line_item_line_item_type"] in ("Usage", "DiscountedUsage"):
            workload = dict(row["resource_tags"])["user_workload"]
            infrequent = row["line_item_usage_type"].startswith("IA-")
            day = teaching_run.hour(row["line_item_usage_start_date"]) // 24
            costs[workload, infrequent, day] += row["pricing_public_on_demand_cost"] / 24
    assert costs == {
        ("archive", False, 0): pytest.approx(0.69, abs=0.005),
        ("archive", False, 1): pytest.approx(0.69, abs=0.005),
        ("archive", True, 0): pytest.approx(0.28, abs=0.005),
        ("archive", True, 1): pytest.approx(0.28, abs=0.005),
        ("orders", False, 0): pytest.approx(0.40, abs=0.005),
        ("orders", False, 1): pytest.approx(0.79, abs=0.005),
        ("orders", True, 0): pytest.approx(0.49, abs=0.005),
        ("orders", True, 1): pytest.approx(0.97, abs=0.005),
        ("events", True, 0): pytest.approx(1.00, abs=0.005),
        ("events", True, 1): pytest.approx(1.00, abs=0.005),
    }


def test_reserved_capacity_skips_ia_tables_beside_standard_ones(teaching_run: BillRun) -> None:
    covered = [r for r in teaching_run.cur if r["line_item_line_item_type"] == "DiscountedUsage"]
    assert {row["line_item_usage_type"] for row in covered} == {"ReadCapacityUnit-Hrs"}
    assert sum(Decimal(str(row["line_item_usage_amount"])) for row in covered) == 100 * 48
