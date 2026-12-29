"""DynamoDB: line item prices per billing mode and capacity updates.

The bill and ground truth over a lifecycle are in test_service_billing.py; refusals
shared by every service and attribute bounds are in test_service_guards.py.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from curgen.models import DynamoDBResource
from curgen.pricing import PricingLoader
from curgen.selector import select_resources
from tests.service_helpers import (
    ACCOUNT,
    REGION,
    SECONDS_PER_HOUR,
    assert_line_items,
    make_director,
    rates,
)

MILLION = 1_000_000


def test_provisioned_tables_bill_capacity_and_storage() -> None:
    """Provisioned capacity is billed by the unit-hour whether or not it is used."""
    loader = PricingLoader()
    rate = rates(loader, "dynamodb")
    assert_line_items(
        loader.price_dynamodb("PROVISIONED", 100, 50, storage_gb=20.0),
        [
            (
                "ReadCapacityUnit-Hrs",
                "ReadCapacityUnit-Hrs",
                100,
                rate["provisioned"]["read_capacity_unit_per_hour"],
            ),
            (
                "WriteCapacityUnit-Hrs",
                "WriteCapacityUnit-Hrs",
                50,
                rate["provisioned"]["write_capacity_unit_per_hour"],
            ),
            ("TimedStorage-ByteHrs", "GB-Mo", 20 / 730, rate["storage"]["gb_per_hour"] * 730),
        ],
    )


def test_on_demand_tables_bill_requests_and_storage() -> None:
    """The snapshot quotes requests per million; the line item rate is per request."""
    loader = PricingLoader()
    rate = rates(loader, "dynamodb")
    assert_line_items(
        loader.price_dynamodb("PAY_PER_REQUEST", 1_000_000, 2_000_000, storage_gb=10.0),
        [
            (
                "ReadRequestUnits",
                "ReadRequestUnits",
                1_000_000,
                rate["on_demand"]["read_request_per_million"] / MILLION,
            ),
            (
                "WriteRequestUnits",
                "WriteRequestUnits",
                2_000_000,
                rate["on_demand"]["write_request_per_million"] / MILLION,
            ),
            ("TimedStorage-ByteHrs", "GB-Mo", 10 / 730, rate["storage"]["gb_per_hour"] * 730),
        ],
    )


@pytest.mark.parametrize("billing_mode", ["PROVISIONED", "PAY_PER_REQUEST"])
def test_unspecified_capacity_defaults_to_five_units(billing_mode: str) -> None:
    """The documented default is 5 read and 5 write units."""
    loader = PricingLoader()
    assert loader.price_dynamodb(billing_mode) == loader.price_dynamodb(billing_mode, 5, 5)


def test_capacity_update_changes_only_what_is_given(tmp_path: Path) -> None:
    """Raising reads alone leaves write capacity where it was."""
    director = make_director(tmp_path)
    table_id = director.create_table("orders", "PROVISIONED", ACCOUNT, REGION, rcu=10, wcu=20)
    director.env.run(until=SECONDS_PER_HOUR)

    assert director.update_table_capacity(table_id, rcu=50)

    table = director.world.get_resource(table_id)
    assert isinstance(table, DynamoDBResource)
    assert (table.read_capacity_units, table.write_capacity_units) == (50, 20)


def test_on_demand_tables_have_no_capacity_to_update(tmp_path: Path) -> None:
    """A capacity update on an on-demand table is refused."""
    director = make_director(tmp_path)
    table_id = director.create_table("orders", "PAY_PER_REQUEST", ACCOUNT, REGION)
    director.env.run(until=SECONDS_PER_HOUR)
    assert director.update_table_capacity(table_id, rcu=50) is False


def test_table_name_selector(tmp_path: Path) -> None:
    """table_name matches the whole name, not a prefix of it."""
    director = make_director(tmp_path)
    target = director.create_table("orders", "PROVISIONED", ACCOUNT, REGION)
    director.create_table("orders-archive", "PROVISIONED", ACCOUNT, REGION)
    assert [r.id for r in select_resources(director.world, "table_name=orders", 10)] == [target]


def test_table_id_is_its_arn_even_when_a_name_repeats(tmp_path: Path) -> None:
    """Generated names are random draws, so a large run can draw one twice."""
    director = make_director(tmp_path)
    ids = [
        director.create_table("orders", "PROVISIONED", ACCOUNT, REGION, tags={}) for _ in range(3)
    ]
    prefix = f"arn:aws:dynamodb:{REGION}:{ACCOUNT}:table/"
    assert ids == [f"{prefix}orders", f"{prefix}orders-2", f"{prefix}orders-3"]
    for table_id in ids:
        table = director.world.get_resource(table_id)
        assert isinstance(table, DynamoDBResource)
        assert table.table_arn == table.aws_id == table_id
        assert table_id == f"{prefix}{table.table_name}"
